"""
推送日志路由 —— /api/logs
"""
import csv
import io
import json
import logging
from datetime import datetime, timedelta
from pydantic import BaseModel, Field

from fastapi import APIRouter, Depends, Query, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, defer
from sqlalchemy import desc, func

from app.schemas import PushLogItem, PushLogDetail, PaginatedLogs, MessageResponse
from app.database import get_db
from app.models import PushLog, AuditDimensionResult, AuditConclusion, QCFeedback, QCFeedbackHistory, User, Role
from app.config import load_config
from app.dify_pusher import push_to_dify, parse_dify_structured_output
from app.services.config_parser import ConfigParser
from app.services.audit_type_registry import AuditTypeRegistry
from app.services.export_audit_service import record_export_audit
from app.services.dept_visibility import apply_push_log_visibility
from app.services.ttl_cache import app_ttl_cache
from app.services.dept_visibility import is_admin_user, visible_dept_names
from app.auth import get_current_user
from app.permissions import require_permission
from app.database import engine as _db_engine


def _filter_discharge_dept(q, dept_name: str):
    """按出院科室筛选（WP01 T4 混合条件）：

    - 新数据：独立列 discharge_dept 命中（走索引，免 1.86GB CLOB 扫描）；
    - 历史行（discharge_dept IS NULL）：保留原 request_json 匹配逻辑兜底，
      回填脚本跑完后 NULL 行趋近 0，CLOB 扫描自然消失。
    """
    from sqlalchemy import or_, text
    legacy = (
        text("dbms_lob.instr(request_json, :pattern) > 0").bindparams(
            pattern=f'"discharge_dept_name": "{dept_name}"')
        if _db_engine.dialect.name == "oracle"
        else PushLog.request_json.like(f'%discharge_dept_name%{dept_name}%')
    )
    return q.filter(or_(
        PushLog.dept == dept_name,
        PushLog.discharge_dept == dept_name,
        (PushLog.discharge_dept.is_(None) | (PushLog.discharge_dept == "")) & legacy,
    ))

router = APIRouter()
logger = logging.getLogger(__name__)

_SKIP_REASON_LABELS = {
    "unreviewed_pending": "已推送未复核",
    "rectified_suppressed": "已整改抑制推送",
    "empty_lab_exam": "检验检查数据为空",
    "empty_progress_nursing": "病程护理记录为空",
    "empty_both_sides": "检验检查和病程护理均为空",
    "empty_primary": "主数据源为空",
    "empty_frontpage": "首页/手术数据为空",
    "cancelled": "用户取消",
    "already_succeeded": "已有成功推送记录",
    "insufficient_surgery_docs": "围手术期文书不足2种",
}


class PushLogBulkDeleteRequest(BaseModel):
    log_ids: list[int] = Field(..., min_length=1, max_length=1000, description="待删除的推送日志 ID")


class PushMarkerUpdateRequest(BaseModel):
    reviewed_flag: int = Field(..., ge=0, le=1, description="是否已人工复核（1/0）")
    manual_override: int = Field(0, ge=0, le=1, description="是否手动覆盖跳过规则（1/0）")
    skip_reason: str = Field("", max_length=200, description="跳过原因备注")


def _require_admin(current_user: User, db: Session):
    role = db.query(Role).filter(Role.id == current_user.role_id).first()
    if not role or role.name != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")


from app.utils.json_utils import safe_json_loads as _safe_json_loads
from app.utils.text_utils import safe_text as _safe_text


def _extract_dept_from_request(log: PushLog, key: str) -> str:
    """从 PushLog.request_json 中提取 admission_dept_name / discharge_dept_name。"""
    from app.services.patient_snapshot import extract_patient_snapshot
    try:
        snapshot = extract_patient_snapshot(log)
        return snapshot.get(key, "")
    except Exception:
        return ""


def _skip_reason_label(value: str) -> str:
    text = _safe_text(value).strip()
    return _SKIP_REASON_LABELS.get(text, text)


def _failure_reason(log: PushLog) -> str:
    status = _safe_text(getattr(log, "status", "")).lower()
    if status == "skipped":
        label = _skip_reason_label(getattr(log, "skip_reason", ""))
        detail = _safe_text(getattr(log, "error_msg", ""))
        if label and detail and detail != label:
            return f"{label}：{detail}"
        return label or detail
    if status in {"failed", "error"}:
        return _safe_text(getattr(log, "error_msg", "")) or _safe_text(getattr(log, "parse_error", ""))
    return ""


