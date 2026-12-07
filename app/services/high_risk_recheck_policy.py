# -*- coding: utf-8 -*-
"""068 WP01：高危整改复核状态机与配置策略层（纯内聚，不发起真实 Dify 调用）。

职责边界（PROMPT-WP01 S2）：
- 配置加载：`high_risk_recheck` 配置段缺失/损坏时安全回退默认全关；
- mr_text 归一化 SHA-256 指纹（CRLF/空白去噪）；
- 高危复核判定与统一中文状态标签（PROMPT-00 §四 契约）；
- `QCRecheckJob` 幂等入队与防抖（医生主动声明提前 / EMR 新修改顺延）；
- 三处反馈入口共用的整改声明状态机 `handle_feedback_rectification_claim`；
- 质控科人工豁免 `waive_high_risk_feedback`。
真实 Dify 复跑消费流水线由 WP02 实现，本模块只负责队列与状态。
"""
import hashlib
import logging
import re
from datetime import datetime, timedelta
from typing import Optional, Tuple

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from app.models import PushLog, QCFeedback, QCFeedbackHistory, QCRecheckJob
from app.schemas import HighRiskRecheckConfig

logger = logging.getLogger(__name__)

# PROMPT-00 §四：QCFeedback.recheck_status 统一枚举 → 中文展示标签（PC 与 H5 共用同一口径）。
_RECHECK_STATUS_LABELS: dict = {
    "awaiting_edit": "待修改病历",
    "edit_detected": "检测到修改·待复核",
    "recheck_queued": "已提交整改·待AI复核",
    "recheck_running": "AI复核中",
    "recheck_passed": "AI复核通过·已结案",
    "recheck_still_high": "复核仍高危·需继续整改",
    "manual_waived": "质控科人工豁免",
    "recheck_failed": "复核异常·待重试",
}

# 活动任务状态：同病例同审计类型至多一个（幂等去重口径）
_ACTIVE_JOB_STATUSES = ("pending", "debouncing", "running")


def get_high_risk_recheck_config(config: Optional[dict] = None) -> HighRiskRecheckConfig:
    """加载高危定向复核配置；配置段缺失/损坏时安全回退默认全关（零破坏性）。"""
    try:
        raw = None
        if config is None:
            from app.config import load_config  # 延迟导入避免循环依赖

            raw = (load_config() or {}).get("high_risk_recheck")
        else:
            raw = (config or {}).get("high_risk_recheck")
        if not raw:
            return HighRiskRecheckConfig()
        return HighRiskRecheckConfig(**raw)
    except Exception:
        # 配置脏数据不得阻断主流程：回退默认关闭并如实留日志。
        logger.exception("high_risk_recheck 配置解析失败，回退默认关闭")
        return HighRiskRecheckConfig()


def compute_normalized_mr_hash(mr_text: Optional[str]) -> str:
    """mr_text 归一化指纹：统一换行、折叠连续空白后取 SHA-256 十六进制（64 位）；空串返回 ""。

    归一化规则：\\r\\n → \\n；全文 strip；连续空白（含换行/制表）折叠为单个空格。
    仅实质文字修改会改变指纹，排版噪音（CRLF/尾随空格/缩进）不触发复跑。
    """
    if mr_text is None:
        return ""
    text = str(mr_text)
    if not text.strip():
        return ""
    normalized = re.sub(r"\s+", " ", text.replace("\r\n", "\n").strip())
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def requires_high_risk_recheck(
    push_log_or_severity,
    config: Optional[dict] = None,
) -> bool:
    """仅当开关开启且严重度为 high 时返回 True；开关关闭时对任何输入恒为 False。"""
    cfg = get_high_risk_recheck_config(config)
    if not cfg.enabled:
        return False
    if hasattr(push_log_or_severity, "severity"):
        severity = push_log_or_severity.severity
    else:
        severity = push_log_or_severity
    return str(severity or "").strip().lower() == "high"


def get_recheck_status_label(recheck_status: Optional[str]) -> str:
    """按 PROMPT-00 §四返回中文标签；空值返回空串；未知枚举原样返回以便暴露异常。"""
    key = str(recheck_status or "").strip()
    if not key:
        return ""
    return _RECHECK_STATUS_LABELS.get(key, key)


def _load_push_log_mr_text(db: Session, push_log: PushLog) -> Optional[str]:
    """按需延迟取 mr_text：CLOB 未加载时按主键点查单列（严禁全表扫描）。"""
    try:
        state = sa_inspect(push_log)
        if "mr_text" not in state.unloaded:
            return push_log.mr_text
    except Exception:
        pass
    row = db.query(PushLog.mr_text).filter(PushLog.id == push_log.id).first()
    return row[0] if row else None


