"""065 WP-02 回归单测：第 7 类「医嘱与病程及护理核查」后端全链路。

覆盖任务书要求的 10 项核心用例：
1.  作废/草稿医嘱、化验检查、纯溶媒、计费处置、噪音嘱托精准过滤
2.  高警示药/抗菌药/备血/输血/护理/膳食/手术抢救/关键处置/嘱托保留并正确分级
3.  长期医嘱区间与已停嘱/有效执行中状态
4.  病程过敏史自动抽入 allergy_summary
5.  超多医嘱时 mr_text 严格长度上限
6.  仅常规溶媒触发 empty_key_orders 跳过（双执行器前置）
7.  parser + validator 对 6 维输出（合法 high / 非法 safety_category 降中危 / 缺出院 unknown）
8.  high_risk_semantic_shadow 识别已停嘱/皮试阴性假阳性
9.  scheduler_run_modes 双模式 SQL 转换正确且 discharge_effectiveness_warnings 为空
10. mr_text 命名规范 + source_status 键名与目录 source_rules 一致
"""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from app.services import qc_audit_catalog as catalog
from app.services.orders_payload_builder import (
    MAX_KEY_ORDERS,
    MAX_TOTAL_CHARS,
    build_orders_progress_nursing_payload,
    extract_allergy_summary,
    filter_and_classify_orders,
)


@pytest.fixture(autouse=True)
def _reset_catalog_cache():
    catalog.reset_catalog_cache()
    yield
    catalog.reset_catalog_cache()


def _order(**kw) -> dict:
    base = {
        "patient_id": "P001", "visit_id": "1", "order_no": "1", "order_sub_no": "0",
        "repeat_indicator": 0, "order_class": "A", "order_code": "X001",
        "order_text": "", "dosage": "", "dosage_units": "", "administration": "静滴",
        "frequency": "qd", "start_time": "2026-11-24 08:00:00", "stop_date_time": "",
        "enter_date_time": "2026-11-24 07:50:00", "order_status": "2", "stop_flag": "0",
        "ordering_dept": "0401", "doctor": "D001", "stop_doctor": "", "perform_result": "",
        "skin_date": "", "limit_class": "", "special_resistance_flag": 0, "urgent": 0,
        "drug_billing_attr": "",
    }
    base.update(kw)
    return base


def _make_bundle(sources: dict, bundle_id: str = "P001_1") -> SimpleNamespace:
    """与 PatientBundle duck-兼容的测试 bundle（含 payload_composer 需要的属性）。"""
    return SimpleNamespace(
        bundle_id=bundle_id,
        group_values={"patient_id": "P001", "visit_number": "1"},
        sources=sources,
        primary_source="orders",
        source_field_mappings={},
    )


# ── 用例 1：硬过滤 ──

def test_invalid_and_noise_orders_filtered():
    raw = [
        _order(order_text="注射用青霉素钠", order_status="8"),          # 医生作废
        _order(order_text="某某草稿药", order_status="5"),              # 草稿
        _order(order_text="某某作废药", order_status="4"),              # 作废
        _order(order_text="血常规", order_class="C", order_status="2"),  # 化验
        _order(order_text="胸部CT", order_class="D", order_status="2"),  # 检查
        _order(order_text="止呕贴", order_class="B", order_status="2"),  # 贴敷
        _order(order_text="局麻费", order_class="G", order_status="2"),  # 局麻费
        _order(order_text="0.9%氯化钠注射液(100ml)", order_class="A", order_status="2"),  # 纯溶媒
        _order(order_text="5%葡萄糖注射液", order_class="A", order_status="2"),          # 纯溶媒
        _order(order_text="注射费", order_class="E", order_status="2"),  # 计费处置
        _order(order_text="换药费", order_class="E", order_status="2"),  # 计费处置
        _order(order_text="留陪人", order_class="Z", order_status="2"),  # 噪音嘱托
        _order(order_text="敷料更换", order_class="Z", order_status="2"),  # 噪音嘱托
        _order(order_text="普通糖水", order_class="W", order_status="2"),  # 未知类别
    ]
    kept, stats = filter_and_classify_orders(raw)
    assert kept == []
    assert stats["dropped_status"] == 3
    assert stats["dropped_class"] == 4
    assert stats["dropped_solvent"] == 2
    # 4 条白名单外噪音（计费/嘱托）+ 1 条未知类别 W 全部归噪音
    assert stats["dropped_noise"] == 5


# ── 用例 2：保留与分级 ──