def _build_stored_audit_snapshot(log_id: int, db: Session) -> dict:
    dimensions = (
        db.query(AuditDimensionResult)
        .filter(AuditDimensionResult.push_log_id == log_id)
        .order_by(AuditDimensionResult.id)
        .all()
    )
    conclusion = (
        db.query(AuditConclusion)
        .filter(AuditConclusion.push_log_id == log_id)
        .first()
    )

    from app.services.audit_result_mapper import extract_dimension_evidence

    dimension_rows = []
    for item in dimensions:
        issue_text = _safe_text(getattr(item, "issue_summary", "") or getattr(item, "explanation", ""))
        extra_dict = _safe_json_loads(getattr(item, "extra_json", "{}"), {})
        med_ev, nur_ev = extract_dimension_evidence(
            getattr(item, "medical_evidence_json", "[]"),
            getattr(item, "nursing_evidence_json", "[]"),
            extra_dict,
        )
        dimension_rows.append(
            {
                "dimension_code": _safe_text(getattr(item, "dimension_code", "")),
                "dimension": _safe_text(getattr(item, "dimension", "")),
                "status": _safe_text(getattr(item, "status", "")),
                "severity": _safe_text(getattr(item, "severity", "")),
                "confidence": float(getattr(item, "confidence", 0) or 0),
                "alert_level": _safe_text(getattr(item, "alert_level", "")),
                "closure_hours": int(getattr(item, "closure_hours", 0) or 0),
                "push_strategy": _safe_text(getattr(item, "push_strategy", "")),
                "outcome_bucket": _safe_text(getattr(item, "outcome_bucket", "")),
                "issue_summary": issue_text,
                "explanation": _safe_text(getattr(item, "explanation", "")),
                "recommendation": _safe_text(getattr(item, "recommendation", "")),
                "medical_content": _safe_text(getattr(item, "medical_content", "")),
                "nursing_content": _safe_text(getattr(item, "nursing_content", "")),
                "medical_evidence": med_ev,
                "nursing_evidence": nur_ev,
                "extra": extra_dict,
            }
        )

    focus_items = []
    if conclusion:
        parsed_focus = _safe_json_loads(getattr(conclusion, "focus_items", "[]"), [])
        if isinstance(parsed_focus, list):
            focus_items = [str(item) for item in parsed_focus]

    conclusion_row = {
        "overall_conclusion": _safe_text(getattr(conclusion, "overall_conclusion", "")) if conclusion else "",
        "severity": _safe_text(getattr(conclusion, "severity", "")) if conclusion else "",
        "risk_score": int(getattr(conclusion, "risk_score", 0) or 0) if conclusion else 0,
        "has_inconsistency": int(getattr(conclusion, "has_inconsistency", 0) or 0) if conclusion else 0,
        "alert_level": _safe_text(getattr(conclusion, "alert_level", "")) if conclusion else "",
        "closure_hours": int(getattr(conclusion, "closure_hours", 0) or 0) if conclusion else 0,
        "push_strategy": _safe_text(getattr(conclusion, "push_strategy", "")) if conclusion else "",
        "outcome_bucket": _safe_text(getattr(conclusion, "outcome_bucket", "")) if conclusion else "",
        "focus_items": focus_items,
        "overall_qc_summary": _safe_text(getattr(conclusion, "overall_qc_summary", "")) if conclusion else "",
        "extra": _safe_json_loads(getattr(conclusion, "extra_json", "{}"), {}) if conclusion else {},
    }
    return {
        "dimensions": dimension_rows,
        "conclusion": conclusion_row,
    }


def _parse_dify_result_payload(response_json: str, ai_result: str = "") -> dict:
    """提取 Dify 原始结构化结果，仅用于调试展示。"""
    parsed = _safe_json_loads(response_json, {})
    if not parsed:
        parsed = _safe_json_loads(ai_result, {})
    if isinstance(parsed, str):
        parsed = _safe_json_loads(parsed, {})
    if not isinstance(parsed, dict):
        return {}

    result = parsed.get("result", parsed)
    if isinstance(result, str):
        result = _safe_json_loads(result, {})
    if isinstance(result, dict):
        return result
    return {}


def _build_audit_result_payload(stored_audit: dict) -> dict:
    """面向页面展示的标准化审计结果，避免重复 raw/stored 多套结构。"""
    stored = stored_audit if isinstance(stored_audit, dict) else {}
    conclusion = stored.get("conclusion") if isinstance(stored.get("conclusion"), dict) else {}
    dimensions = stored.get("dimensions") if isinstance(stored.get("dimensions"), list) else []
    return {
        "conclusion": conclusion,
        "dimensions": dimensions,
    }


def _build_raw_debug_payload(log: PushLog, dify_result: dict, stored_audit: dict) -> dict:
    """调试信息只保留原始 Dify 输出和解析状态，不重复本地标准化结果。"""
    conclusion = stored_audit.get("conclusion", {}) if isinstance(stored_audit, dict) else {}
    parse_warning = ""
    if isinstance(conclusion, dict):
        extra = conclusion.get("extra", {}) if isinstance(conclusion.get("extra"), dict) else {}
        parse_warning = _safe_text(extra.get("parse_warning", ""))
    return {
        "dify_result": dify_result if isinstance(dify_result, dict) else {},
        "parse_status": _safe_text(getattr(log, "parse_status", "")),
        "parse_error": _safe_text(getattr(log, "parse_error", "")),
        "parse_warning": parse_warning,
        "workflow_run_id": _safe_text(getattr(log, "workflow_run_id", "")),
        "task_id": _safe_text(getattr(log, "task_id", "")),
    }


def _parse_day(value: str, field_name: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}, expected yyyy-mm-dd")


