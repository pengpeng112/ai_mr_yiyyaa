# -*- coding: utf-8 -*-
"""068 WP02：高危定向 AI 复跑消费引擎（防抖 → 冷却/配额 → 内容哈希去噪 → 定向复跑 → 自动裁决）。

职责（PROMPT-WP02 S1）：
- `check_recheck_quota`：同病例当日复跑配额与冷却窗口检查；
- `process_one_recheck_job`：单任务隔离流水线——状态认领（防并发双跑）→ 已结案取消 →
  配额/冷却 → mr_text 归一化哈希去噪（未变化零 Dify 消耗）→ 单病例单类型定向复跑
  （replace_current + allow_rectified 穿透 push_skip_policy）→ passed / still_high / failed
  三分支自动裁决与 QCFeedback/QCFeedbackHistory 回写；
- `run_pending_recheck_jobs`：批量滴答消费器（enabled 双闸 + max_jobs_per_tick 上限 + 逐条隔离）。

设计红线：
- 全流程可依赖注入（fetch_mr_fn / run_single_push_fn），测试全离线 mock，零外部网络；
- 单病例单类型定向重跑，绝不重跑无关质控类型、绝不走全院批量调度；
- 定向复跑仅刷新质控结论：notify_enabled=False + alert_policy="suppress"（067 P0 教训，
  不主动群发常规企微全量通知）；
- 单任务异常先 rollback 再独立事务落 failed，绝不污染同批其他任务；
- 复用 WP01 `high_risk_recheck_policy` 契约（哈希、配置、状态机），零重复实现。
"""
import logging
from datetime import datetime, timedelta
from typing import Callable, Optional

from sqlalchemy.orm import Session

from app.models import PushLog, QCFeedback, QCFeedbackHistory, QCRecheckJob
from app.schemas import HighRiskRecheckConfig
from app.services.high_risk_recheck_policy import (
    compute_normalized_mr_hash,
    get_high_risk_recheck_config,
)

logger = logging.getLogger(__name__)

# 可被消费认领的活动状态；eligible_after <= now 才允许领取（防抖保护）
_CLAIMABLE_STATUSES = ("pending", "debouncing")

# 实际执行过 Dify 的终态（计入每日配额与冷却窗口基准）
_EXECUTED_STATUSES = ("passed", "still_high", "failed")

# 单滴答批量消费硬上限（防止集中编辑打爆 Dify 节点）
_TICK_HARD_LIMIT = 50

_MSG_QUOTA_EXCEEDED = "超出单日自动复核配额，请次日再试或联系质控科人工复核"
_MSG_SKIPPED_UNCHANGED = "未检测到相关病历文书实质内容变更，跳过AI复核"
_MSG_UNCHANGED_HISTORY = "系统检测到病历内容无实质变更，请确认已在EMR保存修改后再申请复核"
_MSG_COOLDOWN_HISTORY = "复核任务处于冷却窗口内，已自动顺延至下一可执行时间"


# ---------------------------------------------------------------- 冷却与每日配额

def check_recheck_quota(
    db: Session,
    *,
    patient_id: str,
    visit_number: str,
    audit_type_code: str,
    cfg: HighRiskRecheckConfig,
    now: datetime,
    bypass_cooldown: bool = False,
) -> tuple[bool, str]:
    """同病例同审计类型的每日配额与冷却检查。

    - 配额：当天（created_at >= today_start）实际执行过 Dify（status in passed/still_high/failed
      且 started_at 非空）的任务数 >= max_daily_rechecks_per_case → (False, "daily_quota_exceeded")；
    - 冷却：上述任务最近一次完成时间（finished_at 或 started_at 兜底）距今不足 cooldown_minutes
      → (False, "cooldown_active")；管理员显式复跑可传 bypass_cooldown=True 跳过冷却（配额仍生效）；
    - 否则 (True, "")。
    """
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    executed = (
        db.query(QCRecheckJob)
        .filter(
            QCRecheckJob.patient_id == str(patient_id or ""),
            QCRecheckJob.visit_number == str(visit_number or ""),
            QCRecheckJob.audit_type_code == str(audit_type_code or ""),
            QCRecheckJob.status.in_(_EXECUTED_STATUSES),
            QCRecheckJob.started_at.isnot(None),
            QCRecheckJob.created_at >= today_start,
        )
        .all()
    )
    if len(executed) >= cfg.max_daily_rechecks_per_case:
        return False, "daily_quota_exceeded"

    if not bypass_cooldown:
        last_markers = [
            job.finished_at or job.started_at
            for job in executed
            if (job.finished_at or job.started_at) is not None
        ]
        if last_markers:
            last_at = max(last_markers)
            if (now - last_at) < timedelta(minutes=cfg.cooldown_minutes):
                return False, "cooldown_active"
    return True, ""


