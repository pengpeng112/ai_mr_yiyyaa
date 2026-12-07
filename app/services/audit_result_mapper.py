"""结构化审计结果映射工具（Task 10）。"""
from __future__ import annotations

import json
from typing import Any


LEGACY_AUDIT_TYPES = {"progress_vs_nursing"}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _json_text(value: Any, fallback: str) -> str:
    if value in (None, "", [], {}):
        return fallback
    try:
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return fallback


def _parse_str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        try:
            value = json.loads(raw)
        except Exception:
            return [raw]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def extract_dimension_evidence(
    medical_evidence_json: Any,
    nursing_evidence_json: Any,
    extra_json: Any = None,
) -> tuple[list[str], list[str]]:
    """统一解析维度双侧证据：优先列值，空时兜底 extra_json（恢复 6 类非 legacy 详情/H5 证据展示）。"""
    med = _parse_str_list(medical_evidence_json)
    nur = _parse_str_list(nursing_evidence_json)
    if med and nur:
        return med, nur

    extra: dict[str, Any] = {}
    if isinstance(extra_json, dict):
        extra = extra_json
    elif isinstance(extra_json, str) and extra_json.strip():
        try:
            parsed = json.loads(extra_json)
            if isinstance(parsed, dict):
                extra = parsed
        except Exception:
            extra = {}

    if not med:
        med = _parse_str_list(extra.get("medical_evidence_legacy"))
    if not nur:
        nur = _parse_str_list(extra.get("nursing_evidence_legacy"))

    if not med or not nur:
        issues = extra.get("issues")
        if isinstance(issues, list):
            for issue in issues:
                if not isinstance(issue, dict):
                    continue
                if not med:
                    ev_a = str(issue.get("evidence_a") or "").strip()
                    if ev_a and ev_a not in med:
                        med.append(ev_a)
                if not nur:
                    ev_b = str(issue.get("evidence_b") or "").strip()
                    if ev_b and ev_b not in nur:
                        nur.append(ev_b)
            med = med[:5]
            nur = nur[:5]

    return med, nur


def map_dimension_row(dim: dict[str, Any], audit_type_code: str) -> tuple[dict[str, Any], str]:
    """将 dimension 项映射为 ORM 字段字典与 extra_json 字符串。"""
    source = _as_dict(dim)
    is_legacy = str(audit_type_code or "").strip() in LEGACY_AUDIT_TYPES
    dimension_name = (
        source.get("dimension")
        or source.get("dimension_name")
        or source.get("dimension_code")
        or "未命名维度"
    )

    extra_data = _as_dict(source.get("extra"))
    known_keys = {
        "dimension_code", "dimension", "dimension_name", "status", "severity", "confidence",
        "medical_content", "nursing_content", "explanation", "issue_summary",
        "recommendation", "medical_evidence", "nursing_evidence", "alert_level",
        "closure_hours", "push_strategy", "outcome_bucket", "extra",
        "reasoning",
    }
    unmapped_fields = {key: value for key, value in source.items() if key not in known_keys}
    if unmapped_fields:
        # 保留工作流新增字段，避免临床推理或专属证据在落库时静默丢失。
        extra_data.setdefault("unmapped_fields", {}).update(unmapped_fields)
    if source.get("reasoning") not in (None, ""):
        # reasoning 是六类工作流现有输出的解释性扩展字段。保留在 extra_json，
        # 但不再将其误报为未知契约字段。
        extra_data["reasoning"] = source.get("reasoning")
    if not is_legacy:
        # 新审计类型不复用旧 evidence 列，防止语义错位
        if source.get("medical_evidence"):
            extra_data.setdefault("medical_evidence_legacy", source.get("medical_evidence"))
        if source.get("nursing_evidence"):
            extra_data.setdefault("nursing_evidence_legacy", source.get("nursing_evidence"))

    row = {
        "dimension_code": source.get("dimension_code", ""),
        "dimension": str(dimension_name),
        "status": source.get("status", "❓"),
        "severity": source.get("severity", ""),
        "confidence": source.get("confidence", 0),
        "medical_content": source.get("medical_content", ""),
        "nursing_content": source.get("nursing_content", ""),
        "explanation": source.get("explanation", ""),
        "issue_summary": source.get("issue_summary", ""),
        "recommendation": source.get("recommendation", ""),
        "medical_evidence_json": _json_text(source.get("medical_evidence", []) if is_legacy else [], "[]"),
        "nursing_evidence_json": _json_text(source.get("nursing_evidence", []) if is_legacy else [], "[]"),
        "alert_level": source.get("alert_level", ""),
        "closure_hours": source.get("closure_hours", 0),
        "push_strategy": source.get("push_strategy", ""),
        "outcome_bucket": source.get("outcome_bucket", ""),
    }
    return row, _json_text(extra_data, "{}")


def map_conclusion_row(parsed: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """将 parsed_output 映射为结论字段与 extra_json 字符串。"""
    source = _as_dict(parsed)
    focus_items = source.get("focus_items", [])
    extra = _as_dict(source.get("extra"))

    # 将聚合统计类字段并入 extra_json，便于后续导出/排查
    for key in ("parse_warning", "omitted_count", "aggregation_stats"):
        if key in source and source.get(key) not in (None, "", [], {}):
            extra[key] = source.get(key)

    row = {
        "has_inconsistency": 1 if source.get("inconsistency") else 0,
        "severity": source.get("severity", ""),
        "risk_score": source.get("risk_score", 0),
        "overall_conclusion": source.get("overall_conclusion", ""),
        "focus_items": _json_text(focus_items, "[]"),
        "audit_date": source.get("audit_date", ""),
        "reasoning_brief": source.get("reasoning_brief", ""),
        "ai_version": source.get("version", "1.0"),
        "alert_level": source.get("alert_level", ""),
        "closure_hours": source.get("closure_hours", 0),
        "push_strategy": source.get("push_strategy", ""),
        "outcome_bucket": source.get("outcome_bucket", ""),
        "overall_qc_summary": source.get("overall_qc_summary", ""),
    }
    return row, _json_text(extra, "{}")
