"""
患者质控总览 API
以 patient_id + visit_number + dept 为中心，聚合展示该患者本次住院的所有质控结果。
"""
import csv
import io
import json
import logging
import re
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import or_, text
from sqlalchemy.orm import Session, defer as orm_defer

from app.database import get_db, engine as _db_engine
from app.security_utils import public_error_message
from app.models import (
    PushLog, AuditConclusion, AuditDimensionResult,
    QCFeedback, QCFeedbackHistory, User, Department,
)
from app.services.patient_snapshot import extract_patient_snapshot
from app.services.export_audit_service import record_export_audit
from app.permissions import require_role, require_permission, get_user_role
from app.auth import get_current_user
from app.schemas import QuickActionRequest, MessageResponse
from app.services.dept_visibility import apply_push_log_visibility, visible_dept_names

logger = logging.getLogger(__name__)
router = APIRouter()

# 严重度排序
_SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1, "": 0, None: 0}
_SEVERITY_RANK_MAP = {"high": 3, "medium": 2, "low": 1}
_VALID_SEVERITIES = frozenset(_SEVERITY_RANK_MAP.keys())
_VALID_FEEDBACK_STATUSES = frozenset({"pending", "rectified", "closed"})

# 问题维度判断
_ISSUE_STATUSES = {"fail", "warning", "risk"}

# 患者标识类筛选：审计中不得写原文
_SENSITIVE_FILTER_KEYS = frozenset({
    "patient_id", "patient_name", "admission_no", "visit_number",
})


def _safe_json_loads(value, default=None):
    if isinstance(value, (dict, list)):
        return value
    text = str(value or "").strip()
    if not text:
        return default or {}
    try:
        return json.loads(text)
    except Exception:
        return default or {}


def _format_dt(dt: Optional[datetime]) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""


# 病历正文（mr_text）字段回退解析：结构化字段缺失时按常见文书标签正则提取
_MR_TEXT_FIELD_LABELS = {
    "admission_date": ("入院日期", "入院时间"),
    "discharge_date": ("出院日期", "出院时间"),
    "admission_diagnosis": ("入院诊断", "初步诊断"),
    "discharge_main_diagnosis": ("出院主诊断", "出院诊断"),
    "admission_dept_name": ("入院科室",),
    "discharge_dept_name": ("出院科室",),
}

# 文书常见表头词：捕获值恰为表头词时说明该字段实为空白（如「出院日期：\n出院科室」），不得误取
_MR_TEXT_HEADER_WORDS = {
    "患者姓名", "姓名", "性别", "年龄", "科室", "病区", "住院号", "床号",
    "记录时间", "入院日期", "入院时间", "出院日期", "出院时间",
    "入院科室", "出院科室", "入院诊断", "出院诊断", "初步诊断", "出院主诊断",
}


def _extract_from_mr_text(mr_text: str) -> dict:
    """从病历正文文本中提取患者关键字段（值为标签后同行的非空内容）。"""
    out: dict[str, str] = {}
    if not mr_text:
        return out
    for field, labels in _MR_TEXT_FIELD_LABELS.items():
        for label in labels:
            m = re.search(re.escape(label) + r"\s*[:：]\s*[\r\n]*\s*([^\r\n]+)", mr_text)
            if m:
                value = m.group(1).strip().strip("：:")
                if value and value not in _MR_TEXT_HEADER_WORDS:
                    out[field] = value
                    break
    return out


def _extract_evidence_summary(payload_json: str) -> str:
    try:
        payload = json.loads(payload_json or "{}")
        return payload.get("evidence_summary") or payload.get("evidence_title") or ""
    except Exception:
        return ""


def _get_snapshot_info(log: PushLog) -> dict:
    """从 push_log 的 request_json 中提取患者快照。"""
    return extract_patient_snapshot(log)


def _is_issue(dim: AuditDimensionResult) -> bool:
    """判断一个维度是否为问题。"""
    return (
        dim.status in _ISSUE_STATUSES
        or (dim.severity or "") in {"high", "medium"}
        or bool((dim.issue_summary or "").strip())
    )


def _alert_level_for_severity(severity: str) -> str:
    return {"high": "red", "medium": "yellow", "low": "blue"}.get(severity, "")


def _clean_filter_text(value: Optional[str]) -> Optional[str]:
    text = (value or "").strip()
    return text or None


def _parse_patient_qc_date(value: Optional[str], *, end_of_day: bool = False, strict: bool = False):
    """解析 YYYY-MM-DD。strict=True 时非法日期抛出 ValueError。"""
    text = _clean_filter_text(value)
    if not text:
        return None
    try:
        dt = datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        if strict:
            raise ValueError(f"invalid date format: {text}")
        return None
    if end_of_day:
        return dt.replace(hour=23, minute=59, second=59)
    return dt


def normalize_patient_qc_filters(
    *,
    patient_id: Optional[str] = None,
    patient_name: Optional[str] = None,
    admission_no: Optional[str] = None,
    visit_number: Optional[str] = None,
    dept: Optional[str] = None,
    discharge_dept_name: Optional[str] = None,
    severity: Optional[str] = None,
    audit_type_code: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    strict: bool = False,
) -> dict:
    """规范化患者质控筛选。

    strict=True（导出）：非法日期/枚举抛 ValueError，由路由转为 422。
    strict=False（列表）：非法日期忽略，非法 severity 不生效，status 原样参与查询。
    """
    severity_val = _clean_filter_text(severity)
    status_val = _clean_filter_text(status)
    if strict:
        if severity_val and severity_val not in _VALID_SEVERITIES:
            raise ValueError(f"invalid severity: {severity_val}")
        if status_val and status_val not in _VALID_FEEDBACK_STATUSES:
            raise ValueError(f"invalid status: {status_val}")
    elif severity_val and severity_val not in _VALID_SEVERITIES:
        severity_val = None

    return {
        "patient_id": _clean_filter_text(patient_id),
        "patient_name": _clean_filter_text(patient_name),
        "admission_no": _clean_filter_text(admission_no),
        "visit_number": _clean_filter_text(visit_number),
        "dept": _clean_filter_text(dept),
        "discharge_dept_name": _clean_filter_text(discharge_dept_name),
        "severity": severity_val,
        "audit_type_code": _clean_filter_text(audit_type_code),
        "status": status_val,
        "date_from": _parse_patient_qc_date(date_from, strict=strict),
        "date_to": _parse_patient_qc_date(date_to, end_of_day=True, strict=strict),
        "date_from_raw": _clean_filter_text(date_from),
        "date_to_raw": _clean_filter_text(date_to),
    }