def enqueue_recheck_job(
    db: Session,
    *,
    push_log: PushLog,
    feedback: Optional[QCFeedback],
    trigger_source: str,
    actor: str = "system",
    emr_last_modify_at: Optional[datetime] = None,
    debounce_minutes: Optional[int] = None,
    config: Optional[dict] = None,
) -> Tuple[QCRecheckJob, bool]:
    """幂等入队定向复核任务。

    - 同病例 (patient_id, visit_number, audit_type_code) 已有活动任务时不重复新建：
      - running：直接返回 (existing, False)；
      - pending/debouncing：更新 emr_last_modify_at（取较新）并按防抖策略刷新 eligible_after：
        * 医生主动声明 doctor_claim：eligible_after 提前至 now + doctor_claim_debounce_minutes；
        * EMR 新修改 emr_edit_poll：eligible_after 向后顺延 now + debounce_minutes；
    - 否则创建新任务（before_content_hash 取 push_log.mr_text 归一化指纹，CLOB 按需延迟加载）。
    返回 (job, created)；本函数只 add/flush，不 commit（事务由调用方统一提交）。
    """
    cfg = get_high_risk_recheck_config(config)
    now = datetime.now()
    patient_id = str(push_log.patient_id or "")
    visit_number = str(push_log.visit_number or "")
    audit_type_code = str(push_log.audit_type_code or "")

    existing = (
        db.query(QCRecheckJob)
        .filter(
            QCRecheckJob.patient_id == patient_id,
            QCRecheckJob.visit_number == visit_number,
            QCRecheckJob.audit_type_code == audit_type_code,
            QCRecheckJob.status.in_(_ACTIVE_JOB_STATUSES),
        )
        .order_by(QCRecheckJob.id.desc())
        .first()
    )
    if existing is not None:
        if existing.status == "running":
            return existing, False
        if emr_last_modify_at is not None and (
            existing.emr_last_modify_at is None or emr_last_modify_at > existing.emr_last_modify_at
        ):
            existing.emr_last_modify_at = emr_last_modify_at
        if trigger_source == "doctor_claim":
            existing.eligible_after = now + timedelta(minutes=cfg.doctor_claim_debounce_minutes)
        elif debounce_minutes is not None:
            existing.eligible_after = now + timedelta(minutes=debounce_minutes)
        db.flush()
        return existing, False

    if trigger_source == "doctor_claim":
        wait_minutes = cfg.doctor_claim_debounce_minutes
    elif debounce_minutes is not None:
        wait_minutes = debounce_minutes
    else:
        wait_minutes = cfg.debounce_minutes

    job = QCRecheckJob(
        feedback_id=feedback.id if feedback is not None else None,
        original_push_log_id=push_log.id,
        patient_id=patient_id,
        visit_number=visit_number,
        audit_type_code=audit_type_code,
        trigger_source=trigger_source,
        status="pending",
        before_severity=str(push_log.severity or ""),
        before_content_hash=compute_normalized_mr_hash(_load_push_log_mr_text(db, push_log)),
        emr_last_modify_at=emr_last_modify_at,
        eligible_after=now + timedelta(minutes=wait_minutes),
        created_by=str(actor or "system")[:64],
        created_at=now,
    )
    db.add(job)
    db.flush()
    logger.info(
        "高危复核任务已入队: job_id=%s push_log_id=%s trigger=%s debounce_min=%s actor=%s",
        job.id, push_log.id, trigger_source, wait_minutes, actor,
    )
    return job, True


