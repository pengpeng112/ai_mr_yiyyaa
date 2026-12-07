"""065 WP-01 回归单测：后端 Dify V6 契约对齐、权威患者字段透传与 S7 运营止血。

覆盖任务书要求的 12 项用例：
1.  audit_type_contracts ↔ result_contract_validator.EXPECTED_DIMENSIONS ↔ 目录三方维度一致
2.  config.json.template 6 类 mr_type 全部命中 V6.yml Start 节点合法选项
3.  resolve_mr_type 对 legacy_progress_nursing 不再返回新医嘱分支 mr_type
4.  inject_authoritative_patient_inputs 在 PushExecutor / BulkPushExecutor 双路径透传
5.  parse_dify_structured_output 解析 V6 version:"2.1" 输出（hcjg 键 + pass 归零 + 降级维度）
6.  展示文本机器术语清洗，extra.high_gate 机器审计结构完整保留
7.  各维度写入目录准确的 extra.source_labels
8.  notifier 空 URL webhook 渠道静默跳过且仅 WARNING 一次
9.  scheduler 瞬时 Oracle 错误重试前重建业务连接池
10. nursing_record_adapter 异常路径游标 100% 释放（连接归调用方管理）
11. qc_audit_catalog 主值/别名解析与目录缺失降级
12. V6.1 根节点 _meta 保留为 workflow_meta，已有 source_labels 不被覆盖
"""
from __future__ import annotations

import copy
import inspect
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services import qc_audit_catalog as catalog

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


# ── 测试隔离：目录读取器 lru_cache 全局共享 ──

@pytest.fixture(autouse=True)
def _reset_catalog_cache():
    catalog.reset_catalog_cache()
    yield
    catalog.reset_catalog_cache()


def _make_db():
    """与 tests/test_parse_failed_current_slot_20261006.py 同口径的内存库。"""
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    from app.database import Base, _push_log_current_identity_index_ddl

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text(_push_log_current_identity_index_ddl("push_log", "sqlite")))
    return sessionmaker(bind=engine)()


# ── 1. 契约维度三方一致 ──

def test_contracts_dimensions_and_mr_type_match_validator_and_catalog():
    from app.services.audit_type_contracts import _SPECS
    from app.services.result_contract_validator import EXPECTED_DIMENSIONS

    for code, spec in _SPECS.items():
        if code in EXPECTED_DIMENSIONS:
            assert spec["dimensions"] == EXPECTED_DIMENSIONS[code], code
        catalog_spec = catalog.get_audit_spec(code)
        assert catalog_spec is not None, code
        assert spec["dimensions"] == catalog.dimension_codes(code), code
        assert spec["mr_type"] == catalog_spec["mr_type"], code


# ── 2. config.json.template mr_type 命中 V6 Start 选项 ──

def test_template_mr_types_in_v6_start_options():
    yaml = pytest.importorskip("yaml")

    template = json.loads(
        (ROOT / "config" / "config.json.template").read_text(encoding="utf-8")
    )
    workflow = yaml.safe_load(
        (ROOT / "prompts" / "一致性核查正式版V6.yml").read_text(encoding="utf-8")
    )
    options: set[str] = set()
    for node in workflow["workflow"]["graph"]["nodes"]:
        variables = (node.get("data") or {}).get("variables") or []
        for var in variables:
            if isinstance(var, dict) and var.get("variable") == "mr_type":
                opts = var.get("options") or []
                options.update(str(item) for item in opts if isinstance(item, str))
    assert options, "V6.yml 未找到 mr_type 下拉选项"

    audit_types = [
        item
        for item in (template.get("audit_types") or [])
        if isinstance(item.get("dify"), dict)
    ]
    # 065 WP-02：模板新增第 7 类 orders_vs_progress_nursing（安全关闭）
    assert len(audit_types) == 7
    for item in audit_types:
        mr_type = str((item["dify"].get("extra_inputs") or {}).get("mr_type") or "")
        assert mr_type, item.get("code")
        assert mr_type in options, f"{item['code']}: {mr_type} 不在 V6 Start 选项中"