def test_key_orders_kept_with_correct_priority():
    raw = [
        _order(order_text="15%氯化钾注射液", order_class="A", order_status="2"),
        _order(order_text="门冬胰岛素注射液", order_class="A", order_status="2"),
        _order(order_text="注射用头孢呋辛钠", order_class="A", order_status="2", limit_class="2"),
        _order(order_text="悬浮红细胞 2U", order_class="AA", order_status="2"),
        _order(order_text="院外口服药", order_class="AA", order_status="2"),
        _order(order_text="输注悬浮去白红细胞", order_class="X", order_status="2"),
        _order(order_text="Ⅰ级护理", order_class="H", order_status="2"),
        _order(order_text="术前禁饮食", order_class="I", order_status="2"),
        _order(order_text="普通饮食", order_class="I", order_status="2"),   # 非治疗性膳食→过滤
        _order(order_text="全麻下阑尾切除术", order_class="F", order_status="2"),
        _order(order_text="心电监护", order_class="E", order_status="2"),
        _order(order_text="氧气吸入", order_class="E", order_status="2"),
        _order(order_text="告病危", order_class="Z", order_status="2"),
        _order(order_text="请心内科会诊", order_class="Z", order_status="2"),
    ]
    kept, stats = filter_and_classify_orders(raw)
    by_text = {item["order_text"]: item for item in kept}
    # 过滤：非治疗性膳食
    assert "普通饮食" not in by_text
    assert len(kept) == 13
    # priority=1（高警示/备血/输血/手术/抢救）
    assert by_text["15%氯化钾注射液"]["priority"] == 1 and by_text["15%氯化钾注射液"]["high_alert"] is True
    assert by_text["门冬胰岛素注射液"]["high_alert"] is True
    assert by_text["注射用头孢呋辛钠"]["priority"] == 1 and by_text["注射用头孢呋辛钠"]["high_alert"] is True  # limit_class=2
    assert by_text["悬浮红细胞 2U"]["priority"] == 1 and by_text["悬浮红细胞 2U"]["high_alert"] is True
    assert by_text["院外口服药"]["priority"] == 1 and by_text["院外口服药"]["high_alert"] is False
    assert by_text["输注悬浮去白红细胞"]["priority"] == 1 and by_text["输注悬浮去白红细胞"]["category"] == "输血"
    assert by_text["全麻下阑尾切除术"]["priority"] == 1 and by_text["全麻下阑尾切除术"]["category"] == "手术/抢救"
    # 抗菌药 priority=2（limit_class 未标时）
    abx = _order(order_text="阿奇霉素注射液", order_class="A", order_status="2")
    classified = classify(abx)
    assert classified["priority"] == 2 and classified["antibiotic"] is True
    # 护理/关键处置/嘱托 priority=2
    assert by_text["Ⅰ级护理"]["priority"] == 2 and by_text["Ⅰ级护理"]["category"] == "护理"
    assert by_text["心电监护"]["priority"] == 2 and by_text["心电监护"]["category"] == "处置"
    assert by_text["告病危"]["priority"] == 2 and by_text["告病危"]["category"] == "嘱托"
    # 治疗性膳食 priority=3
    assert by_text["术前禁饮食"]["priority"] == 3 and by_text["术前禁饮食"]["category"] == "膳食"


def classify(order):
    from app.services.orders_payload_builder import classify_order
    return classify_order(order)


# ── 用例 3：长期医嘱区间与执行状态 ──

def test_long_term_order_interval_and_exec_state():
    raw = [
        _order(order_text="注射用青霉素钠", repeat_indicator=1, order_status="2",
               start_time="2026-11-20 08:00:00", stop_date_time=""),
        _order(order_text="阿奇霉素注射液", repeat_indicator=1, order_status="3",
               start_time="2026-11-20 08:00:00", stop_date_time="2026-11-23 10:00:00"),
        _order(order_text="心电监护", order_class="E", repeat_indicator=0, order_status="2",
               start_time="2026-11-24 09:00:00"),
    ]
    kept, _ = filter_and_classify_orders(raw)
    by_text = {item["order_text"]: item for item in kept}
    assert by_text["注射用青霉素钠"]["executing"] is True
    assert by_text["注射用青霉素钠"]["start_time"] == "2026-11-20 08:00:00"
    assert by_text["注射用青霉素钠"]["stop_time"] == ""
    assert by_text["阿奇霉素注射液"]["executing"] is False
    assert by_text["阿奇霉素注射液"]["stop_time"] == "2026-11-23 10:00:00"
    assert by_text["心电监护"]["executing"] is True
    # 排序：执行中优先于已停
    assert kept[0]["order_text"] in {"注射用青霉素钠", "心电监护"}


# ── 用例 4：过敏史抽取 ──