# ---------------------------------------------------------------- 默认适配器（真实运行通道）

def _match_bundle(
    bundles,
    patient_id: str,
    visit_number: str,
    audit_type=None,
    source_record_key: str = "",
    audit_run_mode: str = "",
):
    """从 bundles 中按 source_record_key / patient+visit 匹配目标病例（与历史复跑同口径）。"""
    if source_record_key and audit_type is not None:
        from app.services.record_identity import get_bundle_source_key

        for bundle in bundles or []:
            try:
                if get_bundle_source_key(bundle, audit_type, audit_run_mode) == source_record_key:
                    return bundle
            except Exception:
                continue
    for bundle in bundles or []:
        pid = str(bundle.group_values.get("patient_id") or "")
        vn = str(bundle.group_values.get("visit_number") or bundle.group_values.get("次数") or "")
        if pid == str(patient_id or "") and vn == str(visit_number or ""):
            return bundle
    return None


def _default_fetch_latest_mr_text(
    audit_type,
    patient_id: str,
    visit_number: str,
    query_date: str,
    *,
    config: Optional[dict] = None,
) -> str:
    """默认 fetch_mr_fn：复用 load_patient_bundles + compose 拉取该病例该类型最新组合 mr_text。

    仅在开关开启的真实运行期被调用；测试一律注入 fetch_mr_fn，全离线零外部取数。
    """
    root = config if config is not None else _load_root_config()
    from app.services.data_source_loader import load_patient_bundles
    from app.services.payload_composer import compose

    bundles = load_patient_bundles(audit_type, root, query_date=str(query_date or ""))
    matched = _match_bundle(bundles, patient_id, visit_number)
    if matched is None:
        return ""
    _payload, mr_text = compose(audit_type, matched, str(query_date or ""))
    return str(mr_text or "")


def _default_run_single_push(
    db: Session,
    *,
    push_log: PushLog,
    audit_type,
    config: Optional[dict] = None,
) -> Optional[PushLog]:
    """默认 run_single_push_fn：单病例单类型定向复跑（replace_current + allow_rectified）。

    - 复用 `PushExecutor.execute`：existing_result_policy="replace_current" + allow_rectified=True
      穿透 push_skip_policy（unreviewed_pending / rectified_suppressed），并自动完成
      旧当前结果 superseded_by 指向新记录；
    - notify_enabled=False + alert_policy="suppress"：定向复跑只刷新质控结论，
      不主动群发常规企微全量通知（067 P0 教训）；
    - 返回新 PushLog（经 orig_log.superseded_by 回查）；未产生新记录返回 None。
    """
    root = config if config is not None else _load_root_config()
    from app.services.config_parser import ConfigParser
    from app.services.data_source_loader import load_patient_bundles
    from app.services.push_executor import PushExecutor
    from app.services.push_types import PushConfig

    patient_id = str(push_log.patient_id or "")
    visit_number = str(push_log.visit_number or "")
    query_date = str(push_log.query_date or "")
    source_key = str(getattr(push_log, "source_record_key", "") or "")
    run_mode = str(push_log.audit_run_mode or "daily_increment")

    bundles = load_patient_bundles(
        audit_type,
        root,
        query_date=query_date,
        audit_run_mode=run_mode,
    )
    matched = _match_bundle(bundles, patient_id, visit_number, audit_type, source_key, run_mode)
    if matched is None:
        raise ValueError(
            f"bundle_not_found for targeted recheck: patient_sha256={patient_id[:4]}*** visit={visit_number}"
        )

    pool = ConfigParser.resolve_dify_target_pool(root, audit_type)
    dify_cfg = dict(pool.get("base_config") or ConfigParser.parse_dify_config(root) or {})
    targets = list(pool.get("targets") or [])
    if targets:
        first = targets[0] if isinstance(targets[0], dict) else {}
        for k in ("base_url", "api_key", "timeout_seconds"):
            if first.get(k):
                dify_cfg[k] = first[k]

    field_mapping = ConfigParser.get_field_mapping(root, ConfigParser.get_data_source_type(root))
    push_config = PushConfig(
        trigger_type="manual",
        query_date=query_date,
        audit_type_code=str(push_log.audit_type_code or ""),
        audit_type=audit_type,
        audit_run_mode=run_mode,
        notify_enabled=False,
        existing_result_policy="replace_current",
        allow_rectified=True,
        alert_policy="suppress",
        interval_ms=0,
    )
    executor = PushExecutor(dify_cfg, notify_config={}, field_mapping=field_mapping)
    executor.execute(db, {patient_id: [matched]}, push_config)

    # PushExecutor 返回 dict 不含新 log id：按 orig.superseded_by 回查新当前结果
    db.expire_all()
    refreshed = db.query(PushLog).filter(PushLog.id == push_log.id).first()
    new_id = getattr(refreshed, "superseded_by", None) if refreshed is not None else None
    if not new_id:
        return None
    return db.query(PushLog).filter(PushLog.id == new_id).first()


