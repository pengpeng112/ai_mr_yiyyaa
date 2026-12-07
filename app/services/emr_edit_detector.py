# -*- coding: utf-8 -*-
"""068 WP01：EMR 病历修改只读探测服务（零写入 177，仅复用 jhemr_reader 只读通道）。

职责（PROMPT-WP01 S4）：
- 扫描窗口内 status=success 且 severity=high 的当前结果（defer 4 个大 CLOB + 当前结果过滤）；
- 按 (patient_id, visit_number) 去重后小批（≤50 对/批）调 `jhemr_reader.list_files`；
- 以有效文书最大 `last_modify_date_time` 判定推送后是否发生病历修改，命中则：
  * 更新关联 QCFeedback（source_edit_detected_at / recheck_required / recheck_status=edit_detected）；
  * 幂等入队 QCRecheckJob（trigger_source=emr_edit_poll；已新首签用 signed_debounce_minutes，
    否则 debounce_minutes）；
- 全程只读、脱敏汇总计数（严禁把患者姓名/住院号写入日志或返回值）。
真实 Dify 复跑由 WP02 消费队列完成，本模块不发起任何 AI 调用。
"""
import logging
from datetime import datetime, timedelta
from typing import Callable, Iterable, Optional

from sqlalchemy.orm import Session, defer as orm_defer

from app.models import PushLog, QCFeedback
from app.services.current_result_filter import apply_current_result_filter
from app.services.high_risk_recheck_policy import enqueue_recheck_job, get_high_risk_recheck_config

logger = logging.getLogger(__name__)

# MED_PUSH_LOG 4 个大 CLOB 列（列表/扫描查询严禁整行加载，PROMPT-00 §2.1 红线）
_PUSH_LOG_CLOB_DEFERS = (
    orm_defer(PushLog.ai_result),
    orm_defer(PushLog.request_json),
    orm_defer(PushLog.response_json),
    orm_defer(PushLog.mr_text),
)

# 单批患者对数上限（JHEMR/Vastbase 批量查询防 UNION ALL 全扫红线，AGENTS §5.2）
_BATCH_SIZE = 50

# 已复核终态的反馈不再进入修改探测（复核通过/人工豁免均已结案）
_TERMINAL_RECHECK_STATUSES = ("recheck_passed", "manual_waived")

# 可被 edit_detected 覆盖的复核状态（其余状态保持不动）
_EDIT_DETECTABLE_STATUSES = ("", "awaiting_edit", "recheck_still_high", "recheck_failed")


def _as_datetime(value) -> Optional[datetime]:
    """防御性时间解析：datetime 原样返回；字符串按常见格式解析；其余返回 None。"""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(text[:19], fmt)
            except ValueError:
                continue
    return None


def _batched(pairs: list, size: int) -> Iterable[list]:
    for start in range(0, len(pairs), size):
        yield pairs[start:start + size]