# ── 3. legacy builder 不再误入新医嘱分支 ──

def test_resolve_mr_type_legacy_progress_nursing():
    from app.services.push_executor import MR_TYPE_BY_BUILDER, resolve_mr_type

    assert MR_TYPE_BY_BUILDER["legacy_progress_nursing"] == "病程与护理核查"
    legacy_audit_type = {
        "code": "",
        "name": "病程与护理一致性质控",
        "payload": {"builder": "legacy_progress_nursing"},
        "dify": {"extra_inputs": {}},
    }
    assert resolve_mr_type(legacy_audit_type) == "病程与护理核查"


# ── 4. 权威患者字段双路径透传 ──

def test_inject_authoritative_patient_inputs_unit():
    from app.services.push_executor import inject_authoritative_patient_inputs

    cfg = {"extra_inputs": {"mr_type": "病程与护理核查"}}
    merged = inject_authoritative_patient_inputs(
        cfg, patient_id="P001", patient_name="测试甲", visit_number="3",
    )
    assert merged["extra_inputs"]["mr_type"] == "病程与护理核查"
    assert merged["extra_inputs"]["patient_id"] == "P001"
    assert merged["extra_inputs"]["patient_name"] == "测试甲"
    assert merged["extra_inputs"]["visit_number"] == "3"
    # 不覆盖已有显式非空值
    explicit = inject_authoritative_patient_inputs(
        {"extra_inputs": {"patient_id": "KEEP", "mr_type": "围手术期核查"}},
        patient_id="P001", patient_name="测试甲", visit_number="3",
    )
    assert explicit["extra_inputs"]["patient_id"] == "KEEP"
    assert explicit["extra_inputs"]["mr_type"] == "围手术期核查"
    # 空白输入不写入
    empty = inject_authoritative_patient_inputs(None, patient_id="  ", patient_name="")
    assert "patient_id" not in empty["extra_inputs"]
    assert "patient_name" not in empty["extra_inputs"]
    # 入参 cfg 不被就地修改
    assert "patient_id" not in cfg["extra_inputs"]


def test_push_executor_single_record_injects_authoritative_inputs(monkeypatch):
    """PushExecutor._push_single_record 在调用 Dify 前注入权威患者标识。"""
    from app.services.push_executor import PushConfig, PushExecutor

    db = _make_db()
    captured = {}
    try:
        def fake_push_to_dify(dify_input, config, patient_id, dify_config_override=None, **kwargs):
            captured["override"] = dify_config_override
            return {"status": "success", "parsed_output": {"parse_success": False}}

        monkeypatch.setattr("app.services.push_executor.push_to_dify", fake_push_to_dify)
        monkeypatch.setattr(
            PushExecutor,
            "_build_payload_and_mr_text",
            lambda *a: (
                SimpleNamespace(group_values={"patient_id": "P001", "visit_number": "3"}),
                {"patient_info": {"patient_id": "P001", "patient_name": "测试甲", "visit_number": "3"}},
                "mr-text",
                "P001",
                "3",
                [{"患者姓名": "原始姓名"}],
            ),
        )
        monkeypatch.setattr(PushExecutor, "_get_skip_reason", lambda *a, **k: ("", ""))
        monkeypatch.setattr(PushExecutor, "_create_push_log", lambda *a, **k: MagicMock(id=1))
        monkeypatch.setattr(
            "app.services.push_idempotency.claim_execution",
            lambda *a, **k: (None, True, ""),
        )
        monkeypatch.setattr(
            "app.services.push_log_supersede.attach_success_push_log_as_current",
            lambda *a, **k: 0,
        )

        executor = PushExecutor({})
        cfg = PushConfig(trigger_type="manual", query_date="2026-11-24", audit_type_code="progress_vs_nursing")
        outcome = executor._push_single_record(db, "P001", [{}], cfg)
        assert outcome["status"] == "success"

        extra_inputs = (captured["override"] or {}).get("extra_inputs") or {}
        assert extra_inputs["patient_id"] == "P001"
        assert extra_inputs["patient_name"] == "测试甲"
        assert extra_inputs["visit_number"] == "3"
    finally:
        db.close()


