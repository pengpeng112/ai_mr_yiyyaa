"""066R 全系统 QA 整改回归单测（2026-11-27）。

覆盖：
1. M-P1-1：6 类非 legacy 质控维度证据列为 [] 时，extract_dimension_evidence 及 4 处路由
   （patient_qc / mobile_timeliness / logs / qc_feedback）自动从 extra_json 恢复双侧证据；
2. M-P1-2：admission_vs_first_progress 在 V6.2 中 convert_max_tokens>=6000 且接入 JSON 校验与修复闭环；
3. M-P1-3：discharge_final 调度并发默认上限 2、超时下限 240s、关闭超时二次重试放大，
   daily_increment 保持全速与既有重试行为不变；
4. M-P0-1：第 7 类 orders_payload_builder 单次临时医嘱（start==stop）标 [单次临时医嘱] 而非 [已停嘱]；
5. WP03-P3：D8_ONLY_LOCK_HINT 长度 < 240 字符，不被 public_error_message 掩码。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import requests
import yaml

from app.routers.qc_feedback import _build_dimension_items
from app.routers.timeliness import D8_ONLY_LOCK_HINT
from app.services.audit_result_mapper import extract_dimension_evidence, map_dimension_row
from app.services.bulk_push_executor import BulkPushExecutor
from app.services.orders_payload_builder import _format_order_line
from app.services.push_parallelism import (
    DEFAULT_DISCHARGE_MAX_WORKERS,
    effective_scheduler_parallel_workers,
)
from app.services.scheduler_audit_runner import _apply_run_mode_timeout_floor


# ── 1. M-P1-1：6 类非 legacy 证据展示恢复 ──

def test_extract_dimension_evidence_recovers_non_legacy_extra_json():
    dim_input = {
        "dimension_code": "medication_progress_consistency",
        "dimension_name": "重点用药医嘱与病程计划",
        "status": "warn",
        "severity": "medium",
        "medical_evidence": ["2026-11-26 08:00 15%氯化钾注射液 1.5g qd"],
        "nursing_evidence": ["2026-11-26 14:00 病程：血钾正常，调整补钾方案"],
        "extra": {
            "issues": [
                {
                    "evidence_a": "医嘱侧 issue 证据",
                    "evidence_b": "病程侧 issue 证据",
                }
            ]
        },
    }
    row, extra_json = map_dimension_row(dim_input, "orders_vs_progress_nursing")
    # 写入保持原非 legacy 隔离契约（列仍为 []，证据存于 extra_json）
    assert row["medical_evidence_json"] == "[]"
    assert row["nursing_evidence_json"] == "[]"

    # 读路径统一恢复双侧证据
    med, nur = extract_dimension_evidence(
        row["medical_evidence_json"],
        row["nursing_evidence_json"],
        extra_json,
    )
    assert med == ["2026-11-26 08:00 15%氯化钾注射液 1.5g qd"]
    assert nur == ["2026-11-26 14:00 病程：血钾正常，调整补钾方案"]

    # qc_feedback 维度构建同步生效
    fake_orm = SimpleNamespace(
        dimension="重点用药医嘱与病程计划",
        dimension_code="medication_progress_consistency",
        status="warn",
        severity="medium",
        confidence=0.9,
        medical_content="",
        nursing_content="",
        explanation="示例冲突",
        issue_summary="示例冲突",
        recommendation="核对医嘱",
        alert_level="yellow",
        closure_hours=48,
        push_strategy="batch",
        outcome_bucket="secondary",
        medical_evidence_json=row["medical_evidence_json"],
        nursing_evidence_json=row["nursing_evidence_json"],
        extra_json=extra_json,
    )
    items = _build_dimension_items([fake_orm])
    assert items[0].medical_evidence == ["2026-11-26 08:00 15%氯化钾注射液 1.5g qd"]
    assert items[0].nursing_evidence == ["2026-11-26 14:00 病程：血钾正常，调整补钾方案"]


def test_extract_dimension_evidence_falls_back_to_issues_when_legacy_missing():
    extra = json.dumps(
        {
            "issues": [
                {"evidence_a": "出院带药 A", "evidence_b": "出院记录 B"},
            ]
        },
        ensure_ascii=False,
    )
    med, nur = extract_dimension_evidence("[]", "[]", extra)
    assert med == ["出院带药 A"]
    assert nur == ["出院记录 B"]


# ── 2. M-P1-2：admission_vs_first_progress V6.2 防截断与修复闭环 ──

def test_v62_admission_convert_max_tokens_and_repair_loop():
    root = Path(__file__).resolve().parents[1]
    wf = yaml.safe_load((root / "prompts" / "一致性核查正式版V6.yml").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in wf["workflow"]["graph"]["nodes"]}
    convert_node = nodes["17813464293260"]
    max_tokens = convert_node["data"]["model"]["completion_params"]["max_tokens"]
    assert max_tokens >= 6000
    # 接入了 JSON 校验、条件分支、轻量修复与独立聚合节点
    for nid in ("1784000000241", "1784000000242", "1784000000243", "1784000000244"):
        assert nid in nodes
    # 统一门控已接收 mr_txt 原文输入
    gate_vars = {v["variable"]: v["value_selector"] for v in nodes["1784000000902"]["data"]["variables"]}
    assert gate_vars.get("mr_txt") == ["1774272663767", "mr_txt"]


# ── 3. M-P1-3：discharge_final 控并发 + 超时下限 240s + 禁雪崩重试 ──

def test_scheduler_parallelism_caps_discharge_final_only():
    daily_w, daily_reason = effective_scheduler_parallel_workers(6, "oracle", "daily_increment")
    assert daily_w == 6
    assert daily_reason == ""

    dis_w, dis_reason = effective_scheduler_parallel_workers(6, "oracle", "discharge_final")
    assert dis_w == DEFAULT_DISCHARGE_MAX_WORKERS == 2
    assert "discharge_final" in dis_reason

    custom_w, _ = effective_scheduler_parallel_workers(
        6, "oracle", "discharge_final", discharge_max_workers=3
    )
    assert custom_w == 3


def test_discharge_timeout_floor_applied_only_for_discharge_final():
    pool = {
        "base_config": {"base_url": "http://127.0.0.1/v1", "timeout_seconds": 180},
        "targets": [
            {"name": "v6-node-1", "timeout_seconds": 180},
            {"name": "v6-node-2", "timeout_seconds": 300},
        ],
    }
    daily = _apply_run_mode_timeout_floor(pool, "daily_increment", {})
    assert daily["base_config"]["timeout_seconds"] == 180
    assert daily["targets"][0]["timeout_seconds"] == 180

    dis = _apply_run_mode_timeout_floor(pool, "discharge_final", {})
    assert dis["base_config"]["timeout_seconds"] == 240
    assert dis["targets"][0]["timeout_seconds"] == 240
    assert dis["targets"][1]["timeout_seconds"] == 300


def test_bulk_push_executor_respects_timeout_retry_disabled(monkeypatch):
    calls = {"n": 0}

    def fake_push(*_args, **_kwargs):
        calls["n"] += 1
        raise requests.exceptions.Timeout("synthetic 240s timeout")

    monkeypatch.setattr("app.services.bulk_push_executor.push_to_dify", fake_push)
    monkeypatch.setattr("app.services.bulk_push_executor.time.sleep", lambda _s: None)

    executor = BulkPushExecutor(
        {"base_url": "http://dify.invalid/v1", "api_key": "test", "name": "t1"},
        empty_retry_max=0,
        timeout_retry_enabled=False,
    )
    res = executor._push_with_empty_retry("synthetic-mr", "SYN-DIS-1")
    assert res["status"] == "failed"
    assert calls["n"] == 1


# ── 4. M-P0-1：单次临时医嘱格式化 ──

def test_orders_format_line_distinguishes_temp_single_shot_vs_stopped_long():
    temp_line = _format_order_line(
        1,
        {
            "category": "药疗",
            "repeat_indicator": "0",
            "executing": False,
            "order_text": "注射用头孢呋辛钠",
            "start_time": "2026-11-25 12:00:00",
            "stop_time": "2026-11-25 12:00:00",
        },
    )
    assert "[单次临时医嘱]" in temp_line
    assert "[已停嘱]" not in temp_line
    assert "2026-11-25 12:00:00~2026-11-25 12:00:00" not in temp_line

    long_stopped = _format_order_line(
        2,
        {
            "category": "药疗",
            "repeat_indicator": "1",
            "executing": False,
            "order_text": "15%氯化钾注射液",
            "start_time": "2026-11-24 08:00:00",
            "stop_time": "2026-11-25 09:00:00",
        },
    )
    assert "[长嘱][已停嘱]" in long_stopped
    assert "2026-11-24 08:00:00~2026-11-25 09:00:00" in long_stopped


# ── 5. WP03-P3：D8_ONLY_LOCK_HINT 不被 public_error_message 长度截断掩码 ──

def test_d8_hint_under_public_error_length_cap():
    assert len(D8_ONLY_LOCK_HINT) < 240
    assert "CHIEF_FIRST_ROUND" in D8_ONLY_LOCK_HINT
    assert "JH04.02.008" in D8_ONLY_LOCK_HINT
    assert "LOCK_EMR" in D8_ONLY_LOCK_HINT
