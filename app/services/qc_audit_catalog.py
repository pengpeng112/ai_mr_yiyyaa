"""审计类型目录读取器（065 WP-01 标准化前置）。

``app/services/qc_audit_catalog.json`` 是维度/高危类别/mr_type/来源标签的
唯一机器源（Single Source of Truth）。本模块提供只读加载与查询接口，
后端新增映射（来源标签、mr_type 别名等）一律经此查询目录，
禁止再手写第二份常量字典。

目录文件缺失或 JSON 损坏时记录 error 并返回空目录，绝不阻断推送主链路。
"""
from __future__ import annotations

import copy
import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: 未知审计类型的双栏来源缺省标签（与 PC 端既有回退文案一致）
FALLBACK_EVIDENCE_LABELS: tuple[str, str] = (
    "病历 / 医嘱摘录",
    "佐证材料（护理 / 检验 / 手术）",
)

_EMPTY_CATALOG: dict[str, Any] = {"catalog_version": "", "audit_types": []}


@lru_cache(maxsize=1)
def _load_catalog_cached() -> dict[str, Any]:
    path = Path(__file__).with_name("qc_audit_catalog.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logger.error("审计类型目录文件缺失: %s（按空目录降级，不阻断主链路）", path)
        return dict(_EMPTY_CATALOG)
    except (OSError, ValueError) as exc:
        logger.error("审计类型目录加载失败: %s（%s: %s）", path, type(exc).__name__, exc)
        return dict(_EMPTY_CATALOG)
    if not isinstance(data, dict) or not isinstance(data.get("audit_types"), list):
        logger.error("审计类型目录结构非法（audit_types 缺失或非数组）: %s", path)
        return dict(_EMPTY_CATALOG)
    return data


def load_catalog() -> dict[str, Any]:
    """返回目录原始结构（缓存副本）；结构见 qc_audit_catalog.json。"""
    return _load_catalog_cached()


def reset_catalog_cache() -> None:
    """清空目录缓存（测试隔离用；生产更新目录文件需重启进程生效）。"""
    _load_catalog_cached.cache_clear()


def catalog_version() -> str:
    """返回目录版本号（catalog_version），空目录返回空串。"""
    return str(load_catalog().get("catalog_version", "") or "")


def get_audit_spec(code: str) -> dict[str, Any] | None:
    """按 audit_type_code 返回目录条目深拷贝；未知 code 返回 None。"""
    key = str(code or "").strip()
    for spec in load_catalog().get("audit_types", []):
        if isinstance(spec, dict) and str(spec.get("code") or "").strip() == key:
            return copy.deepcopy(spec)
    return None


def resolve_code_by_mr_type(mr_type: str) -> str:
    """按 mr_type 主值或别名解析 audit_type_code；未命中返回空串。"""
    key = str(mr_type or "").strip()
    if not key:
        return ""
    for spec in load_catalog().get("audit_types", []):
        if not isinstance(spec, dict):
            continue
        values = {str(spec.get("mr_type") or "")}
        values.update(str(alias) for alias in spec.get("mr_type_aliases", []) or [])
        if key in values:
            return str(spec.get("code") or "")
    return ""


def evidence_labels(code: str) -> tuple[str, str]:
    """返回双栏证据来源标签 ``(a, b)``；未知类型返回通用缺省标签。"""
    spec = get_audit_spec(code)
    if not spec:
        return FALLBACK_EVIDENCE_LABELS
    labels = spec.get("evidence_labels") or {}
    label_a = str(labels.get("a") or "").strip()
    label_b = str(labels.get("b") or "").strip()
    if not label_a or not label_b:
        return FALLBACK_EVIDENCE_LABELS
    return (label_a, label_b)


def dimension_codes(code: str) -> list[str]:
    """按目录顺序返回维度编码列表；未知类型返回空列表。"""
    spec = get_audit_spec(code)
    if not spec:
        return []
    return [
        str(item.get("code") or "")
        for item in spec.get("dimensions", [])
        if isinstance(item, dict)
    ]