def test_allergy_summary_extracted():
    patient_info = {"allergy_history": "青霉素过敏"}
    progress = [
        {"record_name": "首次病程", "event_time": "2026-11-20 09:00", "content": "既往体健，过敏史：对磺胺类药物过敏。诊断..."},
        {"record_name": "日常病程", "event_time": "2026-11-22 09:00", "content": "患者对头孢曲松过敏，改用阿奇霉素。"},
    ]
    summary = extract_allergy_summary(patient_info, progress)
    assert "青霉素过敏" in summary
    assert "对磺胺类药物过敏" in summary
    assert "对头孢曲松过敏" in summary
    # 无过敏信息返回空
    assert extract_allergy_summary({}, [{"content": "病情平稳"}]) == ""


# ── 用例 5：长度硬控 ──

def test_mr_text_length_hard_limit_with_many_orders():
    raw_orders = [
        _order(order_no=str(i), order_text=f"高警示药品{i}号 氯化钾注射液",
               order_class="A", order_status="2", start_time=f"2026-11-{(i % 28) + 1:02d} 08:00:00")
        for i in range(300)
    ]
    progress = [
        {"record_name": f"病程{i}", "event_time": "2026-11-24 08:00",
         "content": "病程内容" * 80}
        for i in range(30)
    ]
    audit_type = SimpleNamespace(code="orders_vs_progress_nursing", name="医嘱与病程及护理质控", payload={"builder": "orders_progress_nursing"})
    bundle = _make_bundle({"orders": raw_orders, "progress": progress, "nursing": [], "discharge": []})
    payload, mr_text = build_orders_progress_nursing_payload(audit_type, bundle, "2026-11-24")
    assert len(mr_text) <= MAX_TOTAL_CHARS
    assert len(payload["orders"]) <= MAX_KEY_ORDERS
    assert payload["source_status"]["orders_count"] == len(payload["orders"])


# ── 用例 6：empty_key_orders 跳过（双执行器前置） ──

def test_empty_orders_skip_reason_and_executor_integration(monkeypatch):
    from app.services.push_skip_policy import get_empty_orders_skip_reason

    solvent_only_payload = {
        "audit_type_code": "orders_vs_progress_nursing",
        "orders": [],
        "progress_records": [{"content": "病程"}],
        "nursing_records": [],
    }
    assert get_empty_orders_skip_reason(solvent_only_payload) == "无重点临床医嘱（仅常规溶媒/计费或为空），跳过 Dify 推送"
    no_docs_payload = {
        "audit_type_code": "orders_vs_progress_nursing",
        "orders": [{"order_text": "氯化钾"}],
        "progress_records": [],
        "nursing_records": [],
    }
    assert get_empty_orders_skip_reason(no_docs_payload) == "病程和护理记录均为空，跳过 Dify 推送"
    # 非本类型不受影响
    assert get_empty_orders_skip_reason({"audit_type_code": "progress_vs_nursing", "orders": []}) == ""
    normal_payload = {
        "audit_type_code": "orders_vs_progress_nursing",
        "orders": [{"order_text": "氯化钾"}],
        "progress_records": [{"content": "病程"}],
        "nursing_records": [],
    }
    assert get_empty_orders_skip_reason(normal_payload) == ""

    # PushExecutor._push_single_record 前置跳过接线（DB/dify 全 mock）
    from datetime import datetime
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from app.database import Base, _push_log_current_identity_index_ddl
    from app.models import PushLog
    from app.services.push_executor import PushConfig, PushExecutor

    def _real_skipped_log():
        return PushLog(
            push_time=datetime.now(), trigger_type="manual", query_date="2026-11-24",
            patient_id="P001", visit_number="1",
            audit_type_code="orders_vs_progress_nursing", audit_run_mode="daily_increment",
            status="skipped", pushed_flag=0, source_record_key="orders::test::P001::1",
        )

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text(_push_log_current_identity_index_ddl("push_log", "sqlite")))
    db = sessionmaker(bind=engine)()
    pushed_to_dify = []
    try:
        monkeypatch.setattr("app.services.push_executor.push_to_dify",
                            lambda *a, **k: pushed_to_dify.append(1) or {})
        monkeypatch.setattr(
            PushExecutor, "_build_payload_and_mr_text",
            lambda *a: (
                SimpleNamespace(group_values={"patient_id": "P001", "visit_number": "1"}),
                solvent_only_payload, "mr-text", "P001", "1", [{}],
            ),
        )
        monkeypatch.setattr(PushExecutor, "_get_skip_reason", lambda *a, **k: ("", ""))
        monkeypatch.setattr(PushExecutor, "_create_skipped_push_log", lambda *a, **k: _real_skipped_log())
        cfg = PushConfig(trigger_type="manual", query_date="2026-11-24",
                         audit_type_code="orders_vs_progress_nursing")
        outcome = PushExecutor({})._push_single_record(db, "P001", [{}], cfg)
        assert outcome["status"] == "skipped"
        assert outcome["skip_reason"] == "empty_key_orders"
        assert pushed_to_dify == [], "空重点医嘱不得调用 Dify"
    finally:
        db.close()

    # BulkPushExecutor 同步接入
    from app.services.bulk_push_executor import BulkPushExecutor
    bulk_pushed = []
    monkeypatch.setattr("app.services.bulk_push_executor.push_to_dify",
                        lambda *a, **k: bulk_pushed.append(1) or {})
    monkeypatch.setattr(PushExecutor, "_build_payload_and_mr_text",
                        lambda *a: (
                            SimpleNamespace(group_values={"patient_id": "P001", "visit_number": "1"}),
                            solvent_only_payload, "mr-text", "P001", "1", [{}],
                        ))
    monkeypatch.setattr(PushExecutor, "_get_skip_reason", lambda *a, **k: ("", ""))
    monkeypatch.setattr(PushExecutor, "_create_skipped_push_log", lambda *a, **k: _real_skipped_log())
    from app.services.push_idempotency import claim_execution
    monkeypatch.setattr("app.services.push_idempotency.claim_execution", lambda *a, **k: (None, True, ""))
    monkeypatch.setattr("app.services.bulk_push_executor.SessionLocal", sessionmaker(bind=engine))
    outcome = BulkPushExecutor({"base_url": "http://dify.local/v1", "api_key": "k"})._process_single(
        "P001", [{}],
        PushConfig(trigger_type="manual", query_date="2026-11-24", audit_type_code="orders_vs_progress_nursing"),
    )
    assert outcome["status"] == "skipped"
    assert outcome["skip_reason"] == "empty_key_orders"
    assert bulk_pushed == []


