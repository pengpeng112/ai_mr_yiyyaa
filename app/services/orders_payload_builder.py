"""orders_vs_progress_nursing payload builder（065 WP-02 第 7 类医嘱关联质控）。

数据底座：HIS.ORDERS（10.10.8.216 Oracle，PROMPT-00 §2.4 只读实证字典）+ Vastbase
病程/出院记录 + Oracle ydhl.v_hljl 护理 fanout。核心目标：高临床信噪比——
强过滤作废/草稿/化验检查/常规溶媒/纯计费项，保留高警示/抗菌/备血/输血/护理/
膳食/手术抢救/关键处置，长期医嘱区间化，字数硬控，无重点医嘱前置跳过。

命名约定（ADR-4）：builder 输出统一使用 ``mr_text``，绝不出现 ``mr_txt``。
"""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.data_source_loader import PatientBundle
else:
    PatientBundle = Any


# ── HIS.ORDERS 实证字典（PROMPT-00 §2.4） ──

#: 有效医嘱状态：1=新开 2=执行 3=停止 6=医生提交 7=医生停止；
#: 硬排除 4=作废 5=医生保存（草稿） 8=医生作废。
_VALID_ORDER_STATUSES = {"1", "2", "3", "6", "7"}
#: 剔除类别：C=化验 D=检查（由 jyjc_vs_bcnursing 核查）、B=贴敷 G=局麻费（低价值）。
_DROPPED_ORDER_CLASSES = {"C", "D", "B", "G"}

#: E=处置 关键临床词白名单（剔除注射费/换药费/气压治疗费等纯计费噪音）
_CRITICAL_TREATMENT_RE = re.compile(
    r"(吸氧|氧气|心电监护|血氧|监护|抢救|复苏|呼吸机|无创通气|导尿|引流|穿刺|透析|血滤|记24|出入量|雾化|冰毯|泵入)"
)
#: Z=其他嘱托 关键词白名单（剔除留陪人/敷料等噪音）
_CRITICAL_INSTRUCTION_RE = re.compile(r"(病危|病重|会诊|出院|转科|抢救|过敏|隔离|约束|跌倒|压疮)")
#: I=膳食 治疗性膳食白名单
_THERAPEUTIC_DIET_RE = re.compile(r"(禁饮食|禁食|流质|半流|糖尿病|低盐|低脂|鼻饲|肠内)")

#: A=药疗 纯配药溶媒（无独立临床主张）
_PURE_SOLVENT_RE = re.compile(
    r"^(?:0\.9%\s*氯化钠|5%\s*葡萄糖|10%\s*葡萄糖|葡萄糖氯化钠|灭菌注射用水|复方氯化钠|乳酸钠林格)"
)

#: 高警示药清单（任务书固定词表）
_HIGH_ALERT_DRUG_RE = re.compile(
    r"(氯化钾|胰岛素|肝素|华法林|利伐沙班|阿哌沙班|达比加群|氯吡格雷|替格瑞洛|阿司匹林"
    r"|肾上腺素|去甲肾上腺素|多巴胺|硝酸甘油|硝普钠|胺碘酮|地高辛"
    r"|吗啡|芬太尼|哌替啶|羟考酮|咪达唑仑|丙泊酚"
    r"|紫杉醇|顺铂|卡铂|奥沙利铂|甲氨蝶呤|环磷酰胺|地塞米松|甲泼尼龙|泼尼松)"
)
#: 常见抗菌药清单（priority=2）
_ANTIBIOTIC_RE = re.compile(
    r"(头孢|青霉素|阿莫西林|哌拉西林|美罗培南|亚胺培南|万古霉素|利奈唑胺|左氧氟沙星"
    r"|莫西沙星|阿奇霉素|克林霉素|甲硝唑|奥硝唑|替加环素|氟康唑|伏立康唑)"
)
#: 备血成分（AA 类高警示判定）
_BLOOD_PRODUCT_RE = re.compile(r"(红细胞|血浆|血小板|冷沉淀)")