def handle_feedback_rectification_claim(
    db: Session,
    *,
    feedback: QCFeedback,
    push_log: PushLog,
    rectification_text: str,
    actor_user_id: int,
    actor_name: str,
    config: Optional[dict] = None,
    history_reason: str = "Rectification submitted",
) -> dict:
    """三处反馈入口共用的整改声明状态机。

    - 开关关闭或中/低危：100% 沿用既有直闭环（rectified + suppress_ai_push=True + 历史），
      仅额外维护 recheck_required=False 与 rectification_clicked；
    - 开关开启且高危：禁止直接 rectified/suppress——转入 acknowledged + recheck_queued，
      幂等入队 QCRecheckJob（trigger_source=doctor_claim），并写历史；
    - feedback 已为 closed 终态时不复活（保守保留终态，返回 direct_closed=True）。
    返回结构化结果供路由组装响应；本函数只 add/flush，不 commit。
    """
    now = datetime.now()
    severity = str(getattr(push_log, "severity", "") or "").strip() or str(feedback.severity or "")
    old_status = feedback.status

    if feedback.status == "closed":
        # 质控科终态裁定不因后续整改声明复活；原样返回，不做任何写操作。
        return {
            "direct_closed": True,
            "recheck_queued": False,
            "recheck_job_id": None,
            "recheck_status": str(feedback.recheck_status or ""),
        }

    if not requires_high_risk_recheck(severity, config):
        # 直闭环：开关关闭（默认）或中低危 —— 与既有行为逐字段一致。
        feedback.status = "rectified"
        feedback.suppress_ai_push = True
        feedback.rectification_text = rectification_text
        feedback.rectification_date = now
        feedback.rectification_clicked = True
        feedback.recheck_required = False
        feedback.updated_at = now
        db.add(QCFeedbackHistory(
            feedback_id=feedback.id,
            old_status=old_status,
            new_status="rectified",
            changed_by=actor_user_id,
            change_reason=history_reason,
        ))
        db.flush()
        return {
            "direct_closed": True,
            "recheck_queued": False,
            "recheck_job_id": None,
            "recheck_status": str(feedback.recheck_status or ""),
        }

    # 高危 + 开关开启：进入定向复核队列，禁止直接结案。
    feedback.status = "acknowledged"
    feedback.recheck_required = True
    feedback.recheck_status = "recheck_queued"
    feedback.rectification_clicked = True
    feedback.rectification_clicked_at = now
    feedback.rectification_text = rectification_text
    feedback.suppress_ai_push = False
    feedback.updated_at = now
    job, _created = enqueue_recheck_job(
        db,
        push_log=push_log,
        feedback=feedback,
        trigger_source="doctor_claim",
        actor=actor_name,
        config=config,
    )
    db.add(QCFeedbackHistory(
        feedback_id=feedback.id,
        old_status=old_status,
        new_status="acknowledged",
        changed_by=actor_user_id,
        change_reason="高危问题已提交整改，已进入定向AI复核队列",
    ))
    db.flush()
    return {
        "direct_closed": False,
        "recheck_queued": True,
        "recheck_job_id": job.id,
        "recheck_status": "recheck_queued",
    }


def waive_high_risk_feedback(
    db: Session,
    *,
    feedback: QCFeedback,
    reason: str,
    actor_user_id: int,
    actor_name: str,
) -> QCFeedback:
    """质控科人工豁免/误报裁定：取消挂起复跑任务并终态结案。

    - 同病例挂起的 pending/debouncing 复跑任务全部置 cancelled；
    - feedback → closed + recheck_status=manual_waived + suppress_ai_push=True；
    - rectification_text 追加豁免说明（保留原有整改说明）；
    - 写 QCFeedbackHistory（old → closed，含完整理由与操作人）。只 add/flush，不 commit。
    """
    now = datetime.now()
    old_status = feedback.status

    log = db.query(PushLog).filter(PushLog.id == feedback.push_log_id).first()
    if log is not None:
        hangings = (
            db.query(QCRecheckJob)
            .filter(
                QCRecheckJob.patient_id == str(log.patient_id or ""),
                QCRecheckJob.visit_number == str(log.visit_number or ""),
                QCRecheckJob.audit_type_code == str(log.audit_type_code or ""),
                QCRecheckJob.status.in_(("pending", "debouncing")),
            )
            .all()
        )
        for job in hangings:
            job.status = "cancelled"
            job.finished_at = now
            job.error_message = f"cancelled by manual waive ({str(actor_name or '')[:80]})"

    existing_text = str(feedback.rectification_text or "").strip()
    waive_note = f"[质控科人工豁免 {now.strftime('%Y-%m-%d %H:%M')}] {str(reason).strip()}"
    feedback.rectification_text = f"{existing_text}\n{waive_note}" if existing_text else waive_note
    feedback.status = "closed"
    feedback.recheck_required = True
    feedback.recheck_status = "manual_waived"
    feedback.suppress_ai_push = True
    feedback.updated_at = now
    db.add(QCFeedbackHistory(
        feedback_id=feedback.id,
        old_status=old_status,
        new_status="closed",
        changed_by=actor_user_id,
        change_reason=f"质控科人工豁免：{str(reason).strip()}",
    ))
    db.flush()
    logger.info(
        "高危反馈人工豁免: feedback_id=%s push_log_id=%s actor=%s cancelled_jobs=%s",
        feedback.id, feedback.push_log_id, actor_name, len(hangings) if log is not None else 0,
    )
    return feedback