# ── 用例 7：6 维解析与契约校验 ──

_DIM_CODES = [
    "allergy_order_safety",
    "critical_order_documentation",
    "medication_progress_consistency",
    "nursing_order_execution_consistency",
    "discharge_medication_consistency",
    "order_timeline_consistency",
]


def _v6_dim(code: str, **kw) -> dict:
    base = {
        "dimension_code": code, "status": "pass", "severity": "low", "alert_level": "blue",
        "confidence": 0.9, "issue_summary": "未见明显矛盾", "recommendation": "无需修改",
        "medical_evidence": [], "nursing_evidence": [],
        "closure_hours": 0, "push_strategy": "review_only", "outcome_bucket": "none",
        "extra": {"issues": [], "source_labels": {"a": "HIS 有效医嘱", "b": "病程 / 护理 / 过敏史"}},
    }
    base.update(kw)
    return base


def _v6_output(dimensions: list[dict], severity: str = "low") -> dict:
    return {
        "version": "2.1",
        "audit_type": {"code": "orders_vs_progress_nursing", "name": "", "dimensions": []},
        "patient_summary": {"patient_id": "P001", "patient_name": "测试甲", "visit_number": "1",
                            "dept": "测试科室", "query_date": "2026-11-24"},
        "audit_summary": {"has_inconsistency": severity != "low", "severity": severity,
                          "risk_score": 90 if severity == "high" else 0,
                          "overall_conclusion": "结论", "focus_items": [], "reasoning_brief": "结论"},
        "dimensions": dimensions,
        "_meta": {"workflow_version": "6.1.0", "catalog_version": catalog.catalog_version(),
                  "catalog_digest": "deadbeef", "gate_version": "formal_high_gate_v3",
                  "audit_type_code": "orders_vs_progress_nursing"},
    }


def _parse(payload_obj: dict) -> dict:
    from app.dify_pusher import parse_dify_structured_output
    return parse_dify_structured_output(
        {"hcjg": json.dumps(payload_obj, ensure_ascii=False)}, "hcjg",
        audit_type_code="orders_vs_progress_nursing",
    )


def test_orders_six_dimension_valid_high_passes_contract():
    dims = [_v6_dim(code) for code in _DIM_CODES]
    dims[0] = _v6_dim(
        "allergy_order_safety", status="fail", severity="high", alert_level="red",
        confidence=0.96,
        issue_summary="【过敏用药冲突】登记青霉素过敏但仍执行青霉素钠",
        medical_evidence=["09:00 有效长嘱：注射用青霉素钠 80万U 静滴"],
        nursing_evidence=["08:30 首次病程：既往青霉素过敏史明确记录"],
        closure_hours=24, push_strategy="immediate", outcome_bucket="primary",
        extra={"issues": [{
            "event_key": "allergy_penicillin", "level": "severe", "high_eligible": True,
            "issue_mode": "contradiction", "safety_category": "allergy_medication",
            "source_a": "his_orders", "evidence_a": "09:00 有效长嘱：注射用青霉素钠 80万U",
            "source_b": "progress_record", "evidence_b": "08:30 首次病程：既往青霉素过敏史",
            "confidence": 0.96,
        }]},
    )
    parsed = _parse(_v6_output(dims, severity="high"))
    assert parsed["parse_success"] is True
    assert parsed["contract_valid"] is True, parsed.get("contract_errors")
    assert parsed["workflow_meta"]["audit_type_code"] == "orders_vs_progress_nursing"
    by_code = {d["dimension_code"]: d for d in parsed["dimensions"]}
    assert by_code["allergy_order_safety"]["severity"] == "high"
    assert by_code["discharge_medication_consistency"]["closure_hours"] == 0
    for d in parsed["dimensions"]:
        assert d["extra"]["source_labels"] == {"a": "HIS 有效医嘱", "b": "病程 / 护理 / 过敏史"}