def build_patient_qc_base_filters(
    filters: dict,
    *,
    visible_depts: Optional[list] = None,
    enforce_dept_scope: bool = False,
) -> list:
    """构造与列表一致的当前结果 + 文本/日期/科室筛选条件（列表与导出共用）。

    enforce_dept_scope=True 时：
    - visible_depts is None：管理员全院（不加科室过滤）
    - visible_depts=[]：无可见科室，返回空结果
    - 非空列表：仅这些科室名称
    """
    from sqlalchemy import or_
    from sqlalchemy.sql.expression import false as sql_false

    base_filters = [
        PushLog.status == "success",
        PushLog.superseded_by.is_(None),
        or_(PushLog.contract_valid.is_(None), PushLog.contract_valid == 1),
    ]
    if filters.get("date_from") is not None:
        base_filters.append(PushLog.push_time >= filters["date_from"])
    if filters.get("date_to") is not None:
        base_filters.append(PushLog.push_time <= filters["date_to"])
    if filters.get("audit_type_code"):
        base_filters.append(PushLog.audit_type_code == filters["audit_type_code"])
    if filters.get("patient_id"):
        base_filters.append(PushLog.patient_id.like(f"%{filters['patient_id']}%"))
    if filters.get("patient_name"):
        base_filters.append(PushLog.patient_name.like(f"%{filters['patient_name']}%"))
    if filters.get("admission_no"):
        base_filters.append(PushLog.admission_no.like(f"%{filters['admission_no']}%"))
    if filters.get("visit_number"):
        base_filters.append(PushLog.visit_number == filters["visit_number"])
    if filters.get("dept"):
        base_filters.append(PushLog.dept.like(f"%{filters['dept']}%"))
    if filters.get("discharge_dept_name"):
        # WP01 T4（064 总计划）混合条件：新数据走独立列 discharge_dept（索引化），
        # 历史行（discharge_dept IS NULL/空串）保留原 request_json 匹配兜底——
        # 回填脚本跑完后 NULL 行趋近 0，dbms_lob CLOB 扫描自然消失。
        dept_name = filters["discharge_dept_name"]
        if _db_engine.dialect.name == "oracle":
            pattern = f'"discharge_dept_name": "{dept_name}"'
            legacy = text("dbms_lob.instr(request_json, :pattern) > 0").bindparams(pattern=pattern)
        else:
            legacy = PushLog.request_json.like(f'%discharge_dept_name%{dept_name}%')
        base_filters.append(or_(
            PushLog.dept == dept_name,
            PushLog.discharge_dept == dept_name,
            (PushLog.discharge_dept.is_(None) | (PushLog.discharge_dept == "")) & legacy,
        ))
    if enforce_dept_scope:
        if visible_depts is None:
            pass  # admin 全院
        elif not visible_depts:
            base_filters.append(sql_false())
        else:
            base_filters.append(PushLog.dept.in_(list(visible_depts)))
    return base_filters


def build_patient_qc_grouped_query(
    db: Session,
    filters: dict,
    *,
    current_user: Optional[User] = None,
):
    """按 patient_id + visit_number + dept 分组的聚合查询（列表与导出共用）。"""
    from sqlalchemy import func, case

    if current_user is not None:
        base_filters = build_patient_qc_base_filters(
            filters,
            visible_depts=visible_dept_names(db, current_user),
            enforce_dept_scope=True,
        )
    else:
        base_filters = build_patient_qc_base_filters(filters)
    severity = filters.get("severity")
    status = filters.get("status")

    severity_rank_expr = case(
        (AuditDimensionResult.severity == "high", 3),
        (AuditDimensionResult.severity == "medium", 2),
        (AuditDimensionResult.severity == "low", 1),
        else_=0,
    )

    base = db.query(
        PushLog.patient_id.label("pid"),
        PushLog.visit_number.label("vn"),
        PushLog.dept.label("dp"),
        func.count(PushLog.id).label("push_log_count"),
        func.max(PushLog.push_time).label("latest_push_time"),
        func.count(func.distinct(PushLog.audit_type_code)).label("audit_type_count"),
    ).filter(*base_filters)

    if severity in _SEVERITY_RANK_MAP:
        severity_subq = db.query(
            PushLog.patient_id.label("pid"),
            PushLog.visit_number.label("vn"),
            PushLog.dept.label("dp"),
            func.max(severity_rank_expr).label("severity_rank"),
        ).join(
            AuditDimensionResult, AuditDimensionResult.push_log_id == PushLog.id
        ).filter(*base_filters).group_by(
            PushLog.patient_id, PushLog.visit_number, PushLog.dept
        ).subquery()
        base = base.join(
            severity_subq,
            (PushLog.patient_id == severity_subq.c.pid)
            & (PushLog.visit_number == severity_subq.c.vn)
            & (PushLog.dept == severity_subq.c.dp),
        ).filter(severity_subq.c.severity_rank == _SEVERITY_RANK_MAP[severity])

    if status:
        feedback_subq = db.query(
            PushLog.patient_id.label("pid"),
            PushLog.visit_number.label("vn"),
            PushLog.dept.label("dp"),
            func.sum(case((QCFeedback.status == status, 1), else_=0)).label("status_count"),
        ).join(
            QCFeedback, QCFeedback.push_log_id == PushLog.id
        ).filter(*base_filters).group_by(
            PushLog.patient_id, PushLog.visit_number, PushLog.dept
        ).subquery()
        base = base.join(
            feedback_subq,
            (PushLog.patient_id == feedback_subq.c.pid)
            & (PushLog.visit_number == feedback_subq.c.vn)
            & (PushLog.dept == feedback_subq.c.dp),
        ).filter(feedback_subq.c.status_count > 0)

    return base.group_by(
        PushLog.patient_id, PushLog.visit_number, PushLog.dept
    )


def query_patient_qc_visit_keys(
    db: Session,
    filters: dict,
    *,
    current_user: Optional[User] = None,
) -> set[tuple[str, str]]:
    """返回筛选命中的全部患者住院次 (patient_id, visit_number)，跨科室去重。"""
    groups = build_patient_qc_grouped_query(db, filters, current_user=current_user).all()
    keys: set[tuple[str, str]] = set()
    for g in groups:
        pid = str(g.pid or "").strip()
        vn = str(g.vn or "").strip()
        if pid:
            keys.add((pid, vn))
    return keys


def build_export_audit_criteria(filters: dict) -> dict:
    """导出审计筛选摘要：非敏感条件原文，患者标识仅记“已提供”。"""
    criteria = {
        "source": "TEMP_PAT_VISIT_LIST",
        "scope": "filtered_all_pages",
    }
    for key in (
        "severity", "status", "dept", "discharge_dept_name", "audit_type_code",
    ):
        if filters.get(key):
            criteria[key] = filters[key]
    if filters.get("date_from_raw"):
        criteria["date_from"] = filters["date_from_raw"]
    if filters.get("date_to_raw"):
        criteria["date_to"] = filters["date_to_raw"]
    for key in _SENSITIVE_FILTER_KEYS:
        if filters.get(key):
            criteria[key] = "已提供"
    return criteria