#: 过敏史摘取（病程文本片段）
_ALLERGY_PATTERN_RE = re.compile(
    r"过敏(?:史|)?[：:]\s*([^。；;\n]{1,80})|(?:对|既往)[^。；;\n]{1,30}?过敏"
)

# ── 字数硬控（任务书 §3） ──

MAX_TOTAL_CHARS = 9500
MAX_ORDERS_SECTION_CHARS = 3500
MAX_PROGRESS_SECTION_CHARS = 3500
MAX_NURSING_SECTION_CHARS = 1500
MAX_DISCHARGE_SECTION_CHARS = 1000
MAX_KEY_ORDERS = 60

#: 备血/嘱托用药类别文案
_CATEGORY_BY_CLASS = {
    "A": "药疗",
    "AA": "备血/嘱托用药",
    "X": "输血",
    "F": "手术/抢救",
    "H": "护理",
    "I": "膳食",
    "E": "处置",
    "Z": "嘱托",
}


def _as_text(value: Any) -> str:
    return str(value or "").strip()


def _pick(record: dict[str, Any], *keys: str) -> str:
    for key in keys:
        text = _as_text(record.get(key))
        if text:
            return text
    return ""


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return _as_text(value).upper() in {"TRUE", "Y", "YES", "1"}


def _is_executing(order: dict[str, Any]) -> bool:
    """长期/临时医嘱是否仍处有效执行中（未停且状态为执行/提交/新开）。"""
    status = _pick(order, "order_status").upper()
    if status in {"3", "7"}:
        return False
    if _as_text(order.get("stop_flag")).upper() in {"1", "Y", "TRUE"}:
        return False
    if _pick(order, "stop_date_time", "stop_time"):
        return False
    return True