def test_bulk_push_executor_injects_authoritative_inputs(monkeypatch):
    """BulkPushExecutor._push_with_empty_retry 构建单次请求时注入权威患者标识。"""
    from app.services import bulk_push_executor as bpe

    captured = {}

    def fake_push_to_dify(dify_input, config, patient_id, **kwargs):
        captured["config"] = config
        return {"status": "success", "result": {"hcjg": '{"dimensions":[]}'}, "parsed_output": {"parse_success": True}}

    monkeypatch.setattr(bpe, "push_to_dify", fake_push_to_dify)
    executor = bpe.BulkPushExecutor(
        {"base_url": "http://dify.local/v1", "api_key": "k1", "workflow_output_key": "hcjg"}
    )
    result = executor._push_with_empty_retry(
        "text", "P001", audit_type=None, patient_name="测试甲", visit_number="3",
    )
    assert result["status"] == "success"
    extra_inputs = captured["config"].get("extra_inputs") or {}
    assert extra_inputs["patient_id"] == "P001"
    assert extra_inputs["patient_name"] == "测试甲"
    assert extra_inputs["visit_number"] == "3"


# ── 5/7/12. V6 version:"2.1" 输出解析 ──

def _v6_dimension(code: str, **overrides) -> dict:
    base = {
        "dimension_code": code,
        "status": "pass",
        "severity": "low",
        "alert_level": "blue",
        "confidence": 0.9,
        "issue_summary": "未见明显矛盾",
        "recommendation": "无需修改",
        "medical_evidence": [],
        "nursing_evidence": [],
        "closure_hours": 0,
        "push_strategy": "review_only",
        "outcome_bucket": "none",
        "extra": {"issues": [], "source_labels": {"a": "病程记录", "b": "护理记录"}},
    }
    base.update(overrides)
    return base


def _v6_output(code: str, dimensions: list[dict], severity: str = "low") -> dict:
    return {
        "version": "2.1",
        "audit_type": {"code": code, "name": "", "dimensions": []},
        "patient_summary": {
            "patient_id": "P001", "patient_name": "测试甲",
            "visit_number": "3", "dept": "测试科室", "query_date": "2026-11-24",
        },
        "audit_summary": {
            "has_inconsistency": severity != "low",
            "severity": severity,
            "risk_score": 60 if severity == "medium" else 0,
            "overall_conclusion": "整体一致。",
            "focus_items": [],
            "reasoning_brief": "整体一致。",
        },
        "dimensions": dimensions,
        "_meta": {
            "workflow_version": "6.1.0",
            "catalog_version": catalog.catalog_version(),
            "catalog_digest": "deadbeef",
            "gate_version": "formal_high_gate_v3",
            "audit_type_code": code,
        },
    }


_PROGRESS_DIM_CODES = [
    "diagnosis_consistency",
    "nursing_level_consistency",
    "vital_sign_consistency",
    "condition_consistency",
    "treatment_measure_consistency",
    "timeline_consistency",
]


def test_parse_v6_version_2_1_output_pass_and_downgrade_dims():
    from app.dify_pusher import parse_dify_structured_output

    dimensions = [_v6_dimension(code) for code in _PROGRESS_DIM_CODES]
    # 中危降级维度：warn/medium/yellow + 闭环 72 + 双侧证据
    dimensions[1] = _v6_dimension(
        "nursing_level_consistency",
        status="warn", severity="medium", alert_level="yellow",
        closure_hours=72, push_strategy="batch", outcome_bucket="secondary",
        issue_summary="【护理级别不一致】病程一级护理，护理记录三级护理",
        medical_evidence=["09:00 病程：继续一级护理"],
        nursing_evidence=["10:00 护理：三级护理常规"],
    )
    payload = json.dumps(_v6_output("progress_vs_nursing", dimensions, severity="medium"), ensure_ascii=False)

    parsed = parse_dify_structured_output({"hcjg": payload}, "hcjg", audit_type_code="progress_vs_nursing")
    assert parsed["parse_success"] is True
    assert parsed["contract_valid"] is True
    assert parsed["version"] == "2.1"
    by_code = {dim["dimension_code"]: dim for dim in parsed["dimensions"]}
    assert by_code["diagnosis_consistency"]["closure_hours"] == 0
    assert by_code["diagnosis_consistency"]["push_strategy"] == "review_only"
    assert by_code["diagnosis_consistency"]["outcome_bucket"] == "none"
    assert (by_code["nursing_level_consistency"]["status"],
            by_code["nursing_level_consistency"]["severity"],
            by_code["nursing_level_consistency"]["alert_level"]) == ("warn", "medium", "yellow")
    assert by_code["nursing_level_consistency"]["closure_hours"] == 72