def _to_push_log_item(log: PushLog, registry: AuditTypeRegistry | None = None) -> PushLogItem:
    registry = registry or AuditTypeRegistry()
    audit_type = registry.get_or_default(getattr(log, "audit_type_code", "") or "")
    from app.services.qc_status_semantics import enrich_log_status_fields

    status = _safe_text(log.status)
    parse_status = _safe_text(getattr(log, "parse_status", ""))
    derived = enrich_log_status_fields(status, parse_status)
    return PushLogItem.model_validate({
        "id": log.id,
        "push_time": log.push_time,
        "trigger_type": _safe_text(log.trigger_type),
        "query_date": _safe_text(log.query_date),
        "patient_id": _safe_text(log.patient_id),
        "patient_name": _safe_text(log.patient_name),
        "dept": _safe_text(log.dept),
        "admission_dept_name": _safe_text(_extract_dept_from_request(log, "admission_dept_name")),
        "discharge_dept_name": _safe_text(_extract_dept_from_request(log, "discharge_dept_name")),
        "audit_type_code": _safe_text(getattr(log, "audit_type_code", "")) or audit_type.code,
        "audit_type_name": audit_type.name,
        "status": status,
        "inconsistency": int(log.inconsistency or 0),
        "severity": _safe_text(log.severity),
        "risk_score": int(log.risk_score or 0),
        "elapsed_ms": int(log.elapsed_ms or 0),
        "retry_count": int(log.retry_count or 0),
        "pushed_flag": int(getattr(log, "pushed_flag", 0) or 0),
        "reviewed_flag": int(getattr(log, "reviewed_flag", 0) or 0),
        "reviewed_at": getattr(log, "reviewed_at", None),
        "reviewed_by": _safe_text(getattr(log, "reviewed_by", "")),
        "manual_override": int(getattr(log, "manual_override", 0) or 0),
        "skip_reason": _safe_text(getattr(log, "skip_reason", "")),
        "skip_reason_label": _skip_reason_label(getattr(log, "skip_reason", "")),
        "audit_run_mode": _safe_text(getattr(log, "audit_run_mode", "")),
        "superseded_by": getattr(log, "superseded_by", None),
        "superseded_at": getattr(log, "superseded_at", None),
        "error_msg": _safe_text(log.error_msg),
        "failure_reason": _failure_reason(log),
        "alert_level": _safe_text(log.alert_level),
        **derived,
    })


def _delete_push_logs(db: Session, log_ids: list[int]) -> int:
    ids = sorted({int(item) for item in log_ids if int(item) > 0})
    if not ids:
        return 0

    # 先记下待恢复引用，再删目标，避免仍占唯一槽的目标与恢复行冲突。
    # 同身份的多次历史尝试不能全部恢复为 success 当前（061/D4）。
    references = db.query(PushLog).filter(
        PushLog.superseded_by.in_(ids), PushLog.id.notin_(ids),
    ).all()

    feedback_ids = [
        row[0]
        for row in db.query(QCFeedback.id).filter(QCFeedback.push_log_id.in_(ids)).all()
    ]
    if feedback_ids:
        db.query(QCFeedbackHistory).filter(QCFeedbackHistory.feedback_id.in_(feedback_ids)).delete(synchronize_session=False)
        db.query(QCFeedback).filter(QCFeedback.id.in_(feedback_ids)).delete(synchronize_session=False)
    db.query(AuditDimensionResult).filter(AuditDimensionResult.push_log_id.in_(ids)).delete(synchronize_session=False)
    db.query(AuditConclusion).filter(AuditConclusion.push_log_id.in_(ids)).delete(synchronize_session=False)
    deleted = db.query(PushLog).filter(PushLog.id.in_(ids)).delete(synchronize_session=False)
    groups = {}
    for row in references:
        if row.status == "success" and row.source_record_key:
            identity = (row.source_record_key, row.audit_type_code, row.audit_run_mode)
            groups.setdefault(identity, []).append(row)
        else:
            row.superseded_by = None
            row.superseded_at = None

    from app.services.qc_status_semantics import is_qc_usable
    for (key, code, mode), rows in groups.items():
        current = db.query(PushLog).filter(
            PushLog.source_record_key == key, PushLog.audit_type_code == code,
            PushLog.audit_run_mode == mode, PushLog.status == "success",
            PushLog.superseded_by.is_(None),
        ).first()
        # 优先保留仍在位的当前；无当前时优先恢复可用结果，兼容历史空解析状态。
        keeper = current or max(rows, key=lambda row: (
            is_qc_usable(row.status, row.parse_status, row.contract_valid)
            or (not row.parse_status and row.contract_valid is not False), row.id,
        ))
        for row in rows:
            row.superseded_by = None if row.id == keeper.id else keeper.id
            row.superseded_at = None if row.id == keeper.id else datetime.now()
    db.commit()
    return int(deleted or 0)


def _to_push_log_detail(log: PushLog, registry: AuditTypeRegistry | None = None) -> PushLogDetail:
    registry = registry or AuditTypeRegistry()
    item = _to_push_log_item(log, registry=registry).model_dump()
    audit_type = registry.get_or_default(getattr(log, "audit_type_code", "") or "")
    item.update({
        "workflow_run_id": _safe_text(log.workflow_run_id),
        "task_id": _safe_text(log.task_id),
        "ai_result": _safe_text(log.ai_result),
        "mr_text": _safe_text(log.mr_text),
        "request_json": _safe_text(log.request_json),
        "response_json": _safe_text(log.response_json),
        "parse_status": _safe_text(log.parse_status),
        "parse_error": _safe_text(log.parse_error),
        "ai_version": _safe_text(log.ai_version) or "1.0",
        "audit_type_display": audit_type.display.model_dump() if audit_type.display else None,
    })
    return PushLogDetail.model_validate(item)