def detect_emr_edits_for_open_high_risk(
    db: Session,
    *,
    config: Optional[dict] = None,
    list_files_fn: Optional[Callable] = None,
    now: Optional[datetime] = None,
) -> dict:
    """扫描窗口内未结案高危推送的 EMR 修改并幂等入队定向复核。

    双闸保护：`enabled` 与 `emr_poll_enabled` 任一为 False 时直接跳过（默认全关零行为）。
    返回脱敏汇总计数，不含任何患者标识。
    """
    if list_files_fn is None:
        from app.timeliness.jhemr_reader import list_files as list_files_fn  # 默认走 177 只读通道

    cfg = get_high_risk_recheck_config(config)
    skipped_summary = {"skipped": True, "reason": "disabled", "scanned_cases": 0, "edits_detected": 0, "jobs_enqueued": 0}
    if not cfg.enabled or not cfg.emr_poll_enabled:
        return skipped_summary

    now = now or datetime.now()
    window_start = now - timedelta(days=cfg.scan_discharge_window_days)

    # 候选高危推送：成功 + 高危 + 窗口内 + 仅当前结果（强制 defer 大 CLOB）
    candidates = (
        apply_current_result_filter(
            db.query(PushLog)
            .options(*_PUSH_LOG_CLOB_DEFERS)
            .filter(
                PushLog.status == "success",
                PushLog.severity == "high",
                PushLog.push_time >= window_start,
            )
        )
        .all()
    )
    if not candidates:
        return {"skipped": False, "reason": "no_candidates", "scanned_cases": 0, "edits_detected": 0, "jobs_enqueued": 0}

    # 关联反馈排除：复核通过/人工豁免或反馈已 closed 的病例不再探测
    log_ids = [row.id for row in candidates]
    feedbacks = (
        db.query(QCFeedback)
        .filter(QCFeedback.push_log_id.in_(log_ids), QCFeedback.status != "deleted")
        .order_by(QCFeedback.id.desc())
        .all()
    )
    feedback_by_log = {}
    for fb in feedbacks:
        feedback_by_log.setdefault(fb.push_log_id, fb)  # 取最新一条
    blocked_log_ids = {
        fb.push_log_id
        for fb in feedback_by_log.values()
        if fb.status == "closed" or str(fb.recheck_status or "") in _TERMINAL_RECHECK_STATUSES
    }
    active_rows = [row for row in candidates if row.id not in blocked_log_ids]
    if not active_rows:
        return {"skipped": False, "reason": "no_open_cases", "scanned_cases": 0, "edits_detected": 0, "jobs_enqueued": 0}

    # 病例分组：同一 (patient_id, visit_number) 下可能有多条不同审计类型的高危推送
    rows_by_pair: dict = {}
    for row in active_rows:
        pair = (str(row.patient_id or ""), str(row.visit_number or ""))
        if not pair[0]:
            continue
        rows_by_pair.setdefault(pair, []).append(row)
    pairs = sorted(rows_by_pair)

    scanned_cases = 0
    edits_detected = 0
    jobs_enqueued = 0
    batch_errors = 0

    for batch in _batched(pairs, _BATCH_SIZE):
        try:
            files = list_files_fn(batch)
        except Exception:
            # 单批异常降级继续，不中断整轮扫描（只记计数与日志，不带患者标识）。
            batch_errors += 1
            logger.exception("EMR 修改探测单批 list_files 失败（本批 %s 对，降级跳过）", len(batch))
            continue
        scanned_cases += len(batch)

        files_by_pair: dict = {}
        for item in files or []:
            if not isinstance(item, dict):
                continue
            pair = (str(item.get("patient_id") or ""), str(item.get("visit_id") or ""))
            files_by_pair.setdefault(pair, []).append(item)

        for pair in batch:
            pair_files = files_by_pair.get(pair, [])
            if not pair_files:
                continue
            modify_times = [
                dt for dt in (_as_datetime(item.get("last_modify_date_time")) for item in pair_files)
                if dt is not None
            ]
            if not modify_times:
                continue
            max_modify = max(modify_times)
            for row in rows_by_pair[pair]:
                push_time = _as_datetime(row.push_time) or now
                if max_modify <= push_time:
                    continue  # 推送后无病历修改
                sign_times = [
                    dt for dt in (_as_datetime(item.get("first_mr_sign_date_time")) for item in pair_files)
                    if dt is not None
                ]
                has_new_sign = any(dt > push_time for dt in sign_times)
                feedback = feedback_by_log.get(row.id)
                if (
                    feedback is not None
                    and (feedback.source_edit_detected_at is None or max_modify > feedback.source_edit_detected_at)
                ):
                    feedback.source_edit_detected_at = max_modify
                    feedback.recheck_required = True
                    if str(feedback.recheck_status or "") in _EDIT_DETECTABLE_STATUSES:
                        feedback.recheck_status = "edit_detected"
                    feedback.updated_at = now
                debounce = cfg.signed_debounce_minutes if has_new_sign else cfg.debounce_minutes
                _job, created = enqueue_recheck_job(
                    db,
                    push_log=row,
                    feedback=feedback,
                    trigger_source="emr_edit_poll",
                    emr_last_modify_at=max_modify,
                    debounce_minutes=debounce,
                    config=config,
                )
                if created:
                    jobs_enqueued += 1
                edits_detected += 1

    if batch_errors:
        logger.warning("EMR 修改探测本轮存在 %s 个失败批次（已降级跳过）", batch_errors)
    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("EMR 修改探测结果提交失败，本轮已回滚")
        raise

    return {
        "skipped": False,
        "reason": "ok",
        "scanned_cases": scanned_cases,
        "edits_detected": edits_detected,
        "jobs_enqueued": jobs_enqueued,
    }