def _load_root_config() -> dict:
    from app.config import load_config
    return load_config() or {}


# ---------------------------------------------------------------- 单任务隔离流水线

def _is_superseded_by_lower_risk(db: Session, orig_log: PushLog) -> bool:
    """原 PushLog 已被一条更新的非高危当前结果替代 → 本任务已无意义。"""
    new_id = getattr(orig_log, "superseded_by", None)
    if not new_id:
        return False
    newer = db.query(PushLog).filter(PushLog.id == new_id).first()
    if newer is None:
        return False
    return (
        str(newer.status or "") == "success"
        and str(newer.severity or "").strip().lower() != "high"
    )


def process_one_recheck_job(
    db: Session,
    job_id: int,
    *,
    config: Optional[dict] = None,
    fetch_mr_fn: Optional[Callable] = None,
    run_single_push_fn: Optional[Callable] = None,
    now: Optional[datetime] = None,
) -> Optional[QCRecheckJob]:
    """单条定向复跑任务的全隔离流水线；返回处理后的任务对象。

    所有外部依赖均可注入：`fetch_mr_fn(audit_type, patient_id, visit_number, query_date)` 与
    `run_single_push_fn(db, push_log=..., audit_type=..., config=...)`；缺省时走真实适配器。
    单任务任何异常先 rollback 再独立事务落 failed，绝不污染同批其他任务。
    """
    if now is None:
        now = datetime.now()
    if fetch_mr_fn is None:
        fetch_mr_fn = _default_fetch_latest_mr_text
    if run_single_push_fn is None:
        run_single_push_fn = _default_run_single_push

    cfg: HighRiskRecheckConfig = get_high_risk_recheck_config(config)
    job = db.query(QCRecheckJob).filter(QCRecheckJob.id == job_id).first()
    if job is None:
        return None

    # ── 前置状态认领（防并发双跑）：仅 pending/debouncing 且防抖到期可领取 ──
    if str(job.status or "") not in _CLAIMABLE_STATUSES:
        return job
    if job.eligible_after is not None and job.eligible_after > now:
        return job
    feedback: Optional[QCFeedback] = (
        db.query(QCFeedback).filter(QCFeedback.id == job.feedback_id).first()
        if job.feedback_id else None
    )
    prev_recheck_status = str(feedback.recheck_status or "") if feedback is not None else ""
    job.status = "running"
    job.started_at = now
    if feedback is not None:
        feedback.recheck_status = "recheck_running"
    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("复核任务认领提交失败 job_id=%s", job_id)
        raise
    db.refresh(job)
    if feedback is not None:
        db.refresh(feedback)

    # ── 前置检查 1：已人工结案/豁免或原记录已被低危替代 → 取消 ──
    orig_log: Optional[PushLog] = (
        db.query(PushLog).filter(PushLog.id == job.original_push_log_id).first()
    )
    cancelled_reason = ""
    if feedback is not None and (
        str(feedback.status or "") == "closed"
        or str(feedback.recheck_status or "") == "manual_waived"
    ):
        cancelled_reason = "feedback already closed/waived"
    elif orig_log is None:
        cancelled_reason = "original push log missing"
    elif _is_superseded_by_lower_risk(db, orig_log):
        cancelled_reason = "original result superseded by lower-risk record"
    if cancelled_reason:
        job.status = "cancelled"
        job.finished_at = now
        job.error_message = cancelled_reason[:500]
        if feedback is not None and str(feedback.recheck_status or "") == "recheck_running":
            feedback.recheck_status = prev_recheck_status or "recheck_queued"
        db.commit()
        return job

    # ── 前置检查 2：每日配额与冷却（manual_admin 仅绕过冷却，配额仍生效）──
    bypass_cooldown = str(job.trigger_source or "") == "manual_admin"
    allowed, reason = check_recheck_quota(
        db,
        patient_id=job.patient_id,
        visit_number=job.visit_number,
        audit_type_code=job.audit_type_code,
        cfg=cfg,
        now=now,
        bypass_cooldown=bypass_cooldown,
    )
    if not allowed and reason == "daily_quota_exceeded":
        job.status = "skipped_quota"
        job.finished_at = now
        job.error_message = _MSG_QUOTA_EXCEEDED
        if feedback is not None:
            feedback.recheck_status = "recheck_failed"
        db.commit()
        return job
    if not allowed and reason == "cooldown_active":
        # 顺延到冷却截止：不计失败、不消耗配额、状态回到 debouncing
        executed_rows = (
            db.query(QCRecheckJob)
            .filter(
                QCRecheckJob.patient_id == job.patient_id,
                QCRecheckJob.visit_number == job.visit_number,
                QCRecheckJob.audit_type_code == job.audit_type_code,
                QCRecheckJob.status.in_(_EXECUTED_STATUSES),
                QCRecheckJob.started_at.isnot(None),
            )
            .all()
        )
        markers = [
            row.finished_at or row.started_at
            for row in executed_rows
            if (row.finished_at or row.started_at) is not None
        ]
        last_at = max(markers) if markers else now
        job.status = "debouncing"
        job.started_at = None
        job.eligible_after = last_at + timedelta(minutes=cfg.cooldown_minutes)
        if feedback is not None and str(feedback.recheck_status or "") == "recheck_running":
            feedback.recheck_status = prev_recheck_status or "recheck_queued"
        db.commit()
        logger.info(
            "复核任务冷却顺延 job_id=%s eligible_after=%s", job.id, job.eligible_after
        )
        return job

    # ── 前置检查 3：mr_text 归一化哈希去噪（核心控成本护栏，未变化零 Dify 消耗）──
    try:
        audit_type = _resolve_audit_type(job.audit_type_code)
        if audit_type is None:
            # 审计类型未配置：无法组合 mr_text 也无法定向复跑，尽早落 failed（不消耗 Dify）
            db.rollback()
            return _mark_job_failed(
                db, job_id, now,
                f"audit type not configured for targeted recheck: {job.audit_type_code}",
            )
        before_hash = str(job.before_content_hash or "") or (
            compute_normalized_mr_hash(orig_log.mr_text) if orig_log is not None else ""
        )
        latest_mr_text = str(
            fetch_mr_fn(
                audit_type,
                str(job.patient_id or ""),
                str(job.visit_number or ""),
                str(orig_log.query_date or "") if orig_log is not None else "",
            )
            or ""
        )
        after_hash = compute_normalized_mr_hash(latest_mr_text) if latest_mr_text else ""
        job.before_content_hash = before_hash
        job.after_content_hash = after_hash

        if before_hash and after_hash and before_hash == after_hash:
            require_change = str(job.trigger_source or "") == "emr_edit_poll" or (
                str(job.trigger_source or "") == "doctor_claim"
                and cfg.require_content_change_for_doctor_claim
            )
            if require_change:
                job.status = "skipped_unchanged"
                job.finished_at = now
                job.error_message = _MSG_SKIPPED_UNCHANGED
                if feedback is not None:
                    if str(feedback.recheck_status or "") == "recheck_running":
                        feedback.recheck_status = "awaiting_edit"
                    feedback.updated_at = now
                    db.add(QCFeedbackHistory(
                        feedback_id=feedback.id,
                        old_status=str(feedback.status or ""),
                        new_status=str(feedback.status or ""),
                        changed_by=feedback.assigned_to if feedback.assigned_to is not None else feedback.created_by,
                        change_reason=_MSG_UNCHANGED_HISTORY,
                    ))
                db.commit()
                logger.info("复核任务内容未变化跳过 job_id=%s（零 Dify 消耗）", job.id)
                return job
    except Exception:
        db.rollback()
        return _mark_job_failed(db, job_id, now, "content hash check error: check logs")

    # ── 真实定向复跑（仅 1 例患者 × 1 个质控类型）──
    try:
        new_log = run_single_push_fn(
            db,
            push_log=orig_log,
            audit_type=audit_type,
            config=config,
        )
        if new_log is None or getattr(new_log, "id", None) is None:
            db.rollback()
            return _mark_job_failed(db, job_id, now, "targeted recheck produced no new push log")

        # 幂等确认替代链：旧 PushLog.superseded_by 指向新记录
        db.refresh(orig_log)
        if getattr(orig_log, "superseded_by", None) != new_log.id:
            orig_log.superseded_by = new_log.id
            orig_log.superseded_at = now

        new_severity = str(getattr(new_log, "severity", "") or "")
        new_status = str(getattr(new_log, "status", "") or "")
        job.new_push_log_id = new_log.id
        job.after_severity = new_severity
        job.finished_at = now

        if feedback is not None:
            old_status = str(feedback.status or "")
            if new_status == "success" and new_severity.strip().lower() != "high":
                # 分支 A：高危解除 → 自动结案
                job.status = "passed"
                feedback.status = "rectified"
                feedback.recheck_status = "recheck_passed"
                feedback.recheck_push_log_id = new_log.id
                feedback.source_content_hash = after_hash
                feedback.recheck_attempts = (feedback.recheck_attempts or 0) + 1
                feedback.last_recheck_at = now
                feedback.rectification_date = now
                feedback.suppress_ai_push = bool(cfg.suppress_ai_push_on_pass)
                feedback.updated_at = now
                db.add(QCFeedbackHistory(
                    feedback_id=feedback.id,
                    old_status=old_status,
                    new_status="rectified",
                    changed_by=feedback.assigned_to if feedback.assigned_to is not None else feedback.created_by,
                    change_reason=f"AI定向复核通过（新记录#{new_log.id}，风险等级={new_severity or '无'}），已自动结案",
                ))
            else:
                # 分支 B：仍为高危 → 严禁 rectified，保持 acknowledged 并保留提醒
                job.status = "still_high"
                if str(feedback.status or "") not in ("pending", "acknowledged"):
                    feedback.status = "acknowledged"
                feedback.recheck_status = "recheck_still_high"
                feedback.recheck_push_log_id = new_log.id
                feedback.source_content_hash = after_hash
                feedback.recheck_attempts = (feedback.recheck_attempts or 0) + 1
                feedback.last_recheck_at = now
                feedback.suppress_ai_push = False
                feedback.updated_at = now
                db.add(QCFeedbackHistory(
                    feedback_id=feedback.id,
                    old_status=old_status,
                    new_status=str(feedback.status or ""),
                    changed_by=feedback.assigned_to if feedback.assigned_to is not None else feedback.created_by,
                    change_reason=f"AI定向复核仍检出高危风险（新记录#{new_log.id}），请继续完善病历",
                ))
        else:
            # 无关联反馈（纯队列场景）：仍按新结果落任务终态
            job.status = "passed" if (new_status == "success" and new_severity.strip().lower() != "high") else "still_high"
        db.commit()
        db.refresh(job)
        return job
    except Exception as exc:
        # 分支 C：异常 / Dify 超时 / 非 success —— 先回滚再独立事务落 failed，绝不污染其他任务
        logger.exception("定向复核任务执行失败 job_id=%s", job_id)
        try:
            db.rollback()
        except Exception:
            logger.exception("复核任务失败回滚异常 job_id=%s", job_id)
        return _mark_job_failed(db, job_id, now, str(exc)[:480])


