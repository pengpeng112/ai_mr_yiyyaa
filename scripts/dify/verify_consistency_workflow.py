# -*- coding: utf-8 -*-
"""一致性核查 Dify 工作流三层离线验证（图完整性 → Node.js 实跑 JS 节点 → ai_mrzk 真实契约）。

用法：python scripts/dify/verify_consistency_workflow.py
退出码 0 = 全部通过；需要本机 node（缺失时第 2/3 层跳过并提示，不视为通过发布条件）。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_consistency_workflow as builder  # noqa: E402

REF_RE = re.compile(r"\{\{#([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)#\}\}")


def load_committed() -> dict:
    return yaml.safe_load(builder.OUT_YML.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 第 1 层：图与目录一致性

def graph_errors(wf: dict, catalog: dict) -> list[str]:
    errs: list[str] = []
    nodes_list = wf["workflow"]["graph"]["nodes"]
    edges = wf["workflow"]["graph"]["edges"]
    nodes = {}
    for n in nodes_list:
        if n["id"] in nodes:
            errs.append(f"重复节点 {n['id']}")
        nodes[n["id"]] = n
    incoming = {k: 0 for k in nodes}
    outgoing = {k: 0 for k in nodes}
    seen = set()
    for e in edges:
        if e["id"] in seen:
            errs.append(f"重复边 {e['id']}")
        seen.add(e["id"])
        if e["source"] not in nodes or e["target"] not in nodes:
            errs.append(f"悬空边 {e['id']}")
            continue
        incoming[e["target"]] += 1
        outgoing[e["source"]] += 1
    for nid, n in nodes.items():
        d, t = n["data"], n["data"]["type"]
        if t != "start" and incoming[nid] == 0:
            errs.append(f"孤立节点 {nid} {d.get('title')}")
        if t != "end" and outgoing[nid] == 0:
            errs.append(f"死端节点 {nid} {d.get('title')}")
        if t == "end":
            keys = {o["variable"] for o in d["outputs"]}
            if not {"hcjg", "aa"} <= keys:
                errs.append(f"End {nid} 未双键输出 hcjg/aa")
        if t == "llm":
            if not (d.get("retry_config") or {}).get("retry_enabled"):
                errs.append(f"LLM {nid} 未开启重试")
            if int((d["model"].get("completion_params") or {}).get("max_tokens") or 0) < 3000:
                errs.append(f"LLM {nid} 缺 max_tokens 上限")
            for pt in d["prompt_template"]:
                for ref, _ in REF_RE.findall(pt["text"]):
                    if ref not in nodes:
                        errs.append(f"LLM {nid} 提示词引用不存在节点 {ref}")
                for leftover in ("{{>", "{{PREFILTER_OUTPUT}}", "{{UPSTREAM_TEXT}}", "{{DIMENSION_"):
                    if leftover in pt["text"]:
                        errs.append(f"LLM {nid} 提示词残留模板占位 {leftover}")
        if t == "code":
            if "/*@@" in d["code"]:
                errs.append(f"Code {nid} 残留占位符")
            for v in d.get("variables") or []:
                if v["value_selector"][0] not in nodes:
                    errs.append(f"Code {nid} 变量引用不存在节点")
        if t == "if-else":
            handles = {e["sourceHandle"]: e["target"] for e in edges if e["source"] == nid}
            for c in d["cases"]:
                if c["case_id"] not in handles:
                    errs.append(f"If-else {nid} 分支 {c['case_id']} 未连线")
            if "false" not in handles:
                errs.append(f"If-else {nid} ELSE 未连线")
            if len(set(handles.values())) != len(handles):
                errs.append(f"If-else {nid} 存在多分支指向同一节点（死分支）")
    # 聚合器：修复节点必须排在主路径节点之前
    agg = nodes.get(builder.AGG_ID)
    if not agg:
        errs.append("缺统一结果聚合节点")
    else:
        titles = [nodes[v[0]]["data"]["title"] for v in agg["data"]["variables"]]
        first_final = next((i for i, tt in enumerate(titles) if "修复" not in tt), len(titles))
        if any("修复" in tt for tt in titles[first_final:]):
            errs.append("聚合器变量顺序错误：修复节点须全部排在主路径之前")
    # 目录覆盖：Start 选项 / 路由条件 = 目录 mr_type + 别名
    expected_mr = {mr for t in builder.active_types(catalog) for mr in [t["mr_type"], *t.get("mr_type_aliases", [])]}
    start = nodes[builder.START_ID]
    opts = next(v["options"] for v in start["data"]["variables"] if v["variable"] == "mr_type")
    if set(opts) != expected_mr or "" in opts:
        errs.append(f"Start mr_type 选项与目录不一致: {sorted(set(opts) ^ expected_mr)}")
    routed = {c["value"] for case in nodes[builder.ROUTER_ID]["data"]["cases"] for c in case["conditions"]}
    if routed != expected_mr:
        errs.append(f"路由条件与目录不一致: {sorted(routed ^ expected_mr)}")
    # 标准模板分支：分析提示词必须覆盖目录全部维度
    for spec in builder.active_types(catalog):
        if spec["dify"]["template"] == "standard_direct_json":
            ana = nodes[f"{spec['dify']['node_id_prefix']}02"]["data"]["prompt_template"][0]["text"]
            for d in spec["dimensions"]:
                if d["code"] not in ana:
                    errs.append(f"{spec['code']} 分析提示词未覆盖维度 {d['code']}")
    return errs


# ---------------------------------------------------------------- 第 2 层：Node.js 实跑

_HARNESS = r"""
const fs = require('fs');
const req = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = [];
for (const c of req.cases) {
  try {
    const fn = new Function(req.codes[c.node] + '; return main;')();
    out.push({ ok: true, result: fn(c.inputs).result });
  } catch (e) { out.push({ ok: false, error: String(e && e.stack || e) }); }
}
process.stdout.write(JSON.stringify(out));
"""


def run_js(wf: dict, cases: list[dict]) -> list[dict]:
    codes = {n["id"]: n["data"]["code"] for n in wf["workflow"]["graph"]["nodes"] if n["data"]["type"] == "code"}
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "req.json"
        js = Path(tmp) / "harness.js"
        req.write_text(json.dumps({"codes": codes, "cases": cases}, ensure_ascii=False), encoding="utf-8")
        js.write_text(_HARNESS, encoding="utf-8")
        proc = subprocess.run(["node", str(js), str(req)], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(proc.stdout)


def _dim(code: str, **kw) -> dict:
    base = {"dimension_code": code, "status": "pass", "severity": "low", "alert_level": "blue", "confidence": 0.9,
            "issue_summary": "未见明显矛盾", "recommendation": "无需修改", "medical_evidence": [], "nursing_evidence": [],
            "extra": {"issues": []}}
    base.update(kw)
    return base


def behavior_cases(catalog: dict) -> list[tuple[str, dict, object]]:
    """返回 (说明, case, 断言函数)。断言函数接收已解析结果 dict/str。"""
    gate = builder.GATE_ID
    pid = {"patient_id": "P001", "patient_name": "测试甲", "visit_number": "1"}
    cases: list[tuple[str, dict, object]] = []
    for spec in builder.active_types(catalog):
        if spec["dify"]["gate"] != "unified":
            continue
        first = spec["dimensions"][0]["code"]

        def check_pad(r, spec=spec):
            assert r["audit_type"]["code"] == spec["code"]
            assert [d["dimension_code"] for d in r["dimensions"]] == [d["code"] for d in spec["dimensions"]]
            d0 = r["dimensions"][0]
            assert (d0["status"], d0["closure_hours"], d0["push_strategy"], d0["outcome_bucket"]) == ("pass", 0, "review_only", "none")
            assert r["_meta"]["catalog_version"] == catalog["catalog_version"]
            assert r["dimensions"][0]["extra"]["source_labels"]["a"] == spec["evidence_labels"]["a"]
        cases.append((f"{spec['code']} 维度补齐+pass 归零+元信息", {"node": gate, "inputs": {
            "llmjson": json.dumps({"dimensions": [_dim(first)]}, ensure_ascii=False), "mr_type": spec["mr_type"], **pid}}, check_pad))
        for alias in spec.get("mr_type_aliases", []):
            cases.append((f"{spec['code']} 别名 {alias} 路由", {"node": gate, "inputs": {
                "llmjson": "{}", "mr_type": alias, **pid}}, lambda r, c=spec["code"]: r["audit_type"]["code"] == c or (_ for _ in ()).throw(AssertionError(r))))

    medium_dim = _dim("nursing_level_consistency", status="fail", severity="high", alert_level="red",
                      issue_summary="【护理级别不一致】status=warn 病程一级护理，护理记录三级护理",
                      medical_evidence=["09:00 病程：继续一级护理"], nursing_evidence=["10:00 护理：三级护理常规"],
                      extra={"issues": [{"level": "general", "high_eligible": False, "issue_mode": "contradiction",
                                         "safety_category": "non_critical", "source_a": "progress_record",
                                         "evidence_a": "09:00 病程：继续一级护理", "source_b": "nursing_record",
                                         "evidence_b": "10:00 护理：三级护理常规", "confidence": 0.9}]})

    def check_medium(r):
        d = next(x for x in r["dimensions"] if x["dimension_code"] == "nursing_level_consistency")
        assert (d["status"], d["severity"], d["alert_level"], d["closure_hours"]) == ("warn", "medium", "yellow", 72), d
        assert "status=warn" not in d["issue_summary"]
        assert r["audit_summary"]["severity"] == "medium" and "高危" not in r["audit_summary"]["overall_conclusion"]
    cases.append(("双侧证据未达红线→保留中危（防 V5 吞中危）", {"node": gate, "inputs": {
        "llmjson": json.dumps({"dimensions": [medium_dim]}, ensure_ascii=False), "mr_type": "病程与护理核查", **pid}}, check_medium))

    def check_unknown(r):
        d = r["dimensions"][0]
        assert (d["status"], d["severity"], d["alert_level"]) == ("unknown", "low", "gray") and d["confidence"] <= 0.59
    cases.append(("缺单侧证据的 high→unknown", {"node": gate, "inputs": {"llmjson": json.dumps({"dimensions": [_dim(
        "diagnosis_consistency", status="fail", severity="high", alert_level="red", confidence=0.95,
        medical_evidence=["病程：青霉素过敏"])]}, ensure_ascii=False), "mr_type": "病程与护理核查", **pid}}, check_unknown))

    def check_discharge_missing(r):
        assert all(d["status"] == "unknown" for d in r["dimensions"]), "出院记录缺失必须整体不评价"
    cases.append(("出院首程缺出院记录→整体 unknown（修 V6.0 误放行）", {"node": gate, "inputs": {"llmjson": json.dumps({
        "source_status": {"missing_sources": ["discharge_record"]},
        "dimensions": [_dim("treatment_course_completeness", status="warn", severity="medium", alert_level="yellow",
                            medical_evidence=["a"], nursing_evidence=["b"])]}, ensure_ascii=False),
        "mr_type": "出院与首次病程核查", **pid}}, check_discharge_missing))

    orders_issue = {"event_key": "allergy_penicillin", "level": "severe", "high_eligible": True, "issue_mode": "contradiction",
                    "safety_category": "allergy_medication", "source_a": "his_orders",
                    "evidence_a": "09:00 有效长嘱：注射用青霉素钠 80万U", "value_a": "青霉素钠",
                    "source_b": "progress_record", "evidence_b": "08:30 首次病程：既往青霉素过敏史", "value_b": "青霉素过敏",
                    "time_comparable": True, "order_stopped_before_note": False, "confidence": 0.96}
    orders_json = {"source_status": {"orders_present": True, "progress_record_present": True, "nursing_record_present": True, "discharge_present": False},
                   "dimensions": [
                       _dim("allergy_order_safety", status="fail", severity="high", alert_level="red", confidence=0.96,
                            issue_summary="【过敏用药冲突】登记青霉素过敏但仍执行青霉素钠", medical_evidence=[orders_issue["evidence_a"]],
                            nursing_evidence=[orders_issue["evidence_b"]], extra={"issues": [orders_issue]}),
                       _dim("medication_progress_consistency", status="warn", severity="medium", alert_level="yellow",
                            extra={"issues": [{"event_key": "allergy_penicillin", "level": "general"}]}),
                       _dim("discharge_medication_consistency", issue_summary="误判通过")]}

    def check_orders(r):
        dims = {d["dimension_code"]: d for d in r["dimensions"]}
        assert r["audit_summary"]["severity"] == "high" and dims["allergy_order_safety"]["closure_hours"] == 24
        assert dims["medication_progress_consistency"]["status"] == "pass", "跨维 event_key 去重失效"
        assert dims["discharge_medication_consistency"]["status"] == "unknown", "在院缺出院记录未判 unknown"
    cases.append(("医嘱：合格高危+跨维去重+在院出院维度 unknown", {"node": gate, "inputs": {
        "llmjson": json.dumps(orders_json, ensure_ascii=False), "mr_type": "医嘱与病程及护理核查", **pid}}, check_orders))

    cases.append(("未知 mr_type→统一门控失败关闭", {"node": gate, "inputs": {"llmjson": "{}", "mr_type": "随便写的类型", **pid}},
                  lambda r: r["error_code"] == "unsupported_mr_type" or (_ for _ in ()).throw(AssertionError(r))))
    cases.append(("模型乱码→全维度 unknown 不告警", {"node": gate, "inputs": {"llmjson": "<think>x</think> 不是JSON", "mr_type": "围手术期核查", **pid}},
                  lambda r: (r["audit_summary"]["alert_level"] == "gray" and len(r["dimensions"]) == 10) or (_ for _ in ()).throw(AssertionError(r))))

    orders_spec = next(t for t in catalog["audit_types"] if t["code"] == "orders_vs_progress_nursing")
    prefix = orders_spec["dify"]["node_id_prefix"]

    def check_prefilter(r):
        assert "作废医嘱不应出现" not in r and "0.9%氯化钠" not in r and "注射用青霉素钠" in r
        assert '"progress_record_present":true' in r and '"discharge_present":false' in r
    cases.append(("医嘱预处理：滤作废/溶媒、保留高警示、来源键标准化", {"node": f"{prefix}01", "inputs": {"mr_txt": json.dumps({
        "patient_info": {"patient_id": "P009", "allergy_history": "青霉素过敏"},
        "orders": [{"order_class": "A", "order_status": "8", "order_text": "作废医嘱不应出现"},
                   {"order_class": "A", "order_status": "2", "order_text": "0.9%氯化钠注射液(100ml)"},
                   {"order_class": "A", "order_status": "2", "repeat_indicator": 1, "order_text": "注射用青霉素钠", "high_alert": True}],
        "progress_records": [{"event_time": "08:30", "content": "既往青霉素过敏史"}],
        "nursing_records": [{"time": "10:00", "observation": "神清"}]}, ensure_ascii=False)}}, check_prefilter))
    cases.append(("JSON 校验：代码块包裹合法", {"node": f"{prefix}03", "inputs": {"llmjson": "```json\n" + json.dumps(orders_json, ensure_ascii=False) + "\n```"}},
                  lambda r: r == "符合" or (_ for _ in ()).throw(AssertionError(r))))
    cases.append(("JSON 校验：残缺 JSON 不合法", {"node": f"{prefix}03", "inputs": {"llmjson": "{ broken"}},
                  lambda r: r == "不符合" or (_ for _ in ()).throw(AssertionError(r))))
    guard = next(t for t in catalog["audit_types"] if t["code"] == "surgery_chain")["dify"]["guard_node"]
    cases.append(("文本清洗：超长截断", {"node": guard, "inputs": {"mr_txt": "甲" * 30000}},
                  lambda r: (len(r) < 13000 and "自动省略" in r) or (_ for _ in ()).throw(AssertionError(len(r)))))

    # ── V6.2 新增回归用例：第 7 类反幻觉/时序/护理同义词/原文落地/跨维去重/单次临嘱 ──
    hallu_271386 = {
        "source_status": {"orders_present": True, "progress_record_present": True, "nursing_record_present": True, "discharge_present": False},
        "dimensions": [
            _dim("medication_progress_consistency", status="fail", severity="high", alert_level="red", confidence=0.95,
                 issue_summary="【冲突点】病程写‘已停用氯化钾’，医嘱仍持续静脉滴注，存在高钾风险。",
                 medical_evidence=["2026-11-25 20:01:00 [药疗][长嘱][有效执行中] (集采)15%氯化钾注射液 1.5g qd 静脉滴注"],
                 nursing_evidence=["2026-11-25 17:39:58: 再次请泌尿外科会诊，建议转科治疗。同意转科。"],
                 extra={"issues": [{
                     "event_key": "kcl_271386", "level": "severe", "high_eligible": True, "issue_mode": "contradiction",
                     "safety_category": "high_alert_drug_conflict", "source_a": "his_orders",
                     "evidence_a": "2026-11-25 20:01:00 [药疗][长嘱][有效执行中] 15%氯化钾注射液 1.5g qd 静脉滴注",
                     "value_a": "15%氯化钾注射液 1.5g qd 静脉滴注", "source_b": "progress_record",
                     "evidence_b": "2026-11-25 17:39:58: 再次请泌尿外科会诊，建议转科治疗。同意转科。",
                     "value_b": "建议转科治疗", "time_comparable": True, "order_stopped_before_note": False, "confidence": 0.95
                 }]}),
            _dim("nursing_order_execution_consistency", status="warn", severity="medium", alert_level="yellow", confidence=0.9,
                 issue_summary="【冲突点】医嘱为Ⅱ级护理，护理记录却写‘二级护理’，名称不一致。",
                 medical_evidence=["2026-11-25 18:34:00 [护理][长嘱][有效执行中] Ⅱ级护理 频次:qd"],
                 nursing_evidence=["2026-11-25 18:55:27: 入院后给予二级护理，普通饮食。"],
                 extra={"issues": [{"event_key": "lvl2", "level": "general", "value_a": "Ⅱ级护理", "value_b": "二级护理"}]})
        ]
    }

    def check_271386(r):
        dims = {d["dimension_code"]: d for d in r["dimensions"]}
        assert dims["medication_progress_consistency"]["severity"] != "high", dims["medication_progress_consistency"]
        assert dims["medication_progress_consistency"]["status"] == "pass", dims["medication_progress_consistency"]
        assert dims["nursing_order_execution_consistency"]["status"] == "pass", "Ⅱ级护理 vs 二级护理未归为等价 pass"
        assert r["audit_summary"]["severity"] == "low", r["audit_summary"]
    cases.append(("V6.2 医嘱反幻觉复放(271386)：早于医嘱+无关句拦截+Ⅱ级/二级等价", {"node": gate, "inputs": {
        "llmjson": json.dumps(hallu_271386, ensure_ascii=False), "mr_type": "医嘱与病程及护理核查", **pid}}, check_271386))

    hallu_271415 = {
        "source_status": {"orders_present": True, "progress_record_present": True, "nursing_record_present": True, "discharge_present": False},
        "dimensions": [
            _dim("nursing_order_execution_consistency", status="fail", severity="high", alert_level="red", confidence=0.92,
                 issue_summary="【冲突点】医嘱持续Ⅰ级护理，护理记录写未执行，存在护理安全风险。",
                 medical_evidence=["2026-11-25 10:00:00 [护理][长嘱][有效执行中] Ⅰ级护理"],
                 nursing_evidence=["2026-11-25 15:00:00 术后指导及健康宣教已向患者及家属讲明，已知晓"],
                 extra={"issues": [{
                     "event_key": "care_271415", "level": "severe", "high_eligible": True, "issue_mode": "contradiction",
                     "safety_category": "life_support_or_critical_order_conflict", "source_a": "his_orders",
                     "evidence_a": "2026-11-25 10:00:00 [护理][长嘱][有效执行中] Ⅰ级护理",
                     "value_a": "Ⅰ级护理", "source_b": "nursing_record",
                     "evidence_b": "2026-11-25 15:00:00 术后指导及健康宣教已向患者及家属讲明，已知晓",
                     "value_b": "术后指导及健康宣教已向患者及家属讲明，已知晓",
                     "time_comparable": True, "order_stopped_before_note": False, "confidence": 0.92
                 }]})
        ]
    }

    def check_271415(r):
        d = next(x for x in r["dimensions"] if x["dimension_code"] == "nursing_order_execution_consistency")
        assert (d["status"], d["severity"], d["alert_level"]) == ("unknown", "low", "gray"), d
        assert "写未执行" not in d["issue_summary"], "捏造摘要未清洗"
    cases.append(("V6.2 医嘱反幻觉复放(271415)：宣教无关句+捏造未执行拦截", {"node": gate, "inputs": {
        "llmjson": json.dumps(hallu_271415, ensure_ascii=False), "mr_type": "医嘱与病程及护理核查", **pid}}, check_271415))

    real_kcl_mr = (
        "[有效医嘱]\n1. [药疗][长嘱][有效执行中] 15%氯化钾注射液 1.5g qd 静脉滴注 时间:2026-11-25 08:00:00\n"
        "[病程记录]\n- 2026-11-25 14:00:00 复查血钾5.6mmol/L，高钾血症，已停用氯化钾注射液。\n"
        "[护理记录]\n- 2026-11-25 14:30:00 患者神清。"
    )
    real_kcl_json = {
        "source_status": {"orders_present": True, "progress_record_present": True, "nursing_record_present": True, "discharge_present": False},
        "dimensions": [
            _dim("medication_progress_consistency", status="fail", severity="high", alert_level="red", confidence=0.95,
                 issue_summary="【冲突点】14:00 病程写高钾血症已停用氯化钾，但氯化钾长嘱仍有效执行中。",
                 medical_evidence=["2026-11-25 08:00:00 15%氯化钾注射液 1.5g qd 静脉滴注"],
                 nursing_evidence=["2026-11-25 14:00:00 复查血钾5.6mmol/L，高钾血症，已停用氯化钾注射液。"],
                 extra={"issues": [{
                     "event_key": "real_kcl", "level": "severe", "high_eligible": True, "issue_mode": "contradiction",
                     "safety_category": "high_alert_drug_conflict", "source_a": "his_orders",
                     "evidence_a": "2026-11-25 08:00:00 15%氯化钾注射液 1.5g qd 静脉滴注", "value_a": "15%氯化钾注射液",
                     "source_b": "progress_record",
                     "evidence_b": "2026-11-25 14:00:00 复查血钾5.6mmol/L，高钾血症，已停用氯化钾注射液。", "value_b": "已停用氯化钾",
                     "time_comparable": True, "order_stopped_before_note": False, "confidence": 0.95
                 }]})
        ]
    }
    cases.append(("V6.2 医嘱真高危保留：原文实证停用氯化钾+时间合理放行 red", {"node": gate, "inputs": {
        "llmjson": json.dumps(real_kcl_json, ensure_ascii=False), "mr_type": "医嘱与病程及护理核查",
        "mr_txt": real_kcl_mr, **pid}},
        lambda r: (r["audit_summary"]["severity"] == "high" and r["audit_summary"]["alert_level"] == "red") or (_ for _ in ()).throw(AssertionError(r["audit_summary"]))))

    fake_mr = (
        "[有效医嘱]\n1. [药疗][长嘱][有效执行中] 15%氯化钾注射液 1.5g qd 静脉滴注 时间:2026-11-25 08:00:00\n"
        "[病程记录]\n- 2026-11-25 14:00:00 患者病情平稳，继续目前补液治疗，无特殊不适。\n"
    )
    cases.append(("V6.2 原文落地核验：mr_txt 无停用原文→拦截编造高危", {"node": gate, "inputs": {
        "llmjson": json.dumps(real_kcl_json, ensure_ascii=False), "mr_type": "医嘱与病程及护理核查",
        "mr_txt": fake_mr, **pid}},
        lambda r: (r["audit_summary"]["severity"] == "low" and r["audit_summary"]["alert_level"] == "gray") or (_ for _ in ()).throw(AssertionError(r["audit_summary"]))))

    dup_fact_json = {
        "source_status": {"first_progress_record_present": True, "discharge_record_present": True},
        "dimensions": [
            _dim("diagnosis_backfill_validity", status="warn", severity="medium", alert_level="yellow", confidence=0.9,
                 issue_summary="新增糖尿病神经病变缺依据", medical_evidence=["首次病程无糖尿病神经病变"], nursing_evidence=["出院诊断新增糖尿病神经病变"],
                 extra={"issues": [{"event_key": "ek_1", "level": "general", "value_a": "无糖尿病神经病变", "value_b": "糖尿病神经病变"}]}),
            _dim("new_discharge_diagnosis_evidence", status="warn", severity="medium", alert_level="yellow", confidence=0.9,
                 issue_summary="新增糖尿病神经病变缺依据", medical_evidence=["首次病程无糖尿病神经病变"], nursing_evidence=["出院诊断新增糖尿病神经病变"],
                 extra={"issues": [{"event_key": "ek_different", "level": "general", "value_a": "无糖尿病神经病变", "value_b": "糖尿病神经病变"}]})
        ]
    }
    cases.append(("V6.2 跨维值对去重：不同 event_key 同事实仅首维报警", {"node": gate, "inputs": {
        "llmjson": json.dumps(dup_fact_json, ensure_ascii=False), "mr_type": "出院与首次病程核查", **pid}},
        lambda r: next(x for x in r["dimensions"] if x["dimension_code"] == "new_discharge_diagnosis_evidence")["status"] == "pass" or (_ for _ in ()).throw(AssertionError(r["dimensions"]))))

    cases.append(("V6.2 医嘱预处理：单次临时医嘱不标已停嘱", {"node": f"{prefix}01", "inputs": {"mr_txt": json.dumps({
        "patient_info": {"patient_id": "P010"},
        "orders": [{"order_class": "A", "order_status": "3", "repeat_indicator": 0, "order_text": "注射用头孢呋辛钠",
                    "start_time": "2026-11-25 12:00:00", "stop_time": "2026-11-25 12:00:00"}],
        "progress_records": [{"event_time": "13:00", "content": "继续观察"}]}, ensure_ascii=False)}},
        lambda r: ("单次临时医嘱" in r and "已停嘱" not in r) or (_ for _ in ()).throw(AssertionError(r))))
    return cases


def behavior_errors(wf: dict, catalog: dict) -> tuple[list[str], dict[str, dict]]:
    specs = behavior_cases(catalog)
    results = run_js(wf, [c for _, c, _ in specs])
    errs, outputs = [], {}
    for (label, case, check), res in zip(specs, results):
        if not res["ok"]:
            errs.append(f"[JS 异常] {label}: {res['error'][:300]}")
            continue
        raw = res["result"]
        try:
            parsed = json.loads(raw) if case["node"] == builder.GATE_ID else raw
            check(parsed)
            if case["node"] == builder.GATE_ID and isinstance(parsed, dict) and "dimensions" in parsed:
                outputs[label] = parsed
        except AssertionError as exc:
            errs.append(f"[断言失败] {label}: {str(exc)[:300]}")
    return errs, outputs


# ---------------------------------------------------------------- 第 3 层：ai_mrzk 真实契约

def contract_errors(outputs: dict[str, dict]) -> list[str]:
    from app.dify_pusher import parse_dify_structured_output
    from app.services.result_contract_validator import EXPECTED_DIMENSIONS, validate_result_contract
    errs = []
    for label, obj in outputs.items():
        code = obj["audit_type"]["code"]
        parsed = parse_dify_structured_output({"hcjg": json.dumps(obj, ensure_ascii=False)}, "hcjg", audit_type_code=code)
        if not parsed.get("parse_success"):
            errs.append(f"[契约] {label}: parse_success=False {parsed.get('parse_error')}")
            continue
        if code in EXPECTED_DIMENSIONS:
            ok, problems = validate_result_contract(parsed, code)
            if not ok:
                errs.append(f"[契约] {label}: {problems}")
    return errs


def main() -> int:
    catalog = builder.load_catalog()
    wf = load_committed()
    errs = []
    if builder.build_workflow() != wf:
        errs.append("产物与目录/源文件不一致（请先运行 build_consistency_workflow.py）")
    errs += graph_errors(wf, catalog)
    summary = "JS/契约层已跳过"
    if shutil.which("node"):
        b_errs, outputs = behavior_errors(wf, catalog)
        errs += b_errs
        errs += contract_errors(outputs)
        summary = f"JS 行为用例={len(behavior_cases(catalog))} 契约样本={len(outputs)}"
    else:
        print("[WARN] 未找到 node，跳过 JS 实跑与契约层（发布前必须补跑）")
    if errs:
        print("[FAIL] 工作流验证未通过：")
        for e in errs:
            print(" -", e)
        return 1
    print(f"[PASS] 工作流三层验证通过：nodes={len(wf['workflow']['graph']['nodes'])} edges={len(wf['workflow']['graph']['edges'])} {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