def test_orders_illegal_safety_category_high_downgraded():
    from app.services.dify_schema_parser import _HIGH_RISK_GOVERNED_AUDIT_TYPES

    assert "orders_vs_progress_nursing" in _HIGH_RISK_GOVERNED_AUDIT_TYPES
    dims = [_v6_dim(code) for code in _DIM_CODES]
    dims[1] = _v6_dim(
        "critical_order_documentation", status="fail", severity="high", alert_level="red",
        confidence=0.95,
        issue_summary="【危重医嘱与病程冲突】抢救医嘱无病程记录",
        medical_evidence=["09:00 抢救医嘱：心肺复苏术"],
        nursing_evidence=["10:00 病程：常规查房记录"],
        extra={"issues": [{
            "event_key": "cpr_gap", "level": "severe", "high_eligible": True,
            "issue_mode": "contradiction",
            "safety_category": "fabricated_illegal_category",
            "source_a": "his_orders", "evidence_a": "09:00 抢救医嘱：心肺复苏术",
            "source_b": "progress_record", "evidence_b": "10:00 病程：常规查房记录",
            "confidence": 0.95,
        }]},
    )
    parsed = _parse(_v6_output(dims, severity="high"))
    by_code = {d["dimension_code"]: d for d in parsed["dimensions"]}
    # 非法 safety_category 不满足高危硬门槛 → 降为 warn/medium/yellow
    assert by_code["critical_order_documentation"]["severity"] != "high"
    assert by_code["critical_order_documentation"]["status"] in {"warn", "unknown"}


def test_orders_missing_discharge_record_dimension_unknown():
    """在院缺出院记录：门控产出 unknown 维度，契约校验不因 unknown 报错。"""
    dims = [_v6_dim(code) for code in _DIM_CODES]
    dims[4] = _v6_dim(
        "discharge_medication_consistency", status="unknown", severity="low",
        alert_level="gray", confidence=0.5,
        issue_summary="患者当前在院或未提供出院记录，本维度暂不评价",
    )
    parsed = _parse(_v6_output(dims))
    assert parsed["parse_success"] is True
    assert parsed["contract_valid"] is True, parsed.get("contract_errors")
    by_code = {d["dimension_code"]: d for d in parsed["dimensions"]}
    assert by_code["discharge_medication_consistency"]["status"] == "unknown"


# ── 用例 8：语义 shadow 医嘱假阳性护栏 ──

def test_semantic_shadow_order_false_positive_guards():
    from app.services.high_risk_semantic_shadow import evaluate_semantic_high_risk_dim

    def _high_dim(med, nur, issues=None):
        return {
            "dimension_code": "allergy_order_safety", "status": "fail",
            "severity": "high", "confidence": 0.95,
            "medical_evidence": med, "nursing_evidence": nur,
            "extra": {"issues": issues or []},
        }

    # ① 已停嘱且无时间重叠
    stopped = _high_dim(
        ["11-20 医嘱：青霉素钠（已停嘱）"], ["11-24 病程：患者青霉素皮试阳性史"],
        [{"evidence_a": "医嘱 11-22 已停止执行", "evidence_b": "病程 11-24 记载", "confidence": 0.95}],
    )
    report = evaluate_semantic_high_risk_dim(stopped, "orders_vs_progress_nursing")
    assert "order_stopped_no_time_overlap" in report["reasons"]
    # ② 皮试阴性/已脱敏/改用
    desensitized = _high_dim(
        ["医嘱：头孢曲松钠"], ["病程：皮试阴性后使用，既往对青霉素过敏"],
    )
    report = evaluate_semantic_high_risk_dim(desensitized, "orders_vs_progress_nursing")
    assert "skin_test_negative_or_desensitized" in report["reasons"]
    # ③ 纯溶媒（无高警示词）
    solvent = _high_dim(
        ["医嘱：0.9%氯化钠注射液 100ml"], ["病程：青霉素过敏（与溶媒无关的记载）"],
    )
    report = evaluate_semantic_high_risk_dim(solvent, "orders_vs_progress_nursing")
    assert "pure_solvent_vehicle_not_clinical_conflict" in report["reasons"]
    # 对照：非医嘱类型不触发新护栏
    report_other = evaluate_semantic_high_risk_dim(stopped, "progress_vs_nursing")
    assert "order_stopped_no_time_overlap" not in report_other["reasons"]
    # 对照：合法双证据冲突（无护栏命中）不产生新原因
    clean = _high_dim(
        ["09:00 医嘱执行：注射用青霉素钠 80万U 静滴 有效执行中"],
        ["08:30 首次病程记录：患者既往青霉素过敏史明确，时间重叠提示同期执行中矛盾"],
    )
    report_clean = evaluate_semantic_high_risk_dim(clean, "orders_vs_progress_nursing")
    assert not {"order_stopped_no_time_overlap", "skin_test_negative_or_desensitized",
                "pure_solvent_vehicle_not_clinical_conflict"} & set(report_clean["reasons"])