def test_workflow_meta_preserved_and_existing_source_labels_untouched():
    from app.dify_pusher import parse_dify_structured_output

    dimensions = [_v6_dimension(code) for code in _PROGRESS_DIM_CODES]
    dimensions[2]["extra"]["source_labels"] = {"a": "自定义来源A", "b": "自定义来源B"}
    obj = _v6_output("progress_vs_nursing", dimensions)
    payload = json.dumps(obj, ensure_ascii=False)

    parsed = parse_dify_structured_output({"hcjg": payload}, "hcjg", audit_type_code="progress_vs_nursing")
    assert parsed.get("workflow_meta") == obj["_meta"], "V6.1 根节点 _meta 必须原样保留"
    by_code = {dim["dimension_code"]: dim for dim in parsed["dimensions"]}
    # 门控已写入的 source_labels 原样保留，不得被目录标签覆盖
    assert by_code["vital_sign_consistency"]["extra"]["source_labels"] == {"a": "自定义来源A", "b": "自定义来源B"}
    # 未携带 source_labels 的维度按目录补齐
    assert by_code["diagnosis_consistency"]["extra"]["source_labels"] == {"a": "病程记录", "b": "护理记录"}


# ── 6. 展示文本清洗 ──

def test_display_machine_terms_sanitized_and_high_gate_preserved():
    from app.dify_pusher import parse_dify_structured_output

    high_gate = {"eligible": False, "reason": "evidence_insufficient"}
    dimensions = [_v6_dimension(code) for code in _PROGRESS_DIM_CODES]
    dimensions[0].update(
        issue_summary="【诊断不一致】status=warn high_eligible safety_category 病程诊断与出院诊断不符",
        recommendation="push_strategy 建议复核诊断记录 outcome_bucket",
    )
    dimensions[0]["extra"]["high_gate"] = copy.deepcopy(high_gate)
    dimensions[0]["extra"]["issues"] = [{"event_key": "k1", "level": "general"}]

    obj = _v6_output("progress_vs_nursing", dimensions)
    obj["audit_summary"]["overall_conclusion"] = "alert_level=red 结论文本 dimension_code 混入机器词"
    payload = json.dumps(obj, ensure_ascii=False)

    parsed = parse_dify_structured_output({"hcjg": payload}, "hcjg", audit_type_code="progress_vs_nursing")
    d0 = parsed["dimensions"][0]
    assert "status=warn" not in d0["issue_summary"]
    assert "high_eligible" not in d0["issue_summary"]
    assert "safety_category" not in d0["issue_summary"]
    assert "push_strategy" not in d0["recommendation"]
    assert "outcome_bucket" not in d0["recommendation"]
    assert "病程诊断与出院诊断不符" in d0["issue_summary"], "机器词剥离不得误伤业务内容"
    assert parsed["overall_conclusion"].startswith("结论文本"), "alert_level=red 与 dimension_code 应被剥离"
    # 机器审计结构完整保留
    assert d0["extra"]["high_gate"] == high_gate
    assert d0["extra"]["issues"] == [{"event_key": "k1", "level": "general"}]


# ── 7. source_labels 按目录补齐 ──