@router.get("", response_model=PaginatedLogs, summary="分页查询推送日志")
def query_logs(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=1000),
    status: str = Query(None, description="success|failed|skipped|pending"),
    dept: str = Query(None),
    date_from: str = Query(None, description="按查询日期筛选 yyyy-mm-dd"),
    date_to: str = Query(None, description="按查询日期筛选 yyyy-mm-dd"),
    push_time_from: str = Query(None, description="按推送时间筛选 yyyy-mm-dd"),
    push_time_to: str = Query(None, description="按推送时间筛选 yyyy-mm-dd"),
    patient_id: str = Query(None),
    patient_name: str = Query(None),
    audit_type_code: str = Query(None, description="核查类型编码"),
    reviewed_flag: int = Query(None, ge=0, le=1, description="人工复核标记：0未复核/1已复核"),
    manual_override: int = Query(None, ge=0, le=1, description="手动覆盖标记：0否/1是"),
    skip_reason: str = Query(None, description="跳过原因筛选"),
    discharge_dept_name: str = Query(None, description="出院科室筛选"),
    severity: str = Query(None, description="严重度筛选 high/medium/low"),
    hide_superseded: bool = Query(True, description="默认隐藏已被替代的历史版本（当前结果视图）"),
    include_superseded: bool = Query(False, description="管理审计：包含历史版本（优先于 hide_superseded）"),
    alert_level: str = Query(None, description="告警级别 red/yellow/blue/gray"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("view_reports")),
):
    from app.services.current_result_filter import apply_current_result_filter
    q = db.query(PushLog)
    q = apply_push_log_visibility(q, current_user, db)
    # 默认当前结果；include_superseded=true 时展示完整替代链
    q = apply_current_result_filter(q, include_superseded=bool(include_superseded) or not hide_superseded)
    if status:
        q = q.filter(PushLog.status == status)
    if dept:
        q = q.filter(PushLog.dept == dept)
    if date_from:
        q = q.filter(PushLog.query_date >= date_from)
    if date_to:
        q = q.filter(PushLog.query_date <= date_to)
    if push_time_from:
        from_dt = _parse_day(push_time_from, "push_time_from")
        q = q.filter(PushLog.push_time >= from_dt)
    if push_time_to:
        to_dt = _parse_day(push_time_to, "push_time_to") + timedelta(days=1)
        q = q.filter(PushLog.push_time < to_dt)
    if patient_id:
        q = q.filter(PushLog.patient_id.contains(patient_id))
    if patient_name:
        q = q.filter(PushLog.patient_name.contains(patient_name))
    if audit_type_code:
        if audit_type_code == "progress_vs_nursing":
            from sqlalchemy import or_
            q = q.filter(or_(PushLog.audit_type_code == audit_type_code, PushLog.audit_type_code == "", PushLog.audit_type_code.is_(None)))
        else:
            q = q.filter(PushLog.audit_type_code == audit_type_code)
    if reviewed_flag is not None:
        q = q.filter(PushLog.reviewed_flag == reviewed_flag)
    if manual_override is not None:
        q = q.filter(PushLog.manual_override == manual_override)
    if skip_reason:
        q = q.filter(PushLog.skip_reason == skip_reason)
    if severity:
        q = q.filter(PushLog.severity == severity)
    if alert_level:
        q = q.filter(PushLog.alert_level == alert_level)
    if discharge_dept_name:
        q = _filter_discharge_dept(q, discharge_dept_name)

    total = q.count()
    # WP01 T4：列表页 defer 7.45GB 大 CLOB（mr_text/response_json/ai_result）；
    # request_json 保留（列表行提取 admission/discharge dept 用）。单条详情端点不 defer。
    items = (
        q.options(defer(PushLog.mr_text), defer(PushLog.response_json), defer(PushLog.ai_result))
        .order_by(desc(PushLog.push_time))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    registry = AuditTypeRegistry()

    return PaginatedLogs(
        total=total,
        page=page,
        limit=limit,
        items=[_to_push_log_item(i, registry=registry) for i in items],
    )


@router.get("/filters/options", summary="获取日志筛选选项")
def get_log_filter_options(db: Session = Depends(get_db), current_user: User = Depends(require_permission("view_reports"))):
    # WP01 T4：300s TTL 缓存（按用户可见范围区分 key）
    scope_key = "all"
    if current_user is not None and not is_admin_user(db, current_user):
        scope_key = ",".join(sorted(visible_dept_names(db, current_user) or [])) or "none"
    cache_key = f"logs:filter_options:{scope_key}"
    cached = app_ttl_cache.get(cache_key)
    if cached is not None:
        return cached
    payload = _log_filter_options_uncached(db, current_user=current_user)
    app_ttl_cache.set(cache_key, payload, 300)
    return payload


def _log_filter_options_uncached(db: Session, current_user=None) -> dict:
    base_q = apply_push_log_visibility(db.query(PushLog), current_user, db)
    total = base_q.count()

    reviewed_0 = base_q.filter(PushLog.reviewed_flag == 0).count()
    reviewed_1 = base_q.filter(PushLog.reviewed_flag == 1).count()

    override_0 = base_q.filter(PushLog.manual_override == 0).count()
    override_1 = base_q.filter(PushLog.manual_override == 1).count()

    reason_rows = (
        base_q.with_entities(PushLog.skip_reason, func.count(PushLog.id))
        .filter(PushLog.skip_reason.isnot(None))
        .group_by(PushLog.skip_reason)
        .order_by(desc(func.count(PushLog.id)))
        .all()
    )
    alert_rows = (
        base_q.with_entities(PushLog.alert_level, func.count(PushLog.id))
        .filter(PushLog.alert_level.isnot(None))
        .group_by(PushLog.alert_level)
        .all()
    )
    ALERT_LABELS = {"red": "红灯", "yellow": "黄灯", "blue": "蓝灯", "gray": "灰灯"}
    registry = AuditTypeRegistry()

    return {
        "total": int(total),
        "reviewed_flag_options": [
            {"value": 0, "label": "未复核", "count": int(reviewed_0)},
            {"value": 1, "label": "已复核", "count": int(reviewed_1)},
        ],
        "manual_override_options": [
            {"value": 0, "label": "未覆盖", "count": int(override_0)},
            {"value": 1, "label": "已覆盖", "count": int(override_1)},
        ],
        "skip_reason_options": [
            {
                "value": str(reason),
                "label": _SKIP_REASON_LABELS.get(str(reason), str(reason)),
                "count": int(cnt),
            }
            for reason, cnt in reason_rows
            if str(reason or "").strip()
        ],
        "audit_type_options": [
            {"value": item.code, "label": item.name}
            for item in registry.list_all()
        ],
        "alert_level_options": [
            {"value": str(lv), "label": ALERT_LABELS.get(str(lv), str(lv)), "count": int(cnt)}
            for lv, cnt in alert_rows
            if str(lv or "").strip()
        ],
        "dept_options": _list_distinct_depts(db, current_user=current_user),
    }


@router.get("/dept-options", summary="获取科室筛选下拉选项")
def get_dept_options(db: Session = Depends(get_db), current_user: User = Depends(require_permission("view_reports"))):
    return {"items": _list_distinct_depts(db, current_user=current_user)}


def _list_distinct_depts(db: Session, current_user=None) -> list[dict]:
    # WP01 T4：300s TTL 缓存（按用户可见范围区分 key；admin 全院共享一个 key）
    scope_key = "all"
    if current_user is not None and not is_admin_user(db, current_user):
        scope_key = ",".join(sorted(visible_dept_names(db, current_user) or [])) or "none"
    cache_key = f"logs:dept_options:{scope_key}"
    cached = app_ttl_cache.get(cache_key)
    if cached is not None:
        return cached
    result = _list_distinct_depts_uncached(db, current_user=current_user)
    app_ttl_cache.set(cache_key, result, 300)
    return result


def _list_distinct_depts_uncached(db: Session, current_user=None) -> list[dict]:
    # 非 admin 先取可见科室，仅查这些科室的日志计数，避免全表扫描
    if current_user is not None and not is_admin_user(db, current_user):
        visible = visible_dept_names(db, current_user)
        if not visible:
            return []
        rows = (
            db.query(PushLog.dept, func.count(PushLog.id))
            .filter(PushLog.dept.isnot(None), PushLog.dept.in_(visible))
            .group_by(PushLog.dept)
            .order_by(desc(func.count(PushLog.id)))
            .limit(200)
            .all()
        )
        return [
            {"value": str(dept or "").strip(), "label": str(dept or "").strip(), "count": int(cnt)}
            for dept, cnt in rows
            if str(dept or "").strip()
        ]

    # admin：合并日志科室计数 + 业务库全量科室
    log_rows = (
        db.query(PushLog.dept, func.count(PushLog.id))
        .filter(PushLog.dept.isnot(None))
        .group_by(PushLog.dept)
        .order_by(desc(func.count(PushLog.id)))
        .limit(200)
        .all()
    )
    count_map: dict[str, int] = {}
    for dept, cnt in log_rows:
        key = str(dept or "").strip()
        if key:
            count_map[key] = int(cnt)

    biz_depts: set[str] = set()
    try:
        from app.config import decrypt_value, load_config as _load_cfg
        from app.oracle_client import fetch_department_list
        from app.postgresql_client import fetch_pg_department_list

        cfg_all = _load_cfg()
        data_source = (cfg_all.get("data_source", {}) or {}).get("type", "oracle")
        if data_source == "fixture":
            # fixture 演示数据源不 import cx_Oracle，直接用内置 12 科室（037 RP-D）
            from app.demo_support.dataset import DEPARTMENTS as _DEMO_DEPTS
            biz_depts = {name for _code, name in _DEMO_DEPTS}
        elif data_source == "postgresql":
            cfg = (cfg_all.get("postgresql") or {}).copy()
            cfg["password"] = decrypt_value(cfg.get("password_enc", "")) if cfg.get("password_enc") else ""
            depts = fetch_pg_department_list(cfg)
            biz_depts = {str(d).strip() for d in depts if str(d or "").strip()}
        elif data_source == "oracle":
            cfg = (cfg_all.get("oracle") or {}).copy()
            cfg["password"] = decrypt_value(cfg.get("password_enc", "")) if cfg.get("password_enc") else ""
            depts = fetch_department_list(cfg)
            biz_depts = {str(d).strip() for d in depts if str(d or "").strip()}
        else:
            logger.warning("未知数据源类型 %s，业务科室候选仅使用日志已有科室", data_source)
    except Exception as exc:
        logger.warning("业务科室列表查询失败（仅使用日志已有科室）: %s", exc)

    all_depts: set[str] = set(count_map.keys()) | biz_depts
    items = [
        {"value": dept, "label": dept, "count": count_map.get(dept, 0)}
        for dept in sorted(all_depts)
    ]
    return items


@router.get("/skip-reasons/stats", summary="跳过原因统计")
def get_skip_reason_stats(
    date_from: str = Query(None),
    date_to: str = Query(None),
    push_time_from: str = Query(None),
    push_time_to: str = Query(None),
    dept: str = Query(None),
    audit_type_code: str = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("view_reports")),
):
    q = db.query(PushLog.skip_reason, func.count(PushLog.id)).filter(PushLog.status == "skipped")
    q = apply_push_log_visibility(q, current_user, db)

    if date_from:
        q = q.filter(PushLog.query_date >= date_from)
    if date_to:
        q = q.filter(PushLog.query_date <= date_to)
    if push_time_from:
        from_dt = _parse_day(push_time_from, "push_time_from")
        q = q.filter(PushLog.push_time >= from_dt)
    if push_time_to:
        to_dt = _parse_day(push_time_to, "push_time_to") + timedelta(days=1)
        q = q.filter(PushLog.push_time < to_dt)
    if dept:
        q = q.filter(PushLog.dept == dept)
    if audit_type_code:
        if audit_type_code == "progress_vs_nursing":
            from sqlalchemy import or_
            q = q.filter(or_(PushLog.audit_type_code == audit_type_code, PushLog.audit_type_code == "", PushLog.audit_type_code.is_(None)))
        else:
            q = q.filter(PushLog.audit_type_code == audit_type_code)

    q = q.group_by(PushLog.skip_reason).order_by(desc(func.count(PushLog.id)))
    rows = q.all()

    total = sum(count for _, count in rows)
    items = []
    for reason, count in rows:
        label = _SKIP_REASON_LABELS.get(reason or "", reason or "未知原因")
        items.append({
            "reason": reason or "",
            "label": label,
            "count": count,
            "percent": round(count / total * 100, 2) if total else 0,
        })

    return {
        "total_skipped": total,
        "items": items,
    }