# ── 用例 9：双模式调度转换 ──

def _orders_audit_type():
    from app.schemas import AuditTypeConfig
    config = json.loads((ROOT).joinpath("config", "config.json.template").read_text(encoding="utf-8"))
    orders = next(i for i in config["audit_types"] if i["code"] == "orders_vs_progress_nursing")
    return AuditTypeConfig.model_validate(orders), config


ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


def test_scheduler_run_modes_conversions_and_warnings():
    from app.services.scheduler_run_modes import (
        audit_type_for_run_mode,
        discharge_effectiveness_warnings,
    )

    audit_type, config = _orders_audit_type()

    # WP-05R P0-1：模板 SQL 以 jhemr.v_qybr a 为主表 + HIS.ORDERS o 医嘱表，
    # daily 注入 a.出院日期 IS NULL（v_qybr 在院锚点）+ o.* 有效医嘱窗口
    daily = audit_type_for_run_mode(audit_type, "daily_increment")
    sql_daily = daily.sources["orders"].query_sql
    assert "FROM jhemr.v_qybr a" in sql_daily
    assert "JOIN HIS.ORDERS o" in sql_daily
    assert "a.\"次数\" AS visit_number" in sql_daily
    assert "a.出院日期 IS NULL" in sql_daily
    assert "o.STOP_DATE_TIME IS NULL" in sql_daily
    assert "o.ENTER_DATE_TIME >= TO_DATE(:query_date" in sql_daily
    # 医嘱限定条件必须落在 o. 别名上（a=v_qybr 无 ORDER_STATUS 等英文列）
    assert "o.ORDER_STATUS IN ('2', '3', '6')" in sql_daily
    assert ":query_date" in sql_daily and "{dept_filter}" in sql_daily

    # discharge：注入出院日期过滤（v_qybr a."出院日期" 合法）
    discharge = audit_type_for_run_mode(audit_type, "discharge_final")
    sql_discharge = discharge.sources["orders"].query_sql
    assert 'a."出院日期" >= TO_DATE(:query_date' in sql_discharge
    # 原配置不被就地修改
    assert "出院日期" not in audit_type.sources["orders"].query_sql

    # 静态生效性诊断：orders 源含 {dept_filter} + 别名 a → 无 warn
    assert discharge_effectiveness_warnings(config) == []


def test_orders_template_sql_normalize_and_mr_text_source_status():
    """WP-05R P0-1 回归：模板 SQL 选出的字段满足 orders 契约（防 100% 丢包）
    且 mr_text 头部直嵌机器精确 source_status JSON（与 Dify V6.1 门控双保险）。"""
    from app.services.source_field_contract import normalize_source_record

    audit_type, _config = _orders_audit_type()
    sql = audit_type.sources["orders"].query_sql
    assert "visit_number" in sql, "orders SQL 必须输出 visit_number（REQUIRED_GROUP_KEYS）"

    # 用模板 SQL 别名列构造一条医嘱 dict（与 SELECT 输出列一一对应）
    record = {
        "patient_id": "P001", "visit_number": "1", "visit_id": "1",
        "admission_no": "ADM001", "patient_name": "测试甲", "dept": "测试科室",
        "order_no": "1", "order_sub_no": "0", "repeat_indicator": 0,
        "order_class": "A", "order_code": "X001", "order_text": "15%氯化钾注射液",
        "dosage": "10ml", "dosage_units": "", "administration": "静滴", "frequency": "qd",
        "start_time": "2026-11-24 08:00:00", "stop_date_time": "",
        "enter_date_time": "2026-11-24 07:50:00", "order_status": "2", "stop_flag": "0",
        "ordering_dept": "0401", "doctor": "D001", "stop_doctor": "",
        "perform_result": "", "skin_date": "", "limit_class": "",
        "special_resistance_flag": 0, "urgent": 0, "drug_billing_attr": "",
    }
    canonical, errors = normalize_source_record("orders", record, {}, "2026-11-24")
    assert errors == [], errors
    assert canonical["patient_id"] == "P001"
    assert canonical["visit_number"] == "1"
    assert canonical["audit_date"] == "2026-11-24"

    # mr_text 头部直嵌 source_status JSON（缺 discharge 时明确 false）
    bundle = _make_bundle({
        "orders": [dict(record)],
        "progress": [{"record_name": "首次病程", "event_time": "2026-11-24 08:00", "content": "病程"}],
        "nursing": [], "discharge": [],
    })
    payload, mr_text = build_orders_progress_nursing_payload(audit_type, bundle, "2026-11-24")
    assert "【数据源完整性 source_status】" in mr_text
    assert '"discharge_present": false' in mr_text
    assert '"orders_present": true' in mr_text
    # JSON 行可被下游机器解析（与本地 payload.source_status 一致）
    marker = mr_text.index("【数据源完整性 source_status】\n") + len("【数据源完整性 source_status】\n")
    embedded = mr_text[marker:].split("\n", 1)[0]
    assert json.loads(embedded) == payload["source_status"]