def test_source_labels_from_catalog_for_each_audit_type():
    from app.dify_pusher import parse_dify_structured_output
    from app.services.result_contract_validator import EXPECTED_DIMENSIONS

    expectations = {
        "progress_vs_nursing": ("病程记录", "护理记录"),
        "orders_vs_progress_nursing": ("HIS 有效医嘱", "病程 / 护理 / 过敏史"),
        "discharge_vs_frontpage": ("首次病程记录", "出院记录"),
    }
    for code, (label_a, label_b) in expectations.items():
        dim_codes = EXPECTED_DIMENSIONS.get(code) or catalog.dimension_codes(code)
        dims = [
            _v6_dimension(dim, extra={"issues": []})
            for dim in dim_codes
        ]
        for dim in dims:
            dim.pop("source_labels", None)
        payload = json.dumps(_v6_output(code, dims), ensure_ascii=False)
        parsed = parse_dify_structured_output({"hcjg": payload}, "hcjg", audit_type_code=code)
        assert parsed["parse_success"] is True, code
        for dim in parsed["dimensions"]:
            assert dim["extra"]["source_labels"] == {"a": label_a, "b": label_b}, (code, dim["dimension_code"])


# ── 8. notifier 空 URL 止血 ──

def test_notifier_skips_unconfigured_webhook_url_once(monkeypatch, caplog):
    import logging

    from app import notifier

    logs = []
    monkeypatch.setattr(notifier, "_log_notify", lambda *args: logs.append(args))
    notifier._WARNED_UNCONFIGURED_CHANNELS.clear()
    try:
        notify_config = {
            "channels": [
                {"enabled": True, "type": "webhook", "config": {"url": ""}},
                {"enabled": True, "type": "webhook", "config": {"url": "   "}},
            ]
        }
        with caplog.at_level(logging.WARNING, logger=notifier.logger.name):
            notifier.send_notification("P001", {"severity": "low", "result": {}}, notify_config)
            # 第二轮触发不再重复警告
            notifier.send_notification("P002", {"severity": "low", "result": {}}, notify_config)

        assert logs == [], "空 URL 渠道不得写任何 NotifyLog"
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "未配置回调 URL" in warnings[0].getMessage()
    finally:
        notifier._WARNED_UNCONFIGURED_CHANNELS.clear()


def test_notifier_still_sends_and_logs_when_url_configured(monkeypatch):
    """合法 URL 渠道发送与既有失败处理行为 100% 不受影响。"""
    from app import notifier

    class DummyChannel:
        def __init__(self):
            self.calls = 0

        def send(self, patient_id, result, config, build_content):
            self.calls += 1

    dummy = DummyChannel()
    logs = []
    monkeypatch.setattr(notifier, "CHANNEL_REGISTRY", {"webhook": dummy})
    monkeypatch.setattr(notifier, "_log_notify", lambda *args: logs.append(args))
    notifier._WARNED_UNCONFIGURED_CHANNELS.clear()
    try:
        notifier.send_notification(
            "P001", {"severity": "low", "result": {}},
            {"channels": [{"enabled": True, "type": "webhook", "config": {"url": "http://127.0.0.1:9/hook"}}]},
        )
        assert dummy.calls == 1
        assert [item[2] for item in logs] == ["sent"]
    finally:
        notifier._WARNED_UNCONFIGURED_CHANNELS.clear()


# ── 9. scheduler 瞬时错误重试前重建连接池 ──

def test_scheduler_rebuilds_oracle_pool_before_transient_retry(monkeypatch):
    from app import scheduler

    calls = []
    monkeypatch.setattr("app.oracle_client.reset_oracle_pool", lambda: calls.append(1))

    scheduler._rebuild_oracle_pool_before_retry("progress_vs_nursing")
    assert calls == [1]

    # 池重建失败不阻断重试
    def boom():
        raise RuntimeError("pool rebuild failed")

    monkeypatch.setattr("app.oracle_client.reset_oracle_pool", boom)
    scheduler._rebuild_oracle_pool_before_retry("progress_vs_nursing")  # 不抛异常

    # 两处瞬时错误重试分支（并发 _run_one + 串行循环）均已接线
    source = inspect.getsource(scheduler._daily_push_job_v2_unlocked)
    assert source.count("_rebuild_oracle_pool_before_retry(audit_type.code)") == 2