@router.get("/patients", summary="患者质控总览 - 患者聚合列表")
def list_patient_qc_patients(
    patient_id: Optional[str] = Query(None),
    patient_name: Optional[str] = Query(None),
    admission_no: Optional[str] = Query(None),
    visit_number: Optional[str] = Query(None),
    dept: Optional[str] = Query(None),
    discharge_dept_name: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    audit_type_code: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("view_reports")),
):
    """查询患者质控聚合列表（SQL 聚合 + 分页，避免全量加载）。"""
    from sqlalchemy import func, literal_column

    filters = normalize_patient_qc_filters(
        patient_id=patient_id,
        patient_name=patient_name,
        admission_no=admission_no,
        visit_number=visit_number,
        dept=dept,
        discharge_dept_name=discharge_dept_name,
        severity=severity,
        audit_type_code=audit_type_code,
        status=status,
        date_from=date_from,
        date_to=date_to,
        strict=False,
    )

    # ---- Step 1: SQL 聚合分组（与导出共用构造器；含科室可见性）----
    grouped_query = build_patient_qc_grouped_query(db, filters, current_user=current_user)
    grouped_subq = grouped_query.subquery()

    # 总数
    total = db.query(func.count(literal_column("*"))).select_from(grouped_subq).scalar() or 0

    # 分页查询分组
    offset = (page - 1) * limit
    groups = db.query(grouped_subq).order_by(
        grouped_subq.c.latest_push_time.desc()
    ).offset(offset).limit(limit).all()

    if not groups:
        return {"total": total, "items": []}

    # ---- Step 2: 只对当前页的分组查询维度和反馈统计 ----
    # 构建 OR 条件匹配 (patient_id, visit_number, dept)
    page_conditions = []
    for g in groups:
        page_conditions.append(
            (PushLog.patient_id == g.pid)
            & (PushLog.visit_number == g.vn)
            & (PushLog.dept == g.dp)
        )
    # WP01 T4：样本行强制 defer 四大 CLOB（7.45GB），列表组装不需要其内容
    from sqlalchemy.orm import defer as _defer
    page_logs = db.query(PushLog).options(
        _defer(PushLog.mr_text),
        _defer(PushLog.ai_result),
        _defer(PushLog.request_json),
        _defer(PushLog.response_json),
    ).filter(
        PushLog.status == "success", or_(*page_conditions)
    ).all()
    page_log_ids = [l.id for l in page_logs]

    # 按分组 key 索引 log
    logs_by_group: dict[str, list] = {}
    for l in page_logs:
        k = f"{l.patient_id}::{l.visit_number}::{l.dept}"
        logs_by_group.setdefault(k, []).append(l)

    # 批量加载维度和反馈（仅当前页的 log IDs）
    dims_by_log: dict[int, list] = {}
    fb_by_log: dict[int, list] = {}
    if page_log_ids:
        for d in db.query(AuditDimensionResult).filter(
            AuditDimensionResult.push_log_id.in_(page_log_ids)
        ).all():
            dims_by_log.setdefault(d.push_log_id, []).append(d)
        for f in db.query(QCFeedback).filter(
            QCFeedback.push_log_id.in_(page_log_ids)
        ).all():
            fb_by_log.setdefault(f.push_log_id, []).append(f)

    # ---- Step 3: 组装结果 ----
    result_items = []
    for g in groups:
        gkey = f"{g.pid}::{g.vn}::{g.dp}"
        g_logs = logs_by_group.get(gkey, [])
        if not g_logs:
            continue

        g_dims = [d for lid in [l.id for l in g_logs] for d in dims_by_log.get(lid, [])]
        g_fbs = [f for lid in [l.id for l in g_logs] for f in fb_by_log.get(lid, [])]

        high_count = sum(1 for d in g_dims if d.severity == "high")
        medium_count = sum(1 for d in g_dims if d.severity == "medium")
        low_count = sum(1 for d in g_dims if d.severity == "low")
        issue_count = sum(1 for d in g_dims if _is_issue(d))
        pending_count = sum(1 for f in g_fbs if f.status == "pending")
        resolved_count = sum(1 for f in g_fbs if f.status in {"rectified", "closed"})

        all_severities = [d.severity for d in g_dims if d.severity]
        highest = max(all_severities, key=lambda s: _SEVERITY_RANK.get(s, 0)) if all_severities else ""

        # 患者姓名：只对当前页的记录解析 request_json
        first_log = g_logs[0]
        snapshot = _get_snapshot_info(first_log)

        result_items.append({
            "patient_id": g.pid,
            "visit_number": g.vn,
            "patient_name": snapshot.get("patient_name") or first_log.patient_name or "",
            "admission_no": snapshot.get("admission_no") or first_log.admission_no or "",
            "dept": g.dp or first_log.dept or "",
            "admission_dept_name": snapshot.get("admission_dept_name") or "",
            "discharge_dept_name": snapshot.get("discharge_dept_name") or "",
            "latest_push_time": _format_dt(g.latest_push_time),
            "audit_type_count": int(g.audit_type_count or 0),
            "push_log_count": int(g.push_log_count or 0),
            "issue_count": issue_count,
            "high_count": high_count,
            "medium_count": medium_count,
            "low_count": low_count,
            "pending_count": pending_count,
            "resolved_count": resolved_count,
            "highest_severity": highest,
            "alert_level": _alert_level_for_severity(highest),
        })

    return {"total": total, "items": result_items}