def test_orders_template_registry_validation():
    from app.schemas import AuditTypeConfig
    from app.services.audit_type_registry import AuditTypeRegistry

    audit_type, config = _orders_audit_type()
    AuditTypeRegistry(config).validate_for_save(audit_type, existing_code="orders_vs_progress_nursing")
    # 强制契约：orders 源 SQL 必须含 :query_date 与 {dept_filter}
    sql = audit_type.sources["orders"].query_sql
    assert ":query_date" in sql and "{dept_filter}" in sql
    assert "ORDER_STATUS IN ('2', '3', '6')" in sql
    assert "ORDER_CLASS NOT IN ('C', 'D', 'B', 'G')" in sql


# ── 用例 10：source_status 键名与目录对齐 + payload/mr_text 完整性 ──

def test_source_status_keys_match_catalog_and_mr_text_naming():
    audit_type = SimpleNamespace(code="orders_vs_progress_nursing", name="医嘱与病程及护理质控", payload={"builder": "orders_progress_nursing"})
    bundle = _make_bundle({
        "orders": [_order(order_text="15%氯化钾注射液")],
        "progress": [{"record_name": "首次病程", "event_time": "2026-11-24 08:00",
                      "content": "过敏史：青霉素过敏"}],
        "nursing": [{"record_name": "护理记录", "event_time": "2026-11-24 09:00", "content": "Ⅰ级护理"}],
        "discharge": [],
    })
    payload, mr_text = build_orders_progress_nursing_payload(audit_type, bundle, "2026-11-24")

    # source_status 键名与目录 source_rules.required_source_groups / optional 严格一致
    source_rules = catalog.get_audit_spec("orders_vs_progress_nursing")["source_rules"]
    group_keys = {key for group in source_rules["required_source_groups"] for key in group}
    optional_keys = set(source_rules.get("optional_sources") or [])
    ss = payload["source_status"]
    for key in ("orders_present", "progress_record_present", "nursing_record_present"):
        assert key in ss, key
    catalog_prefixes = {k.replace("_present", "") for k in group_keys | optional_keys if k.endswith("_present")}
    # discharge_present 覆盖 optional_sources 中的 discharge / discharge_record 两种拼写
    assert ss["discharge_present"] is False
    assert {"orders", "progress_record", "nursing_record"} <= catalog_prefixes
    assert ss["orders_present"] is True and ss["orders_count"] == 1
    assert ss["audit_run_mode"] == "daily_increment"

    # mr_text 命名规范：payload 内不得出现 mr_txt 键
    assert "mr_txt" not in payload
    assert "mr_text" in payload and payload["mr_text"] == mr_text
    assert "过敏史摘要: 青霉素过敏" in mr_text
    assert "[有效医嘱" in mr_text and "15%氯化钾注射液" in mr_text
    assert "[病程记录]" in mr_text and "[护理记录]" in mr_text and "[出院记录]" in mr_text

    # payload_composer 注册与 compose 链路
    from app.services.payload_composer import compose
    payload2, text2 = compose(audit_type, bundle, "2026-11-24")
    assert payload2["audit_type_code"] == "orders_vs_progress_nursing"
    assert text2 == mr_text