def _mark_job_failed(db: Session, job_id: int, now: datetime, error_message: str) -> QCRecheckJob:
    """独立事务把任务落 failed 并同步反馈 recheck_failed（供分支 C 复用）。"""
    job = db.query(QCRecheckJob).filter(QCRecheckJob.id == job_id).first()
    if job is None:
        return None
    job.status = "failed"
    job.error_message = str(error_message or "")[:480]
    job.finished_at = now
    if job.feedback_id:
        feedback = db.query(QCFeedback).filter(QCFeedback.id == job.feedback_id).first()
        if feedback is not None and str(feedback.recheck_status or "") == "recheck_running":
            feedback.recheck_status = "recheck_failed"
    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("复核任务 failed 落库失败 job_id=%s", job_id)
    db.refresh(job)
    return job


def _resolve_audit_type(audit_type_code: str):
    """按 code 取启用的审计类型；未配置时返回 None（上层按无类型降级处理）。"""
    try:
        from app.services.audit_type_registry import AuditTypeRegistry
        return AuditTypeRegistry().get(str(audit_type_code or ""))
    except Exception:
        logger.warning("审计类型不存在，定向复核按降级处理: %s", audit_type_code)
        return None


# ---------------------------------------------------------------- 批量滴答消费器

def run_pending_recheck_jobs(
    db: Session,
    *,
    config: Optional[dict] = None,
    limit: Optional[int] = None,
    fetch_mr_fn: Optional[Callable] = None,
    run_single_push_fn: Optional[Callable] = None,
    now: Optional[datetime] = None,
) -> dict:
    """按 eligible_after ASC, id ASC 消费一批到期的待复跑任务（逐条隔离执行）。

    双闸保护：`high_risk_recheck.enabled == False` 直接返回 skipped=True，零查库零调用。
    返回汇总计数：processed / passed / still_high / skipped_unchanged / skipped_quota /
    deferred_cooldown / failed / cancelled。
    """
    cfg: HighRiskRecheckConfig = get_high_risk_recheck_config(config)
    if not cfg.enabled:
        return {
            "skipped": True,
            "processed": 0,
            "passed": 0,
            "still_high": 0,
            "skipped_unchanged": 0,
            "skipped_quota": 0,
            "deferred_cooldown": 0,
            "failed": 0,
            "cancelled": 0,
        }
    if now is None:
        now = datetime.now()
    batch_limit = min(int(limit or cfg.max_jobs_per_tick), _TICK_HARD_LIMIT)
    jobs = (
        db.query(QCRecheckJob)
        .filter(
            QCRecheckJob.status.in_(_CLAIMABLE_STATUSES),
            QCRecheckJob.eligible_after <= now,
        )
        .order_by(QCRecheckJob.eligible_after.asc(), QCRecheckJob.id.asc())
        .limit(batch_limit)
        .all()
    )

    summary = {
        "skipped": False,
        "processed": 0,
        "passed": 0,
        "still_high": 0,
        "skipped_unchanged": 0,
        "skipped_quota": 0,
        "deferred_cooldown": 0,
        "failed": 0,
        "cancelled": 0,
    }
    for job in jobs:
        try:
            done = process_one_recheck_job(
                db,
                job.id,
                config=config,
                fetch_mr_fn=fetch_mr_fn,
                run_single_push_fn=run_single_push_fn,
                now=now,
            )
        except Exception:
            # process_one 内部已兜底；此处防御数据库级意外，保证同批后续任务继续
            logger.exception("复核任务消费意外失败 job_id=%s（已隔离）", job.id)
            try:
                db.rollback()
            except Exception:
                pass
            done = None
            summary["processed"] += 1
            summary["failed"] += 1
            continue
        if done is None:
            summary["processed"] += 1
            continue
        summary["processed"] += 1
        status = str(done.status or "")
        if status == "passed":
            summary["passed"] += 1
        elif status == "still_high":
            summary["still_high"] += 1
        elif status == "skipped_unchanged":
            summary["skipped_unchanged"] += 1
        elif status == "skipped_quota":
            summary["skipped_quota"] += 1
        elif status == "debouncing":
            summary["deferred_cooldown"] += 1
        elif status == "cancelled":
            summary["cancelled"] += 1
        elif status == "failed":
            summary["failed"] += 1
    return summary