def classify_order(order: dict[str, Any]) -> dict[str, Any] | None:
    """对单条医嘱执行硬过滤与临床分级；噪音返回 None。"""
    order_class = _pick(order, "order_class").upper()
    status = _pick(order, "order_status").upper()
    order_text = _pick(order, "order_text", "order_name", "content")

    # 硬过滤 1：作废/草稿医嘱（状态非空且不在有效集合）
    if status and status not in _VALID_ORDER_STATUSES:
        return None
    # 硬过滤 2：化验/检查/贴敷/局麻费（由 jyjc_vs_bcnursing 核查或低价值）
    if order_class in _DROPPED_ORDER_CLASSES:
        return None

    base = {
        "order_class": order_class,
        "order_text": order_text,
        "order_code": _pick(order, "order_code"),
        "dosage": " ".join(part for part in (_pick(order, "dosage"), _pick(order, "dosage_units")) if part),
        "administration": _pick(order, "administration"),
        "frequency": _pick(order, "frequency"),
        "start_time": _pick(order, "start_time", "start_date_time"),
        "stop_time": _pick(order, "stop_date_time", "stop_time"),
        "enter_time": _pick(order, "enter_date_time"),
        "repeat_indicator": _as_text(order.get("repeat_indicator")),
        "executing": _is_executing(order),
    }

    if order_class == "X":
        # 输血执行：全量保留，核心高危
        base.update({"category": _CATEGORY_BY_CLASS["X"], "priority": 1, "high_alert": True})
        return base

    if order_class == "AA":
        # 嘱托药疗（备血/院外用药）：全量保留；备血成分视为高警示
        base.update({
            "category": _CATEGORY_BY_CLASS["AA"],
            "priority": 1,
            "high_alert": bool(_BLOOD_PRODUCT_RE.search(order_text)),
        })
        return base

    if order_class == "F":
        # 手术/抢救：全量保留
        base.update({"category": _CATEGORY_BY_CLASS["F"], "priority": 1, "high_alert": False})
        return base

    if order_class == "H":
        # 护理医嘱：全量保留
        base.update({"category": _CATEGORY_BY_CLASS["H"], "priority": 2, "high_alert": False})
        return base

    if order_class == "I":
        # 膳食：仅治疗性膳食
        if not _THERAPEUTIC_DIET_RE.search(order_text):
            return None
        base.update({"category": _CATEGORY_BY_CLASS["I"], "priority": 3, "high_alert": False})
        return base

    if order_class == "E":
        # 处置：仅保留关键临床词白名单项（剔除纯计费）
        if not _CRITICAL_TREATMENT_RE.search(order_text):
            return None
        base.update({"category": _CATEGORY_BY_CLASS["E"], "priority": 2, "high_alert": False})
        return base

    if order_class == "Z":
        # 其他嘱托：仅保留关键词白名单项（剔除留陪人/敷料）
        if not _CRITICAL_INSTRUCTION_RE.search(order_text):
            return None
        base.update({"category": _CATEGORY_BY_CLASS["Z"], "priority": 2, "high_alert": False})
        return base

    if order_class == "A":
        # 西药药疗：先剔除纯配药溶媒（无高警示、无皮试记录时）
        high_alert = bool(_HIGH_ALERT_DRUG_RE.search(order_text))
        has_skin_test = bool(_pick(order, "skin_date")) or bool(_pick(order, "perform_result"))
        limit_class = _as_text(order.get("limit_class"))
        special_resistance = _is_truthy(order.get("special_resistance_flag"))
        if _PURE_SOLVENT_RE.match(order_text) and not high_alert and not has_skin_test:
            return None
        if high_alert or limit_class in {"2", "3"} or special_resistance or has_skin_test:
            priority = 1
            high_alert = True
        elif _ANTIBIOTIC_RE.search(order_text):
            priority = 2
        else:
            priority = 4
        base.update({
            "category": _CATEGORY_BY_CLASS["A"],
            "priority": priority,
            "high_alert": high_alert,
            "limit_class": limit_class,
            "antibiotic": bool(_ANTIBIOTIC_RE.search(order_text)),
        })
        return base

    # 未知类别：保守丢弃（防止新类别噪音直送 Dify）
    return None