# 注意：/export/csv 必须在 /{log_id} 之前定义，否则 "export" 会被当作 log_id 解析
@router.get("/export/csv", summary="导出 CSV")
def export_csv(
    status: str = Query(None),
    dept: str = Query(None),
    date_from: str = Query(None),
    date_to: str = Query(None),
    reviewed_flag: int = Query(None, ge=0, le=1),
    manual_override: int = Query(None, ge=0, le=1),
    skip_reason: str = Query(None),
    patient_id: str = Query(None),
    severity: str = Query(None, description="严重度筛选 high/medium/low"),
    audit_type_code: str = Query(None),
    patient_name: str = Query(None),
    discharge_dept_name: str = Query(None),
    hide_superseded: bool = Query(True, description="默认只导出当前结果"),
    include_superseded: bool = Query(False, description="管理审计：导出含历史版本"),
    alert_level: str = Query(None, description="告警级别 red/yellow/blue/gray"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("export_reports")),
    request: Request = None,
):
    from app.services.current_result_filter import apply_current_result_filter
    q = db.query(PushLog)
    q = apply_push_log_visibility(q, current_user, db)
    q = apply_current_result_filter(q, include_superseded=bool(include_superseded) or not hide_superseded)
    if status:
        q = q.filter(PushLog.status == status)
    if dept:
        q = q.filter(PushLog.dept.like(f"%{dept}%"))
    if date_from:
        q = q.filter(PushLog.query_date >= date_from)
    if date_to:
        q = q.filter(PushLog.query_date <= date_to)
    if reviewed_flag is not None:
        q = q.filter(PushLog.reviewed_flag == reviewed_flag)
    if manual_override is not None:
        q = q.filter(PushLog.manual_override == manual_override)
    if skip_reason:
        q = q.filter(PushLog.skip_reason == skip_reason)
    if patient_name:
        q = q.filter(PushLog.patient_name.contains(patient_name))
    if patient_id:
        # F-1 修复（2026-10-04）：与列表同语义（contains），导出范围与列表筛选一致
        q = q.filter(PushLog.patient_id.contains(patient_id))
    if severity:
        q = q.filter(PushLog.severity == severity)
    if discharge_dept_name:
        q = _filter_discharge_dept(q, discharge_dept_name)
    if audit_type_code:
        if audit_type_code == "progress_vs_nursing":
            from sqlalchemy import or_
            q = q.filter(or_(PushLog.audit_type_code == audit_type_code, PushLog.audit_type_code == "", PushLog.audit_type_code.is_(None)))
        else:
            q = q.filter(PushLog.audit_type_code == audit_type_code)
    if alert_level:
        q = q.filter(PushLog.alert_level == alert_level)

    EXPORT_MAX_ROWS = 10000
    logs = q.order_by(desc(PushLog.push_time)).limit(EXPORT_MAX_ROWS).all()

    output = io.StringIO()
    writer = csv.writer(output)
    registry = AuditTypeRegistry()
    writer.writerow([
        "ID", "推送时间", "触发类型", "查询日期", "患者ID", "姓名",
        "在院科室", "入院科室", "出院科室", "核查类型编码", "核查类型", "状态",
        "解析状态", "传输成功", "质控可用", "质控展示状态",
        "已复核", "手动覆盖", "跳过原因",
        "运行模式", "终末覆盖", "覆盖者ID",
        "不一致", "严重程度", "风险分", "耗时(ms)", "重试次数", "错误信息",
    ])
    from app.services.qc_status_semantics import enrich_log_status_fields
    for log in logs:
        audit_type = registry.get_or_default(getattr(log, "audit_type_code", "") or "")
        admission = _extract_dept_from_request(log, "admission_dept_name")
        discharge = _extract_dept_from_request(log, "discharge_dept_name")
        superseded = ""
        if getattr(log, "superseded_by", None):
            superseded = f"是(PushLog #{log.superseded_by})"
        derived = enrich_log_status_fields(log.status, getattr(log, "parse_status", ""))
        writer.writerow([
            log.id, log.push_time, log.trigger_type, log.query_date,
            log.patient_id, log.patient_name, log.dept, admission, discharge, audit_type.code, audit_type.name, log.status,
            derived["parse_status"],
            "是" if derived["transport_success"] else "否",
            "是" if derived["qc_usable"] else "否",
            derived["qc_display_label"],
            "是" if int(getattr(log, "reviewed_flag", 0) or 0) == 1 else "否",
            "是" if int(getattr(log, "manual_override", 0) or 0) == 1 else "否",
            _safe_text(getattr(log, "skip_reason", "")),
            _safe_text(getattr(log, "audit_run_mode", "")),
            "是" if getattr(log, "superseded_by", None) else "否",
            str(getattr(log, "superseded_by", "") or ""),
            "是" if log.inconsistency else "否", log.severity,
            int(getattr(log, "risk_score", 0) or 0), log.elapsed_ms, log.retry_count, log.error_msg,
        ])

    output.seek(0)
    filename = f"push_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    # 记录导出审计日志（035/RP3：filter_criteria 附口径元数据块，CSV 字节保持不变）
    exported_dates = [str(log.query_date or "") for log in logs if log.query_date]
    export_meta = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": "Asia/Shanghai",
        "date_from": min(exported_dates) if exported_dates else None,
        "date_to": max(exported_dates) if exported_dates else None,
        "semantics": "all-results" if (include_superseded or not hide_superseded) else "current-only",
        "row_cap": EXPORT_MAX_ROWS,
        "row_cap_hit": len(logs) >= EXPORT_MAX_ROWS,
    }
    try:
        record_export_audit(
            db=db,
            user_id=current_user.id,
            username=current_user.username or "",
            export_type="push_log",
            export_format="csv",
            filter_criteria={
                "status": status,
                "dept": dept,
                "date_from": date_from,
                "date_to": date_to,
                "reviewed_flag": reviewed_flag,
                "manual_override": manual_override,
                "skip_reason": skip_reason,
                "audit_type_code": audit_type_code,
                "patient_id": patient_id,
                "severity": severity,
                "hide_superseded": hide_superseded,
                "alert_level": alert_level,
                "meta": export_meta,
            },
            record_count=len(logs),
            status="success",
            request=request,
        )
    except Exception as exc:
        logger = logging.getLogger(__name__)
        logger.error("导出审计日志记录失败: %s", exc, exc_info=True)

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/{log_id}", response_model=PushLogDetail, summary="日志详情（含完整AI结果）")
def get_log_detail(log_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_permission("view_reports"))):
    q = db.query(PushLog).filter(PushLog.id == log_id)
    q = apply_push_log_visibility(q, current_user, db)
    log = q.first()
    if not log:
        raise HTTPException(status_code=404, detail="日志不存在")
    detail = _to_push_log_detail(log, registry=AuditTypeRegistry()).model_dump()
    stored_audit = _build_stored_audit_snapshot(log_id, db)
    dify_result = _parse_dify_result_payload(log.response_json, log.ai_result)
    detail["stored_audit"] = stored_audit
    detail["audit_result"] = _build_audit_result_payload(stored_audit)
    detail["raw_debug"] = _build_raw_debug_payload(log, dify_result, stored_audit)
    return PushLogDetail.model_validate(detail)