# ── 10. nursing adapter 异常路径资源释放 ──

class _FakeCursor:
    def __init__(self, execute_error: Exception | None = None):
        self.execute_error = execute_error
        self.close_calls = 0

    def execute(self, sql, params=None):
        if self.execute_error is not None:
            raise self.execute_error

    def fetchall(self):
        return []

    @property
    def description(self):
        return []

    def close(self):
        self.close_calls += 1


class _FakeConn:
    def __init__(self, cursor: _FakeCursor):
        self._cursor = cursor
        self.close_calls = 0

    def cursor(self):
        return self._cursor

    def close(self):
        self.close_calls += 1


def test_nursing_adapter_closes_cursor_on_database_error():
    from app.services import nursing_record_adapter as adapter

    cursor = _FakeCursor(execute_error=RuntimeError("ORA-12609: TNS Send timeout"))
    conn = _FakeConn(cursor)
    with pytest.raises(RuntimeError):
        adapter.fetch_nursing_records_v2(conn, "P001_1", "2026-01-01", "2026-01-31")
    assert cursor.close_calls == 1, "异常路径游标必须 100% 关闭"
    # 连接生命周期归调用方管理（dual_source_loader finally 归还池），adapter 不越权关闭
    assert conn.close_calls == 0

    batch_cursor = _FakeCursor(execute_error=RuntimeError("ORA-24459: pool exhausted"))
    batch_conn = _FakeConn(batch_cursor)
    with pytest.raises(RuntimeError):
        adapter.fetch_nursing_records_v2_batch(batch_conn, [("P001", "1")], "2026-01-01", "2026-01-31")
    assert batch_cursor.close_calls == 1
    assert batch_conn.close_calls == 0


# ── 11. 目录读取器：主值/别名解析与降级 ──

def test_catalog_resolve_code_by_mr_type_main_and_alias():
    assert catalog.resolve_code_by_mr_type("出院与首次病程核查") == "discharge_vs_frontpage"
    assert catalog.resolve_code_by_mr_type("出院与病案首页核查") == "discharge_vs_frontpage"
    assert catalog.resolve_code_by_mr_type("首页手术与首次病程") == "syssvsscbc"
    assert catalog.resolve_code_by_mr_type("首页手术诊断与首次病程核查") == "syssvsscbc"
    assert catalog.resolve_code_by_mr_type("医嘱与病程及护理核查") == "orders_vs_progress_nursing"
    assert catalog.resolve_code_by_mr_type("不存在的类型") == ""
    assert catalog.resolve_code_by_mr_type("") == ""

    spec = catalog.get_audit_spec("discharge_vs_frontpage")
    assert spec["mr_type"] == "出院与首次病程核查"
    assert "出院与病案首页核查" in spec["mr_type_aliases"]
    assert catalog.dimension_codes("unknown_code") == []
    assert catalog.evidence_labels("unknown_code") == (
        "病历 / 医嘱摘录", "佐证材料（护理 / 检验 / 手术）",
    )


def test_catalog_missing_or_corrupt_file_returns_empty(monkeypatch, tmp_path):
    missing_path = tmp_path / "nonexistent.json"
    monkeypatch.setattr(catalog, "Path", lambda *_: missing_path)
    assert catalog.load_catalog().get("audit_types") == []
    assert catalog.catalog_version() == ""
    assert catalog.get_audit_spec("progress_vs_nursing") is None
    assert catalog.resolve_code_by_mr_type("病程与护理核查") == ""

    corrupt_path = tmp_path / "corrupt.json"
    corrupt_path.write_text("{ broken json", encoding="utf-8")
    monkeypatch.setattr(catalog, "Path", lambda *_: corrupt_path)
    assert catalog.load_catalog().get("audit_types") == []
    assert catalog.evidence_labels("progress_vs_nursing") == (
        "病历 / 医嘱摘录", "佐证材料（护理 / 检验 / 手术）",
    )