def filter_and_classify_orders(raw_orders: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """医嘱强过滤与分级降噪。

    Returns:
        (重点医嘱列表（按优先级截断至 MAX_KEY_ORDERS）, 降噪统计)
    """
    kept: list[dict[str, Any]] = []
    stats = {"raw": 0, "dropped_status": 0, "dropped_class": 0, "dropped_solvent": 0,
             "dropped_noise": 0, "dropped_priority_truncation": 0}
    for raw in raw_orders or []:
        if not isinstance(raw, dict):
            continue
        stats["raw"] += 1
        status = _pick(raw, "order_status").upper()
        order_class = _pick(raw, "order_class").upper()
        order_text = _pick(raw, "order_text", "order_name", "content")
        if status and status not in _VALID_ORDER_STATUSES:
            stats["dropped_status"] += 1
            continue
        if order_class in _DROPPED_ORDER_CLASSES:
            stats["dropped_class"] += 1
            continue
        classified = classify_order(raw)
        if classified is None:
            if order_class == "A" and _PURE_SOLVENT_RE.match(order_text):
                stats["dropped_solvent"] += 1
            else:
                stats["dropped_noise"] += 1
            continue
        kept.append(classified)

    # 排序（稳定两步）：先开始时间 DESC（新近在前），再按优先级 ASC、执行中优先
    kept.sort(key=lambda item: item.get("start_time") or "", reverse=True)
    kept.sort(key=lambda item: (int(item.get("priority", 9)), 0 if item.get("executing") else 1))

    if len(kept) > MAX_KEY_ORDERS:
        stats["dropped_priority_truncation"] = len(kept) - MAX_KEY_ORDERS
        kept = kept[:MAX_KEY_ORDERS]
    return kept, stats


def extract_allergy_summary(patient_info: dict[str, Any], progress_records: list[dict[str, Any]]) -> str:
    """从患者信息与病程文本中摘取过敏史摘要，降低模型跨文书查找负担。"""
    fragments: list[str] = []
    direct = _pick(patient_info or {}, "allergy_history", "allergy", "过敏史")
    if direct:
        fragments.append(direct)
    for record in progress_records or []:
        if not isinstance(record, dict):
            continue
        content = _pick(record, "content", "病历文书_内容", "text")
        if not content:
            continue
        for match in _ALLERGY_PATTERN_RE.finditer(content):
            text = (match.group(1) or match.group(0) or "").strip()
            if text and text not in fragments:
                fragments.append(text)
    return "；".join(fragments[:10])


def _format_order_line(index: int, order: dict[str, Any]) -> str:
    is_long = _as_text(order.get("repeat_indicator")) in {"1", "TRUE", "Y"}
    repeat_tag = "长嘱" if is_long else "临时"
    if is_long:
        exec_tag = "有效执行中" if order.get("executing") else "已停嘱"
    else:
        exec_tag = "有效执行中" if order.get("executing") else "单次临时医嘱"
    start_t = _as_text(order.get("start_time"))
    stop_t = _as_text(order.get("stop_time"))
    period = ""
    if start_t:
        period = start_t
        if stop_t and stop_t != start_t:
            period += f"~{stop_t}"
    parts = [
        f"{index}. [{order.get('category', '')}][{repeat_tag}][{exec_tag}]",
        order.get("order_text", ""),
    ]
    if order.get("dosage"):
        parts.append(f"剂量:{order['dosage']}")
    if order.get("frequency"):
        parts.append(f"频次:{order['frequency']}")
    if order.get("administration"):
        parts.append(f"途径:{order['administration']}")
    if period:
        parts.append(f"时间:{period}")
    if order.get("high_alert"):
        parts.append("[高警示]")
    if order.get("antibiotic"):
        parts.append("[抗菌药]")
    return " ".join(str(part) for part in parts if part)


def _truncate_lines(lines: list[str], max_chars: int) -> str:
    """按行拼接并在预算内截断（保留完整行，不产生半句）。"""
    budget: list[str] = []
    total = 0
    for line in lines:
        cost = len(line) + 1
        if total + cost > max_chars:
            break
        budget.append(line)
        total += cost
    return "\n".join(budget)


def _collect_source_records(bundle: PatientBundle, *source_names: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for name in source_names:
        for item in bundle.sources.get(name, []) or []:
            if isinstance(item, dict):
                records.append(item)
    return records


def build_orders_progress_nursing_payload(
    audit_type: Any,
    bundle: PatientBundle,
    query_date: str,
    audit_run_mode: str = "daily_increment",
) -> tuple[dict[str, Any], str]:
    """构建医嘱 vs 病程/护理核查 payload（mr_text 总长 ≤ 9500 字）。

    分区预算：医嘱 ≤3500、病程 ≤3500、护理 ≤1500、出院 ≤1000。
    ``source_status`` 键名与 ``qc_audit_catalog.json`` 的 ``source_rules`` 严格一致。
    """
    from app.services.payload_composer import _extract_patient_info

    patient_info = _extract_patient_info(bundle)
    raw_orders = _collect_source_records(bundle, "orders")
    progress_records = _collect_source_records(bundle, "progress")
    nursing_records = _collect_source_records(bundle, "nursing")
    discharge_records = _collect_source_records(bundle, "discharge")

    key_orders, denoise_stats = filter_and_classify_orders(raw_orders)
    allergy_summary = extract_allergy_summary(patient_info, progress_records)

    # ── source_status 先行计算（WP-05R P0-1：mr_text 头部直嵌机器精确 JSON，
    # 与 Dify V6.1 orders_prefilter.js / gate_core.js 的 required_source_groups /
    # optional_source_dims 形成双保险闭环，防模型凭空臆造缺源维度） ──
    source_status = {
        "orders_present": bool(key_orders),
        "orders_count": len(key_orders),
        "progress_record_present": bool(progress_records),
        "nursing_record_present": bool(nursing_records),
        "discharge_present": bool(discharge_records),
        "audit_run_mode": audit_run_mode,
    }

    # ── mr_text 分区构建（严格 mr_text 命名） ──
    header_lines = [
        f"审核日期: {query_date}",
        f"患者ID: {patient_info.get('patient_id', '')}",
        f"住院次数: {patient_info.get('visit_number', '')}",
        f"患者姓名: {patient_info.get('patient_name', '')}",
        f"科室: {patient_info.get('dept', '')}",
        f"运行模式: {audit_run_mode}",
    ]
    if allergy_summary:
        header_lines.append(f"过敏史摘要: {allergy_summary}")
    header_lines.append("【数据源完整性 source_status】")
    header_lines.append(json.dumps(source_status, ensure_ascii=False))

    orders_lines = ["[有效医嘱（已过滤作废/溶媒/计费噪音，按优先级排序）]"]
    if key_orders:
        orders_lines.extend(_format_order_line(i, o) for i, o in enumerate(key_orders, start=1))
    else:
        orders_lines.append("- 无重点临床医嘱")
    orders_section = _truncate_lines(orders_lines, MAX_ORDERS_SECTION_CHARS)

    progress_lines = ["[病程记录]"]
    if progress_records:
        for idx, rec in enumerate(progress_records, start=1):
            progress_lines.append(
                f"- {idx}. {_pick(rec, 'record_name', '病历文书_名称')} "
                f"{_pick(rec, 'event_time', '病历标题时间')}: "
                f"{_pick(rec, 'content', '病历文书_内容')}"
            )
    else:
        progress_lines.append("- 无病程记录")
    progress_section = _truncate_lines(progress_lines, MAX_PROGRESS_SECTION_CHARS)

    nursing_lines = ["[护理记录]"]
    if nursing_records:
        for idx, rec in enumerate(nursing_records, start=1):
            nursing_lines.append(
                f"- {idx}. {_pick(rec, 'record_name', '护理单类型')} "
                f"{_pick(rec, 'event_time', '护理记录时间')}: "
                f"{_pick(rec, 'content', '病情观察及护理措施')}"
            )
    else:
        nursing_lines.append("- 无护理记录")
    nursing_section = _truncate_lines(nursing_lines, MAX_NURSING_SECTION_CHARS)

    discharge_lines = ["[出院记录]"]
    if discharge_records:
        for idx, rec in enumerate(discharge_records, start=1):
            discharge_lines.append(
                f"- {idx}. {_pick(rec, 'record_name')} {_pick(rec, 'event_time')}: "
                f"{_pick(rec, 'content')}"
            )
    else:
        discharge_lines.append("- 无出院记录（在院或未提供）")
    discharge_section = _truncate_lines(discharge_lines, MAX_DISCHARGE_SECTION_CHARS)

    mr_text = "\n".join(
        ["\n".join(header_lines), "", orders_section, "", progress_section, "",
         nursing_section, "", discharge_section]
    ).strip()
    if len(mr_text) > MAX_TOTAL_CHARS:
        mr_text = mr_text[:MAX_TOTAL_CHARS]

    payload = {
        "request_id": f"{audit_type.code}:{bundle.bundle_id}:{query_date}",
        "audit_date": query_date,
        "audit_type_code": audit_type.code,
        "audit_type_name": audit_type.name,
        "patient_info": patient_info,
        "orders": key_orders,
        "progress_records": progress_records,
        "nursing_records": nursing_records,
        "discharge_records": discharge_records,
        "allergy_summary": allergy_summary,
        "source_status": source_status,
        "denoise_stats": denoise_stats,
        "mr_text": mr_text,
    }
    return payload, mr_text
