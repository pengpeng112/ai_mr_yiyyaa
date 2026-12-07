"""Dify 一致性核查工作流 × 审计类型目录 × 后端契约 三方一致性守护。

目录 app/services/qc_audit_catalog.json 是维度/高危类别/mr_type 的唯一机器源；
本测试阻止三类漂移：① 改目录未重建工作流；② 手工改 V6.yml；③ 后端常量与目录分叉。
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[1]
DIFY_SCRIPTS = ROOT / "scripts" / "dify"


def _load(name: str):
    sys.path.insert(0, str(DIFY_SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, DIFY_SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = _load("build_consistency_workflow")
verifier = _load("verify_consistency_workflow")
CATALOG = builder.load_catalog()


def test_catalog_schema_unique_and_complete():
    codes, mr_values = set(), set()
    for spec in CATALOG["audit_types"]:
        assert spec["code"] not in codes
        codes.add(spec["code"])
        for mr in [spec["mr_type"], *spec.get("mr_type_aliases", [])]:
            assert mr and mr not in mr_values, f"mr_type 重复: {mr}"
            mr_values.add(mr)
        dims = [d["code"] for d in spec["dimensions"]]
        assert dims and len(dims) == len(set(dims)), spec["code"]
        assert all(d["name"] for d in spec["dimensions"])
        assert spec["allowed_safety_categories"], spec["code"]
        assert spec["evidence_labels"]["a"] and spec["evidence_labels"]["b"]
        assert spec["lifecycle"] in {"active", "pilot", "retired"}
        for opt in spec["source_rules"]["optional_source_dims"].values():
            assert opt["dimension"] in dims


def test_catalog_dimensions_match_backend_contract():
    from app.services.result_contract_validator import EXPECTED_DIMENSIONS

    for spec in CATALOG["audit_types"]:
        if spec["code"] in EXPECTED_DIMENSIONS:
            assert [d["code"] for d in spec["dimensions"]] == EXPECTED_DIMENSIONS[spec["code"]], spec["code"]
    template = json.loads((ROOT / "config" / "config.json.template").read_text(encoding="utf-8"))
    admission = next(t for t in template["audit_types"] if t["code"] == "admission_vs_first_progress")
    spec = next(t for t in CATALOG["audit_types"] if t["code"] == "admission_vs_first_progress")
    assert [d["code"] for d in spec["dimensions"]] == admission["dimension_codes"]


def test_catalog_safety_categories_match_backend_high_gate():
    from app.services.dify_schema_parser import _HIGH_RISK_SAFETY_CATEGORIES

    for spec in CATALOG["audit_types"]:
        if spec["code"] in _HIGH_RISK_SAFETY_CATEGORIES:
            assert set(spec["allowed_safety_categories"]) == set(_HIGH_RISK_SAFETY_CATEGORIES[spec["code"]]), spec["code"]


def test_catalog_mr_type_matches_push_executor_routing():
    from app.services.push_executor import MR_TYPE_BY_AUDIT_CODE

    for spec in CATALOG["audit_types"]:
        if spec["code"] in MR_TYPE_BY_AUDIT_CODE:
            assert MR_TYPE_BY_AUDIT_CODE[spec["code"]] in [spec["mr_type"], *spec.get("mr_type_aliases", [])], spec["code"]


def test_workflow_artifact_is_compiled_from_catalog_and_sources():
    committed = yaml.safe_load(builder.OUT_YML.read_text(encoding="utf-8"))
    assert builder.build_workflow() == committed, "V6.yml 与目录/源文件不一致：请运行 scripts/dify/build_consistency_workflow.py"


def test_workflow_graph_and_catalog_coverage():
    committed = yaml.safe_load(builder.OUT_YML.read_text(encoding="utf-8"))
    assert verifier.graph_errors(committed, CATALOG) == []


@pytest.mark.skipif(shutil.which("node") is None, reason="本机无 node，跳过 JS 实跑层")
def test_workflow_js_behavior_and_backend_contract():
    committed = yaml.safe_load(builder.OUT_YML.read_text(encoding="utf-8"))
    errors, outputs = verifier.behavior_errors(committed, CATALOG)
    assert errors == []
    assert outputs, "未产出门控结果样本"
    assert verifier.contract_errors(outputs) == []