@router.get("/patient-detail", summary="患者质控总览 - 患者详情")
def get_patient_qc_detail(
    patient_id: str = Query(...),
    visit_number: str = Query(...),
    dept: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("view_reports")),
):
    """查询某患者本次住院的完整质控详情。"""
    q = db.query(PushLog).filter(
        PushLog.patient_id == patient_id,
        PushLog.visit_number == visit_number,
        PushLog.status == "success",
    )
    if dept:
        q = q.filter(PushLog.dept == dept)
    q = apply_push_log_visibility(q, current_user, db)
    # WP05（064 总计划）：患者信息合并只消费 request_json（patient_info / 病历回退），
    # 其余 3 个大 CLOB 延迟加载（本函数不访问其内容，避免全量 .all() 拖回大字段）。
    q = q.options(
        orm_defer(PushLog.ai_result),
        orm_defer(PushLog.response_json),
        orm_defer(PushLog.mr_text),
    )
    logs = q.order_by(PushLog.push_time.desc()).all()

    if not logs:
        raise HTTPException(status_code=404, detail="no records found for this patient")

    # 患者信息：跨推送日志逐字段合并（不同审计类型/批次的 payload 字段完整性不同，
    # 仅取最新一条会导致入院日期/诊断等字段为空）；结构化字段仍缺失时从 mr_text 病历正文回退解析
    first_log = logs[0]
    snapshot: dict = {}
    attending_doctor = ""
    nurse_head = ""
    _MR_FALLBACK_FIELDS = ("admission_date", "discharge_date", "admission_diagnosis", "discharge_main_diagnosis")
    for log in logs:
        other = _get_snapshot_info(log)
        for k, v in other.items():
            if not snapshot.get(k) and v:
                snapshot[k] = v
        request_json = _safe_json_loads(getattr(log, "request_json", "") or "")
        pi = request_json.get("patient_info", {}) if isinstance(request_json.get("patient_info"), dict) else {}
        if not attending_doctor:
            attending_doctor = str(pi.get("attending_doctor_name") or pi.get("管床医师") or "")
        if not nurse_head:
            nurse_head = str(pi.get("nurse_head_name") or "")
        mr_fields = _extract_from_mr_text(str(request_json.get("mr_text") or ""))
        for k, v in mr_fields.items():
            if not snapshot.get(k) and v:
                snapshot[k] = v
        if all(snapshot.get(k) for k in _MR_FALLBACK_FIELDS) and attending_doctor and nurse_head:
            break

    patient = {
        "patient_id": patient_id,
        "visit_number": visit_number,
        "patient_name": snapshot.get("patient_name") or first_log.patient_name or "",
        "admission_no": snapshot.get("admission_no") or first_log.admission_no or "",
        "dept": snapshot.get("dept_name") or first_log.dept or "",
        "admission_date": snapshot.get("admission_date") or "",
        "discharge_date": snapshot.get("discharge_date") or "",
        "admission_diagnosis": snapshot.get("admission_diagnosis") or "",
        "discharge_main_diagnosis": snapshot.get("discharge_main_diagnosis") or "",
        "admission_dept_name": snapshot.get("admission_dept_name") or "",
        "discharge_dept_name": snapshot.get("discharge_dept_name") or "",
        "surgery": snapshot.get("surgery") or "",
        "attending_doctor_name": attending_doctor,
        "nurse_head_name": nurse_head,
    }

    # WP05（064 总计划）：clinical_summary 患者临床摘要（前端吸顶摘要卡直读）。
    # 优先最新一条 request_json.patient_info（零额外开销），缺失字段经
    # fetch_patient_visit_meta（V_QYBR compat 降级 + 3600s 缓存）兜底；
    # 任何异常静默降级（字段留空），绝不阻断详情主流程。
    latest_request_json = _safe_json_loads(getattr(first_log, "request_json", "") or "")
    pi_latest = (
        latest_request_json.get("patient_info", {})
        if isinstance(latest_request_json.get("patient_info"), dict)
        else {}
    )
    frontpage_latest = (
        latest_request_json.get("frontpage", {})
        if isinstance(latest_request_json.get("frontpage"), dict)
        else {}
    )

    def _pick(*values: Any) -> str:
        for value in values:
            text = str(value or "").strip()
            if text:
                return text
        return ""

    visit_meta: dict = {}
    try:
        from app.timeliness.his_oracle_reader import fetch_patient_visit_meta

        visit_meta = fetch_patient_visit_meta([(patient_id, visit_number)]) or {}
    except Exception:
        visit_meta = {}
    meta = visit_meta.get(
        (str(patient_id or "").strip(), str(visit_number or "").strip())
    ) or {}

    age_value: Any = ""
    age_raw = _pick(pi_latest.get("age"), pi_latest.get("年龄"), meta.get("age"))
    if age_raw:
        try:
            age_value = int(float(age_raw))
        except (TypeError, ValueError):
            age_value = age_raw

    clinical_summary = {
        "patient_id": patient_id,
        "patient_name": patient.get("patient_name") or "",
        "admission_no": patient.get("admission_no") or "",
        "sex": _pick(pi_latest.get("sex"), pi_latest.get("性别"), meta.get("sex")),
        "age": age_value,
        "dept_name": patient.get("dept") or "",
        "discharge_dept_name": patient.get("discharge_dept_name") or "",
        "doctor_in_charge": _pick(
            attending_doctor,
            pi_latest.get("attending_doctor"),
            pi_latest.get("attending_doctor_name"),
            pi_latest.get("管床医师"),
            meta.get("doctor_in_charge_id"),
        ),
        "admission_date": patient.get("admission_date") or meta.get("admission_date") or "",
        "discharge_date": patient.get("discharge_date") or meta.get("discharge_date") or "",
        "admission_diagnosis": patient.get("admission_diagnosis") or meta.get("admission_diagnosis") or "",
        "discharge_diagnosis": (
            patient.get("discharge_main_diagnosis")
            or _pick(pi_latest.get("discharge_main_diagnosis"), frontpage_latest.get("出院主诊断"))
            or meta.get("discharge_diagnosis")
            or ""
        ),
        "surgery_name": patient.get("surgery") or "",
        "surgery_date": _pick(pi_latest.get("surgery_date"), pi_latest.get("手术日期")),
    }

    # 按审计类型分组
    log_ids = [l.id for l in logs]
    all_dimensions = db.query(AuditDimensionResult).filter(
        AuditDimensionResult.push_log_id.in_(log_ids)
    ).all() if log_ids else []

    all_conclusions = db.query(AuditConclusion).filter(
        AuditConclusion.push_log_id.in_(log_ids)
    ).all() if log_ids else []

    all_feedbacks = db.query(QCFeedback).filter(
        QCFeedback.push_log_id.in_(log_ids)
    ).all() if log_ids else []

    # 用户映射
    user_ids = set()
    for fb in all_feedbacks:
        if fb.assigned_to:
            user_ids.add(fb.assigned_to)
    users = {}
    if user_ids:
        for u in db.query(User).filter(User.id.in_(user_ids)).all():
            users[u.id] = u.full_name or u.username

    # 构建审计分组
    conclusion_map = {c.push_log_id: c for c in all_conclusions}
    dim_map: dict[int, list[AuditDimensionResult]] = {}
    for d in all_dimensions:
        dim_map.setdefault(d.push_log_id, []).append(d)
    feedback_map: dict[int, list[QCFeedback]] = {}
    for f in all_feedbacks:
        feedback_map.setdefault(f.push_log_id, []).append(f)

    # 审计类型编码 → 中文名称（注册表读取 config；未知编码回退为编码本身）
    from app.services.audit_type_registry import AuditTypeRegistry
    try:
        audit_type_names = {t.code: t.name for t in AuditTypeRegistry().list_all()}
    except Exception:
        audit_type_names = {}

    audit_groups_dict: dict[str, dict] = {}
    for log in logs:
        code = log.audit_type_code or "unknown"
        if code not in audit_groups_dict:
            audit_groups_dict[code] = {
                "audit_type_code": code,
                "audit_type_name": audit_type_names.get(code) or code,
                "latest_push_time": _format_dt(log.push_time),
                "overall_conclusion": "",
                "overall_qc_summary": "",
                "severity": "",
                "alert_level": "",
                "logs": [],
            }

        conclusion = conclusion_map.get(log.id)
        dims = dim_map.get(log.id, [])
        fbs = feedback_map.get(log.id, [])

        # 填充总体结论（取最新）
        if conclusion and not audit_groups_dict[code]["overall_conclusion"]:
            audit_groups_dict[code]["overall_conclusion"] = conclusion.overall_conclusion or ""
            audit_groups_dict[code]["overall_qc_summary"] = conclusion.overall_qc_summary or ""
            audit_groups_dict[code]["severity"] = conclusion.severity or ""
            audit_groups_dict[code]["alert_level"] = conclusion.alert_level or ""

        # 维度
        from app.services.audit_result_mapper import extract_dimension_evidence

        dimensions_list = []
        for dim in dims:
            med_ev, nur_ev = extract_dimension_evidence(
                dim.medical_evidence_json,
                dim.nursing_evidence_json,
                getattr(dim, "extra_json", None),
            )
            dimensions_list.append({
                "dimension_code": dim.dimension_code or "",
                "dimension_name": dim.dimension or "",
                "status": dim.status or "",
                "severity": dim.severity or "",
                "alert_level": dim.alert_level or "",
                "issue_summary": dim.issue_summary or "",
                "medical_evidence": med_ev,
                "nursing_evidence": nur_ev,
                "recommendation": dim.recommendation or "",
                "explanation": dim.explanation or "",
            })

        # 反馈
        fb_info = {"status": "pending", "feedback_text": "", "assigned_to_name": ""}
        if fbs:
            fb = fbs[0]
            fb_info["status"] = fb.status or "pending"
            fb_info["feedback_text"] = fb.feedback_text or ""
            fb_info["assigned_to_name"] = users.get(fb.assigned_to, "") if fb.assigned_to else ""

        audit_groups_dict[code]["logs"].append({
            "push_log_id": log.id,
            "push_time": _format_dt(log.push_time),
            "status": log.status or "",
            "parse_status": log.parse_status or "",
            "parse_error": log.parse_error or "",
            "overall_conclusion": (conclusion.overall_conclusion or "") if conclusion else "",
            "overall_qc_summary": (conclusion.overall_qc_summary or "") if conclusion else "",
            "severity": log.severity or "",
            "alert_level": log.alert_level or "",
            "inconsistency": bool(log.inconsistency),
            "risk_score": log.risk_score or 0,
            "dimensions": dimensions_list,
            "feedback": fb_info,
        })

    audit_groups = list(audit_groups_dict.values())

    # 汇总统计
    all_dims = all_dimensions
    high_count = sum(1 for d in all_dims if d.severity == "high")
    medium_count = sum(1 for d in all_dims if d.severity == "medium")
    low_count = sum(1 for d in all_dims if d.severity == "low")
    issue_count = sum(1 for d in all_dims if _is_issue(d))
    pending_count = sum(1 for f in all_feedbacks if f.status == "pending")
    resolved_count = sum(1 for f in all_feedbacks if f.status in {"rectified", "closed"})

    all_severities = [d.severity for d in all_dims if d.severity]
    highest = max(all_severities, key=lambda s: _SEVERITY_RANK.get(s, 0)) if all_severities else ""

    summary = {
        "audit_type_count": len(audit_groups),
        "push_log_count": len(logs),
        "issue_count": issue_count,
        "high_count": high_count,
        "medium_count": medium_count,
        "low_count": low_count,
        "pending_count": pending_count,
        "resolved_count": resolved_count,
        "highest_severity": highest,
    }

    return {
        "patient": patient,
        "clinical_summary": clinical_summary,
        "summary": summary,
        "audit_groups": audit_groups,
    }