def test_payload_compose_discharge_mode():
    """出院终末模式：discharge 记录进入 payload 且 source_status 标记。"""
    audit_type = SimpleNamespace(code="orders_vs_progress_nursing", name="医嘱与病程及护理质控", payload={"builder": "orders_progress_nursing"})
    bundle = _make_bundle({
        "orders": [_order(order_text="15%氯化钾注射液")],
        "progress": [{"record_name": "首次病程", "event_time": "2026-11-20 08:00", "content": "病程"}],
        "nursing": [],
        "discharge": [{"record_name": "出院记录", "event_time": "2026-11-24 10:00",
                       "content": "出院带药：氯化钾缓释片"}],
    })
    payload, mr_text = build_orders_progress_nursing_payload(audit_type, bundle, "2026-11-24", "discharge_final")
    assert payload["source_status"]["discharge_present"] is True
    assert payload["source_status"]["audit_run_mode"] == "discharge_final"
    assert "出院带药：氯化钾缓释片" in mr_text


def test_normalize_orders_record_handles_oracle_uppercase_aliases():
    """Oracle 未加双引号的 AS lower_alias 返回全大写列名：normalize_source_record 必须兼容，零静默丢行。"""
    from app.services.source_field_contract import normalize_source_record

    oracle_upper_row = {
        "PATIENT_ID": "P9001",
        "VISIT_NUMBER": 2,
        "ADMISSION_NO": "ZY9001",
        "PATIENT_NAME": "测试乙",
        "DEPT": "眩晕疾病科",
        "ORDER_NO": "1001",
        "ORDER_SUB_NO": "1",
        "ORDER_CLASS": "A",
        "ORDER_TEXT": "注射用头孢哌酮钠舒巴坦钠",
        "ORDER_STATUS": "2",
        "START_TIME": "2026-11-24 09:00:00",
    }
    canonical, errors = normalize_source_record("orders", oracle_upper_row, {}, "2026-11-24")
    assert errors == []
    assert canonical["patient_id"] == "P9001"
    assert canonical["visit_number"] == "2"
    assert canonical["order_text"] == "注射用头孢哌酮钠舒巴坦钠"
    assert canonical["order_class"] == "A"
    assert canonical["order_status"] == "2"


def test_audit_type_for_run_mode_daily_never_returns_none():
    """防止 _convert_for_inpatient_mode 遗漏尾部 return 导致 admission/surgery_chain 在 daily_increment 返 None。"""
    from app.services.scheduler_run_modes import audit_type_for_run_mode

    for code in (
        "admission_vs_first_progress",
        "surgery_chain",
        "discharge_vs_frontpage",
        "syssvsscbc",
    ):
        dummy = SimpleNamespace(code=code, sources={})
        converted = audit_type_for_run_mode(dummy, "daily_increment")
        assert converted is not None, f"{code} daily_increment 不得返回 None"
        assert converted.code == code


def test_scheduler_audit_runner_honors_shadow_alert_policy(monkeypatch):
    """影子试点类型配 payload.alert_policy='suppress' 时，自动调度必须透传 suppress 并关 notify_enabled。"""
    import app.services.scheduler_audit_runner as runner

    captured: list = []

    class _FakeDB:
        def add(self, obj):
            pass

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    class _FakeExec:
        def execute(self, *args, **kwargs):
            # BulkPushExecutor.execute(grouped, push_config) / PushExecutor.execute(db, grouped, push_config)
            push_cfg = args[-1]
            captured.append(push_cfg)
            return SimpleNamespace(success=0, failed=0, skipped=0, results=[])

    monkeypatch.setattr(runner, "SessionLocal", lambda: _FakeDB())
    monkeypatch.setattr(runner, "load_patient_bundles", lambda **kwargs: [])
    monkeypatch.setattr(
        runner.ConfigParser,
        "resolve_dify_target_pool",
        staticmethod(lambda cfg, at: {"base_config": {}, "targets": [], "pool_unavailable": False}),
    )
    monkeypatch.setattr(runner, "_build_executor_from_pool", lambda *a, **kw: _FakeExec())
    monkeypatch.setattr(runner, "audit_type_for_run_mode", lambda at, mode: at)

    shadow_at = SimpleNamespace(
        code="orders_vs_progress_nursing",
        payload={"builder": "orders_progress_nursing", "alert_policy": "suppress"},
        sources={},
    )
    normal_at = SimpleNamespace(
        code="jyjc_vs_bcnursing",
        payload={"builder": "lab_exam_structured_progress_nursing"},
        sources={},
    )
    push_settings = {"interval_ms": 0, "max_retry": 1, "parallel_workers": 2}

    runner.run_daily_push_for_audit_type({}, "oracle", {}, shadow_at, "2026-11-26", [], push_settings, {})
    runner.run_daily_push_for_audit_type({}, "oracle", {}, normal_at, "2026-11-26", [], push_settings, {})

    assert len(captured) == 2
    assert captured[0].alert_policy == "suppress"
    assert captured[0].notify_enabled is False
    assert captured[1].alert_policy == "default"
    assert captured[1].notify_enabled is True