@router.delete("/bulk/delete", response_model=MessageResponse, summary="批量删除推送日志")
def delete_logs_bulk(body: PushLogBulkDeleteRequest, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _require_admin(current_user, db)
    deleted = _delete_push_logs(db, body.log_ids)
    return MessageResponse(message="推送日志已删除", success=True, data={"requested": len(body.log_ids), "deleted": deleted})


@router.delete("/{log_id}", response_model=MessageResponse, summary="删除推送日志")
def delete_log(log_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    _require_admin(current_user, db)
    deleted = _delete_push_logs(db, [log_id])
    if not deleted:
        raise HTTPException(status_code=404, detail="日志不存在")
    return MessageResponse(message="推送日志已删除", success=True, data={"deleted": deleted})


@router.post("/{log_id}/retry", response_model=MessageResponse, summary="单条重推")
def retry_single(log_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_permission("manage_push"))):
    q = db.query(PushLog).filter(PushLog.id == log_id)
    q = apply_push_log_visibility(q, current_user, db)
    log = q.first()
    if not log:
        raise HTTPException(status_code=404, detail="日志不存在")

    config = load_config()
    push_settings = ConfigParser.get_push_settings(config)
    max_retry = push_settings["max_retry"]

    if log.retry_count >= max_retry:
        return MessageResponse(message=f"已达最大重试次数({max_retry})", success=False)

    if not log.request_json and not log.mr_text:
        return MessageResponse(message="无原始推送内容，无法重推", success=False)

    dify_cfg = ConfigParser.parse_dify_config(config)
    payload = json.loads(log.request_json) if log.request_json else log.mr_text
    dify_input = log.mr_text or (
        json.dumps(payload, ensure_ascii=False) if isinstance(payload, (dict, list)) else str(payload or "")
    )
    audit_type = AuditTypeRegistry().get_or_default(str(getattr(log, "audit_type_code", "") or ""))
    result = push_to_dify(
        dify_input,
        dify_cfg,
        log.patient_id,
        audit_type_code=str(getattr(log, "audit_type_code", "") or ""),
        expected_dimensions_override=list(audit_type.dimension_codes or []) or None,
    )

    parsed = result.get("parsed_output", {}) or {}
    parse_ok = bool(parsed.get("parse_success"))
    if not parse_ok:
        # 003-C：没有 attempt 表时，失败重推不得破坏既有可用结果。
        # 只记录重试次数和脱敏错误；保留原 status/parse_status/维度/结论作为当前结果。
        log.retry_count += 1
        log.error_msg = str(result.get("parse_error") or result.get("error") or "retry_parse_failed")[:500]
        log.elapsed_ms = result.get("elapsed_ms", 0)
        db.commit()
        return MessageResponse(
            message="重推传输完成但结构化解析失败，已保留原有质控结果",
            success=False,
            data={"transport_status": result.get("status", "failed"), "qc_usable": False},
        )

    log.status = result.get("status", "failed")
    log.pushed_flag = 1 if result.get("status") == "success" else 0
    log.reviewed_flag = 0
    log.reviewed_at = None
    log.reviewed_by = ""
    log.manual_override = 0
    log.skip_reason = ""
    log.workflow_run_id = result.get("workflow_run_id", "")
    log.task_id = result.get("task_id", "")
    log.ai_result = json.dumps(result.get("result", {}), ensure_ascii=False)
    log.response_json = json.dumps(result.get("result", {}), ensure_ascii=False)
    log.inconsistency = 1 if result.get("inconsistency") else 0
    log.severity = result.get("severity", "")
    log.risk_score = result.get("risk_score", 0)
    log.error_msg = result.get("error", "")
    log.elapsed_ms = result.get("elapsed_ms", 0)
    log.parse_status = "success"
    log.parse_error = result.get("parse_error", "")
    log.ai_version = result.get("parsed_output", {}).get("version", "1.0")
    log.alert_level = result.get("parsed_output", {}).get("alert_level", "")
    log.retry_count += 1
    log.push_time = datetime.now()
    log.trigger_type = "retry"

    # 仅可用结果才原子替换旧结构化结果，并复用统一 mapper 保存 extra_json。
    from app.services.audit_result_writer import clear_audit_results, save_audit_results
    clear_audit_results(db, log_id)
    save_audit_results(db, log_id, result, str(getattr(log, "audit_type_code", "") or ""))

    if result.get("status") == "success" and parse_ok:
        from app.services.push_log_supersede import ensure_supersede
        ensure_supersede(db, log)

    db.commit()
    return MessageResponse(
        message=f"重推完成，状态: {result.get('status')}",
        success=result.get("status") == "success" and parse_ok,
    )


@router.get("/{log_id}/marker", summary="查询推送标记")
def get_push_marker(log_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    log = db.query(PushLog).filter(PushLog.id == log_id).first()
    if not log:
        raise HTTPException(status_code=404, detail="日志不存在")
    return {
        "log_id": log.id,
        "patient_id": _safe_text(log.patient_id),
        "visit_number": _safe_text(log.visit_number),
        "pushed_flag": int(log.pushed_flag or 0),
        "reviewed_flag": int(log.reviewed_flag or 0),
        "reviewed_at": log.reviewed_at.isoformat() if getattr(log, "reviewed_at", None) else "",
        "reviewed_by": _safe_text(getattr(log, "reviewed_by", "")),
        "manual_override": int(getattr(log, "manual_override", 0) or 0),
        "skip_reason": _safe_text(getattr(log, "skip_reason", "")),
    }


@router.post("/{log_id}/marker", response_model=MessageResponse, summary="手动更新推送标记")
def update_push_marker(
    log_id: int,
    body: PushMarkerUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_admin(current_user, db)
    log = db.query(PushLog).filter(PushLog.id == log_id).first()
    if not log:
        raise HTTPException(status_code=404, detail="日志不存在")

    log.reviewed_flag = int(body.reviewed_flag)
    log.reviewed_at = datetime.now() if body.reviewed_flag == 1 else None
    log.reviewed_by = _safe_text(current_user.username)
    log.manual_override = int(body.manual_override)
    log.skip_reason = _safe_text(body.skip_reason)
    db.commit()
    return MessageResponse(message="推送标记已更新")