def _apply_relay_alert_filters(q, *, patient_id, status, viewed_flag, dept, severity, date_from, date_to):
    """前置机告警列表与 CSV 导出共用的筛选构造（单一来源，字段完全一致）。"""
    from app.models import QCRecordAlertLog

    if patient_id:
        q = q.filter(QCRecordAlertLog.patient_id.like(f"%{patient_id}%"))
    if status:
        q = q.filter(QCRecordAlertLog.status == status)
    if viewed_flag is not None:
        q = q.filter(QCRecordAlertLog.viewed_flag == viewed_flag)
    if dept:
        q = q.filter(QCRecordAlertLog.dept.like(f"%{dept}%"))
    if severity:
        q = q.filter(QCRecordAlertLog.severity == severity)
    if date_from:
        try:
            dt_from = datetime.strptime(date_from, "%Y-%m-%d")
            q = q.filter(QCRecordAlertLog.created_at >= dt_from)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to = datetime.strptime(date_to, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            q = q.filter(QCRecordAlertLog.created_at <= dt_to)
        except ValueError:
            pass
    return q


@router.get("/relay-alert/logs", summary="前置机推送日志查询")
def list_relay_alert_logs(
    patient_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    viewed_flag: Optional[int] = Query(None, description="查看状态 1=已查看 0=未查看"),
    dept: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """查询前置机推送日志（WP02 D5：登录 + 统一数据范围隔离）。"""
    from app.models import QCRecordAlertLog, QCAlertFeedback
    from app.services.data_scope import apply_alert_scope, resolve_user_data_scope

    q = _apply_relay_alert_filters(
        apply_alert_scope(db.query(QCRecordAlertLog),
                          resolve_user_data_scope(db, current_user)),
        patient_id=patient_id,
        status=status,
        viewed_flag=viewed_flag,
        dept=dept,
        severity=severity,
        date_from=date_from,
        date_to=date_to,
    )

    total = q.count()
    items = q.order_by(QCRecordAlertLog.created_at.desc()).offset((page - 1) * limit).limit(limit).all()

    _alert_ids = [item.id for item in items]
    _feedback_map = {}
    if _alert_ids:
        _feedbacks = db.query(QCAlertFeedback).filter(QCAlertFeedback.alert_log_id.in_(_alert_ids)).all()
        _feedback_map = {f.alert_log_id: f for f in _feedbacks}

    result_items = []
    for item in items:
        fb = _feedback_map.get(item.id)
        result_items.append({
            "id": item.id,
            "push_log_id": item.push_log_id,
            "dimension_code": item.dimension_code,
            "patient_id": item.patient_id,
            "dept": item.dept,
            "severity": item.severity,
            "alert_level": item.alert_level,
            "status": item.status,
            "retry_count": item.retry_count,
            "last_error": item.last_error,
            "sent_at": _format_dt(item.sent_at),
            "created_at": _format_dt(item.created_at),
            "viewed_flag": int(getattr(item, "viewed_flag", 0) or 0),
            "viewed_at": _format_dt(getattr(item, "viewed_at", None)),
            "last_viewed_at": _format_dt(getattr(item, "last_viewed_at", None)),
            "view_count": int(getattr(item, "view_count", 0) or 0),
            "viewer_name": getattr(item, "viewer_name", "") or "",
            "viewer_userid": getattr(item, "viewer_userid", "") or "",
            "evidence_summary": _extract_evidence_summary(getattr(item, "payload_json", "")),
            "feedback_action": fb.action if fb else "",
            "feedback_doctor_name": fb.doctor_name if fb else "",
            "feedback_dept": fb.dept if fb else "",
            "feedback_reason": fb.reason if fb else "",
            "feedback_rectification_text": fb.rectification_text if fb else "",
            "feedback_created_at": _format_dt(fb.created_at) if fb else "",
        })

    return {"total": total, "items": result_items}


@router.get("/relay-alert/logs/export", summary="前置机告警CSV导出(筛选与列表一致)")
def export_relay_alert_logs_csv(
    request: Request,
    patient_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    viewed_flag: Optional[int] = Query(None, description="查看状态 1=已查看 0=未查看"),
    dept: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """导出前置机告警 CSV（023 P1-04；WP02 D5：登录 + 数据范围隔离）。

    筛选经 _apply_relay_alert_filters 与列表单源复用；导出不含患者正文
    （payload_json/证据摘要/反馈自由文本均不落 CSV）；写入 ExportAuditLog。
    """
    from fastapi.responses import Response
    from app.models import QCRecordAlertLog, QCAlertFeedback
    from app.services.data_scope import apply_alert_scope, resolve_user_data_scope

    EXPORT_MAX_ROWS = 10000
    q = apply_alert_scope(
        _apply_relay_alert_filters(
            db.query(QCRecordAlertLog),
            patient_id=patient_id,
            status=status,
            viewed_flag=viewed_flag,
            dept=dept,
            severity=severity,
            date_from=date_from,
            date_to=date_to,
        ),
        resolve_user_data_scope(db, current_user),
    )
    items = q.order_by(QCRecordAlertLog.created_at.desc()).limit(EXPORT_MAX_ROWS).all()

    alert_ids = [item.id for item in items]
    feedback_map = {}
    if alert_ids:
        feedbacks = db.query(QCAlertFeedback).filter(QCAlertFeedback.alert_log_id.in_(alert_ids)).all()
        feedback_map = {f.alert_log_id: f for f in feedbacks}

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID", "推送日志ID", "维度编码", "患者ID", "科室",
        "严重度", "告警级别", "发送状态", "重试次数",
        "发送时间", "创建时间",
        "已查看", "查看时间", "查看次数", "查看人",
        "反馈动作", "反馈时间",
    ])
    for item in items:
        fb = feedback_map.get(item.id)
        writer.writerow([
            item.id,
            item.push_log_id,
            item.dimension_code or "",
            item.patient_id or "",
            item.dept or "",
            item.severity or "",
            item.alert_level or "",
            item.status or "",
            item.retry_count or 0,
            _format_dt(item.sent_at),
            _format_dt(item.created_at),
            "是" if int(getattr(item, "viewed_flag", 0) or 0) == 1 else "否",
            _format_dt(getattr(item, "viewed_at", None)),
            int(getattr(item, "view_count", 0) or 0),
            getattr(item, "viewer_name", "") or "",
            fb.action if fb else "",
            _format_dt(fb.created_at) if fb else "",
        ])

    output.seek(0)
    filename = f"relay_alert_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    try:
        record_export_audit(
            db=db,
            user_id=current_user.id,
            username=current_user.username or "",
            export_type="relay_alert",
            export_format="csv",
            filter_criteria={
                "scope": "filtered_all_rows",
                "patient_id": "已提供" if patient_id else "",
                "status": status,
                "viewed_flag": viewed_flag,
                "dept": dept,
                "severity": severity,
                "date_from": date_from,
                "date_to": date_to,
            },
            record_count=len(items),
            status="success",
            request=request,
        )
    except Exception as audit_exc:
        logger.error("前置机告警导出审计记录失败: %s", audit_exc, exc_info=True)

    return Response(
        content=output.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/alert-status-report", summary="高危与告警状态账实报告（003-E）")
def alert_status_report(
    query_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    audit_run_mode: Optional[str] = Query(None, pattern=r"^(daily_increment|discharge_final)$"),
    db: Session = Depends(get_db),
    _admin=Depends(require_role("admin")),
):
    from app.services.alert_status_stats import build_alert_status_report
    from app.config import load_config

    report = build_alert_status_report(
        db, query_date=query_date, audit_run_mode=audit_run_mode
    )
    relay_cfg = (load_config().get("relay_alert") or {})
    report["alert_dept_filter"] = list(relay_cfg.get("alert_dept_filter") or [])
    report["relay_enabled"] = bool(relay_cfg.get("enabled"))
    # 不暴露 secret
    report["has_secret"] = bool(relay_cfg.get("secret_key_enc") or relay_cfg.get("secret_key"))
    return report


@router.get("/relay-alert/summary", summary="前置机推送日志统计")
def relay_alert_summary(
    patient_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    viewed_flag: Optional[int] = Query(None),
    dept: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """查询前置机推送日志统计（WP02 D5：登录 + 数据范围隔离，用于首页 KPI）。"""
    from app.models import QCRecordAlertLog
    from app.services.data_scope import apply_alert_scope, resolve_user_data_scope

    q = apply_alert_scope(db.query(QCRecordAlertLog),
                          resolve_user_data_scope(db, current_user))
    if patient_id:
        q = q.filter(QCRecordAlertLog.patient_id.like(f"%{patient_id}%"))
    if status:
        q = q.filter(QCRecordAlertLog.status == status)
    if viewed_flag is not None:
        q = q.filter(QCRecordAlertLog.viewed_flag == viewed_flag)
    if dept:
        q = q.filter(QCRecordAlertLog.dept.like(f"%{dept}%"))
    if severity:
        q = q.filter(QCRecordAlertLog.severity == severity)
    if date_from:
        try:
            dt_from = datetime.strptime(date_from, "%Y-%m-%d")
            q = q.filter(QCRecordAlertLog.created_at >= dt_from)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to = datetime.strptime(date_to, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            q = q.filter(QCRecordAlertLog.created_at <= dt_to)
        except ValueError:
            pass

    # WP01 T3（064 总计划）：10 条独立 COUNT 合并为 1 条 SUM(CASE) 聚合
    from sqlalchemy import or_ as _or
    from sqlalchemy import case as _case, func as _func
    row = q.with_entities(
        _func.count(QCRecordAlertLog.id).label("total"),
        _func.sum(_case((QCRecordAlertLog.status == "success", 1), else_=0)).label("success"),
        _func.sum(_case((QCRecordAlertLog.status == "failed", 1), else_=0)).label("failed"),
        _func.sum(_case((QCRecordAlertLog.status == "pending", 1), else_=0)).label("pending"),
        _func.sum(_case((QCRecordAlertLog.status == "suppressed", 1), else_=0)).label("suppressed"),
        _func.sum(_case((QCRecordAlertLog.status == "dept_filtered", 1), else_=0)).label("dept_filtered"),
        _func.sum(_case((QCRecordAlertLog.status == "sending", 1), else_=0)).label("sending"),
        _func.sum(_case((QCRecordAlertLog.viewed_flag == 1, 1), else_=0)).label("viewed"),
        _func.sum(_case(
                ((QCRecordAlertLog.viewed_flag == 0) & (QCRecordAlertLog.status != "suppressed"), 1), else_=0
            )).label("unviewed"),
        _func.sum(_case(
            (_or(QCRecordAlertLog.dept.is_(None), QCRecordAlertLog.dept == ""), 1), else_=0
        )).label("empty_dept"),
    ).first()
    total = int(row.total or 0) if row else 0
    success = int(row.success or 0) if row else 0
    failed = int(row.failed or 0) if row else 0
    pending = int(row.pending or 0) if row else 0
    suppressed = int(row.suppressed or 0) if row else 0
    dept_filtered = int(row.dept_filtered or 0) if row else 0
    sending = int(row.sending or 0) if row else 0
    viewed = int(row.viewed or 0) if row else 0
    unviewed = int(row.unviewed or 0) if row else 0
    empty_dept = int(row.empty_dept or 0) if row else 0

    # 003-E：显式区分过滤与发送成功，避免页面把 dept_filtered 当成无高危
    return {
        "total": total,
        "success": success,
        "failed": failed,
        "pending": pending,
        "sending": sending,
        "suppressed": suppressed,
        "dept_filtered": dept_filtered,
        "empty_dept": empty_dept,
        "viewed": viewed,
        "unviewed": unviewed,
        "success_rate": round(success * 100 / total, 2) if total else None,
        "view_rate": round(viewed * 100 / total, 2) if total else None,
        "status_legend": {
            "success": "已成功送达前置机",
            "dept_filtered": "科室白名单过滤（非发送成功，也非系统无高危）",
            "pending": "待发送",
            "sending": "发送中",
            "failed": "发送失败",
            "suppressed": "业务抑制",
        },
    }


@router.post("/relay-alert/retry/{alert_id}", summary="重试前置机推送")
def retry_relay_alert(
    alert_id: int,
    db: Session = Depends(get_db),
    _admin=Depends(require_role("admin")),
):
    """重试一条失败的前置机推送记录。"""
    from app.models import QCRecordAlertLog
    from app.services.relay_alert_service import RelayAlertService
    from app.config import load_config

    alert = db.query(QCRecordAlertLog).filter(QCRecordAlertLog.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="alert not found")
    if alert.status == "success":
        return {"message": "already sent", "status": "success"}
    if alert.status == "suppressed":
        raise HTTPException(status_code=400, detail="suppressed alert cannot be retried")
    if alert.status not in ("failed", "pending"):
        raise HTTPException(status_code=400, detail="only failed or pending alerts can be retried")

    config = load_config()
    service = RelayAlertService(db, config)
    ok = service.send_one(alert)
    db.commit()

    return {"message": "sent" if ok else "failed", "status": alert.status, "last_error": alert.last_error}


@router.post("/feedback/quick-action", response_model=MessageResponse, summary="医生快捷操作")
def feedback_quick_action(
    body: QuickActionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """医生快捷操作：已整改/未处理/其他原因。"""
    if body.action == "other" and not (body.reason or "").strip():
        raise HTTPException(status_code=400, detail="其他原因需要填写说明")

    # 查找 PushLog
    log = db.query(PushLog).filter(PushLog.id == body.push_log_id).first()
    if not log:
        raise HTTPException(status_code=404, detail="push log not found")

    from app.routers.qc_feedback import (
        _check_feedback_permission,
        _resolve_confirm_dept_id,
        _resolve_department_by_name,
    )

    # 查找或创建 QCFeedback
    feedback = db.query(QCFeedback).filter(
        QCFeedback.push_log_id == body.push_log_id,
        QCFeedback.status != "deleted",
    ).order_by(QCFeedback.id.desc()).first()

    if feedback:
        _check_feedback_permission(feedback, current_user, db)

    now = datetime.now()

    if not feedback:
        # 首次操作，自动创建 feedback
        role_name = get_user_role(current_user.id, db) or ""
        dept_ref = _resolve_department_by_name(log.dept, db)
        dept_id = _resolve_confirm_dept_id(role_name, current_user.dept_id, dept_ref, feedback)
        feedback = QCFeedback(
            push_log_id=log.id,
            dept_id=dept_id,
            severity=log.severity or "medium",
            status="pending",
            is_viewed=False,
            view_count=0,
            created_by=current_user.id,
        )
        db.add(feedback)
        db.flush()

    old_status = feedback.status

    if body.action == "rectified":
        # ==== 068 WP01：统一走高危整改状态机 ====
        # 开关关闭/中低危：100% 保持既有直闭环（rectified + suppress）；高危且开关开启：
        # 转定向 AI 复核队列（acknowledged + recheck_queued），不直接结案、不抑制推送。
        from app.config import load_config
        from app.services.high_risk_recheck_policy import (
            handle_feedback_rectification_claim,
            get_recheck_status_label,
        )

        result = handle_feedback_rectification_claim(
            db,
            feedback=feedback,
            push_log=log,
            rectification_text=body.reason or "已整改",
            actor_user_id=current_user.id,
            actor_name=str(getattr(current_user, "username", "") or current_user.id),
            config=load_config(),
            history_reason="医生快捷操作：已整改",
        )
        feedback.is_viewed = True
        feedback.viewed_at = now
        feedback.view_count = (feedback.view_count or 0) + 1
        feedback.updated_at = now
        if result["recheck_queued"]:
            message = "已提交整改说明，高危问题已进入 AI 定向复核队列"
        elif feedback.status == "closed":
            message = "反馈已结案，无需重复提交"
        else:
            message = "已标记整改完成"
        db.commit()
        return MessageResponse(
            message=message,
            data={
                "recheck_queued": result["recheck_queued"],
                "recheck_status": result["recheck_status"],
                "recheck_status_label": get_recheck_status_label(result["recheck_status"]),
            },
        )

    elif body.action == "pending":
        feedback.is_viewed = True
        feedback.viewed_at = now
        feedback.view_count = (feedback.view_count or 0) + 1
        feedback.updated_at = now

    elif body.action == "other":
        feedback.status = "closed"
        feedback.suppress_ai_push = False
        feedback.feedback_text = (body.reason or "").strip()
        feedback.is_viewed = True
        feedback.viewed_at = now
        feedback.view_count = (feedback.view_count or 0) + 1
        feedback.updated_at = now
        db.add(QCFeedbackHistory(
            feedback_id=feedback.id,
            old_status=old_status,
            new_status="closed",
            changed_by=current_user.id,
            change_reason=f"医生快捷操作：其他原因 - {body.reason}",
        ))

    db.commit()
    return MessageResponse(message=f"操作成功：{body.action}")


@router.get("/export/patient-visit-summary", summary="导出患者就诊数据汇总")
def export_patient_visit_summary(
    request: Request,
    patient_id: Optional[str] = Query(None),
    patient_name: Optional[str] = Query(None),
    admission_no: Optional[str] = Query(None),
    visit_number: Optional[str] = Query(None),
    dept: Optional[str] = Query(None),
    discharge_dept_name: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    audit_type_code: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("export_reports")),
):
    """导出当前筛选条件下全部匹配患者住院次（与列表筛选同源，不限页）。

    结果与 TEMP_PAT_VISIT_LIST 取交集；筛选无结果时返回仅表头 Excel。
    """
    from fastapi.responses import Response
    from app.services.patient_visit_export_service import export_patient_visit_summary as _export

    try:
        filters = normalize_patient_qc_filters(
            patient_id=patient_id,
            patient_name=patient_name,
            admission_no=admission_no,
            visit_number=visit_number,
            dept=dept,
            discharge_dept_name=discharge_dept_name,
            severity=severity,
            audit_type_code=audit_type_code,
            status=status,
            date_from=date_from,
            date_to=date_to,
            strict=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    audit_criteria = build_export_audit_criteria(filters)
    try:
        visit_keys = query_patient_qc_visit_keys(db, filters, current_user=current_user)
        if len(visit_keys) > 2000:
            raise ValueError(
                f"Filtered export matched {len(visit_keys)} patients, exceeding the "
                "clinical document export limit of 2000. Narrow the filters "
                "(e.g. by date or department) and retry."
            )
        xlsx_bytes, fmt, record_count = _export(db, patient_keys=visit_keys)
    except ValueError as exc:
        try:
            record_export_audit(
                db=db, user_id=current_user.id, username=current_user.username or "",
                export_type="patient_visit", export_format="excel",
                filter_criteria=audit_criteria, record_count=0, status="failed",
                error_msg=public_error_message(exc, "导出参数无效"), request=request,
            )
        except Exception as audit_exc:
            logger.error("患者就诊导出失败审计记录失败: %s", audit_exc, exc_info=True)
        raise HTTPException(status_code=400, detail=public_error_message(exc, "导出参数无效"))
    except RuntimeError as exc:
        # RuntimeError 多为连接/驱动故障：必须带 traceback 才能定位根因（037 RP-F / U-5 闭合）
        logger.error("患者就诊导出 RuntimeError: %s", exc, exc_info=True)
        try:
            record_export_audit(
                db=db, user_id=current_user.id, username=current_user.username or "",
                export_type="patient_visit", export_format="excel",
                filter_criteria=audit_criteria, record_count=0, status="failed",
                error_msg=public_error_message(exc, "患者就诊数据导出失败"), request=request,
            )
        except Exception as audit_exc:
            logger.error("患者就诊导出失败审计记录失败: %s", audit_exc, exc_info=True)
        raise HTTPException(status_code=500, detail=public_error_message(exc, "患者就诊数据导出失败"))
    except Exception as exc:
        generic_export_error = "患者就诊数据导出失败"
        try:
            record_export_audit(
                db=db, user_id=current_user.id, username=current_user.username or "",
                export_type="patient_visit", export_format="excel",
                filter_criteria=audit_criteria, record_count=0, status="failed",
                error_msg=generic_export_error, request=request,
            )
        except Exception as audit_exc:
            logger.error("患者就诊导出未知失败审计记录失败: %s", audit_exc, exc_info=True)
        logger.error("患者就诊导出未知异常: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=generic_export_error)

    try:
        record_export_audit(
            db=db, user_id=current_user.id, username=current_user.username or "",
            export_type="patient_visit", export_format="excel",
            filter_criteria=audit_criteria, record_count=record_count,
            status="success", request=request,
        )
    except Exception as audit_exc:
        logger.error("患者就诊导出成功审计记录失败: %s", audit_exc, exc_info=True)

    filename = f"patient_visit_summary_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/export/qc-summary", summary="导出患者质控结果汇总(应用库,支持历史患者)")
def export_qc_summary(
    request: Request,
    patient_id: Optional[str] = Query(None),
    patient_name: Optional[str] = Query(None),
    admission_no: Optional[str] = Query(None),
    visit_number: Optional[str] = Query(None),
    dept: Optional[str] = Query(None),
    discharge_dept_name: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    audit_type_code: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("export_reports")),
):
    """导出当前筛选条件下全部患者的质控结果汇总（应用库数据源，含历史出院患者）。"""
    from fastapi.responses import Response
    from app.services.qc_summary_export import build_qc_summary_excel, build_qc_summary_rows

    try:
        filters = normalize_patient_qc_filters(
            patient_id=patient_id, patient_name=patient_name,
            admission_no=admission_no, visit_number=visit_number,
            dept=dept, discharge_dept_name=discharge_dept_name,
            severity=severity, audit_type_code=audit_type_code,
            status=status, date_from=date_from, date_to=date_to,
            strict=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    audit_criteria = build_export_audit_criteria(filters)
    try:
        groups = build_patient_qc_grouped_query(db, filters, current_user=current_user).all()
        if not groups:
            raise ValueError("当前筛选条件下没有命中任何患者，无法导出。请调整筛选后重试。")
        rows = build_qc_summary_rows(groups, db)
        if not rows:
            raise ValueError("筛选命中的患者均无有效质控记录，无法导出。")
        xlsx_bytes = build_qc_summary_excel(rows)
        record_count = len(rows)
    except ValueError as exc:
        try:
            record_export_audit(
                db=db, user_id=current_user.id, username=current_user.username or "",
                export_type="patient_qc_summary", export_format="excel",
                filter_criteria=audit_criteria, record_count=0, status="failed",
                error_msg=public_error_message(exc, "导出参数无效"), request=request,
            )
        except Exception as audit_exc:
            logger.error("质控汇总导出失败审计记录失败: %s", audit_exc, exc_info=True)
        raise HTTPException(status_code=400, detail=public_error_message(exc, "导出参数无效"))
    except Exception as exc:
        try:
            record_export_audit(
                db=db, user_id=current_user.id, username=current_user.username or "",
                export_type="patient_qc_summary", export_format="excel",
                filter_criteria=audit_criteria, record_count=0, status="failed",
                error_msg="患者质控结果汇总导出失败", request=request,
            )
        except Exception as audit_exc:
            logger.error("质控汇总导出失败审计记录失败: %s", audit_exc, exc_info=True)
        logger.error("质控汇总导出异常: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="患者质控结果汇总导出失败")

    try:
        record_export_audit(
            db=db, user_id=current_user.id, username=current_user.username or "",
            export_type="patient_qc_summary", export_format="excel",
            filter_criteria=audit_criteria, record_count=record_count, status="success",
            request=request,
        )
    except Exception as audit_exc:
        logger.error("质控汇总导出成功审计记录失败: %s", audit_exc, exc_info=True)

    filename = f"patient_qc_summary_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
