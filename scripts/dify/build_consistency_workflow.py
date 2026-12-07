# -*- coding: utf-8 -*-
"""一致性核查 Dify 工作流构建脚本（目录驱动 + 源文件编译）。

唯一机器源：
- 审计类型目录：app/services/qc_audit_catalog.json（维度/高危类别/闭环时限/来源规则/mr_type 别名）
- 提示词与代码源文件：prompts/dify/consistency/{prompts,code,shared}/
- 结构基线（只取 app 元信息、Start/路由节点坐标）：prompts/一致性核查正式版V5.yml

产物：prompts/一致性核查正式版V6.yml（编译产物，禁止在 Dify 界面或手工直接修改）。

用法：
  python scripts/dify/build_consistency_workflow.py           # 构建并写出产物
  python scripts/dify/build_consistency_workflow.py --check   # 只比对，产物与源文件不一致则退出 1
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / "app" / "services" / "qc_audit_catalog.json"
SRC_DIR = ROOT / "prompts" / "dify" / "consistency"
BASE_YML = ROOT / "prompts" / "一致性核查正式版V5.yml"
OUT_YML = ROOT / "prompts" / "一致性核查正式版V6.yml"

WORKFLOW_VERSION = "6.2.0"
START_ID = "1774272663767"
ROUTER_ID = "1777257269263"
UNSUPPORTED_ID = "1782000000001"
UNSUPPORTED_END_ID = "1782000000002"
AGG_ID = "1784000000901"
GATE_ID = "1784000000902"
MAIN_END_ID = "1784000000903"
ADMISSION_END_ID = "1781275105852"
JSON_OK_CASE = "json-ok"
MODEL_NAME = "Qwen3-30B-A3B-Instruct-2507"
MODEL_PROVIDER = "langgenius/openai_api_compatible/openai_api_compatible"
RETRY_CFG = {"max_retries": 2, "retry_enabled": True, "retry_interval": 1000}

# 存量分支沿用 V5 节点 ID 与路由 case_id（case_id 从基线路由按 mr_type 反查，保证历史调试记录可对照）。
LEGACY_IFELSE_OK_CASES = {"1775693586085": "99b2674b-bb83-4c03-9099-f04d65f34279",
                          "17772577272590": "99b2674b-bb83-4c03-9099-f04d65f34279"}
LEGACY_PROMPT_FILES = {
    "progress_vs_nursing": ("1774272666540", "1775126032397"),
    "jyjc_vs_bcnursing": ("17772575738480", "17772577181010"),
    "syssvsscbc": ("17774489115730", "1777450747162"),
    "surgery_chain": ("1781275566701", "1781275664826"),
    "admission_vs_first_progress": ("1781274793096", "17813464293260"),
    "discharge_vs_frontpage": ("1781275846865", "1781275923779"),
}
LEGACY_FILTER_CODE = {
    "progress_vs_nursing": ("1775658507784", "progress_vs_nursing_filter.js"),
    "jyjc_vs_bcnursing": ("17772572521890", "jyjc_vs_bcnursing_filter.js"),
}
INCLUDE_RE = re.compile(r"\{\{>\s*([A-Za-z0-9_]+)\s*\}\}")
CODE_PLACEHOLDER_RE = re.compile(r"/\*@@([A-Z_]+)@@\*/(?:null|''|\[\]|\d+)")


# ---------------------------------------------------------------- 目录与源文件

def load_catalog() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def catalog_digest(catalog: dict) -> str:
    canonical = json.dumps(catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def active_types(catalog: dict) -> list[dict]:
    return [t for t in catalog["audit_types"] if t.get("lifecycle") in ("active", "pilot")]


def read_src(rel: str) -> str:
    return (SRC_DIR / rel).read_text(encoding="utf-8").rstrip("\n")


def resolve_includes(text: str) -> str:
    def repl(match: re.Match) -> str:
        return read_src(f"shared/{match.group(1)}.md")
    return INCLUDE_RE.sub(repl, text)


def render_code(rel: str, values: dict) -> str:
    code = read_src(rel)

    def repl(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            raise KeyError(f"{rel} 缺少占位符取值: {key}")
        return json.dumps(values[key], ensure_ascii=False)
    rendered = CODE_PLACEHOLDER_RE.sub(repl, code)
    if "/*@@" in rendered:
        raise ValueError(f"{rel} 仍有未替换的占位符")
    return rendered


def legacy_prompt(code: str, which: int) -> str:
    stage = "analysis" if which == 0 else "convert"
    return resolve_includes(read_src(f"prompts/{code}.{stage}.md"))


def repair_prompt(spec: dict, upstream_id: str) -> str:
    dify = spec["dify"]
    text = read_src("prompts/_json_repair.template.md")
    dims = "、".join(f"`{d['code']}`（{d['name']}）" for d in spec["dimensions"])
    cats = "、".join(f"`{c}`" for c in spec["allowed_safety_categories"])
    text = (text.replace("{{UPSTREAM_TEXT}}", f"{{{{#{upstream_id}.text#}}}}")
                .replace("{{DIMENSION_COUNT}}", str(len(spec["dimensions"])))
                .replace("{{DIMENSION_LIST}}", dims)
                .replace("{{SAFETY_CATEGORIES}}", cats)
                .replace("{{SOURCE_A}}", dify["evidence_source_a"])
                .replace("{{SOURCE_B}}", dify["evidence_source_b"]))
    return resolve_includes(text)


def gate_catalog(catalog: dict) -> dict:
    types, index = {}, {}
    for spec in active_types(catalog):
        if spec["dify"].get("gate") != "unified":
            continue
        types[spec["code"]] = {
            "name": spec["name"],
            "dimensions": spec["dimensions"],
            "allowed_safety_categories": spec["allowed_safety_categories"],
            "medium_closure_hours": spec["medium_closure_hours"],
            "evidence_labels": spec["evidence_labels"],
            "source_rules": spec["source_rules"],
        }
        for mr in [spec["mr_type"], *spec.get("mr_type_aliases", [])]:
            index[mr] = spec["code"]
    return {"global": catalog["global"], "types": types, "mr_type_index": index}


# ---------------------------------------------------------------- 节点工厂

def _pos(node: dict, x: float, y: float) -> dict:
    node.update({"position": {"x": x, "y": y}, "positionAbsolute": {"x": x, "y": y},
                 "selected": False, "sourcePosition": "right", "targetPosition": "left",
                 "type": "custom", "width": 242})
    return node


def code_node(nid: str, title: str, code: str, variables: list[tuple[str, list[str]]], x: float, y: float) -> dict:
    return _pos({"id": nid, "height": 54, "data": {
        "code": code, "code_language": "javascript", "desc": "",
        "outputs": {"result": {"children": None, "type": "string"}},
        "selected": False, "title": title, "type": "code",
        "variables": [{"value_selector": sel, "value_type": "string", "variable": var} for var, sel in variables],
    }}, x, y)


def llm_node(nid: str, title: str, prompt: str, context: list[str], temperature: float, max_tokens: int,
             x: float, y: float) -> dict:
    return _pos({"id": nid, "height": 88, "data": {
        "context": {"enabled": True, "variable_selector": list(context)},
        "desc": "",
        "model": {"completion_params": {"temperature": temperature, "max_tokens": max_tokens},
                  "mode": "chat", "name": MODEL_NAME, "provider": MODEL_PROVIDER},
        "prompt_template": [{"id": f"sys-{nid}", "role": "system", "text": prompt}],
        "retry_config": copy.deepcopy(RETRY_CFG),
        "selected": False, "title": title, "type": "llm", "vision": {"enabled": False},
    }}, x, y)


def ifelse_node(nid: str, title: str, checker_id: str, case_id: str, x: float, y: float) -> dict:
    return _pos({"id": nid, "height": 124, "data": {
        "cases": [{"case_id": case_id, "id": case_id, "logical_operator": "and", "conditions": [{
            "comparison_operator": "is", "id": f"cond-{nid}", "value": "符合", "varType": "string",
            "variable_selector": [checker_id, "result"]}]}],
        "desc": "", "selected": False, "title": title, "type": "if-else",
    }}, x, y)


def end_node(nid: str, title: str, upstream_id: str, x: float, y: float) -> dict:
    return _pos({"id": nid, "height": 114, "data": {
        "desc": "", "selected": False, "title": title, "type": "end",
        "outputs": [{"value_selector": [upstream_id, "result"], "value_type": "string", "variable": "hcjg"},
                    {"value_selector": [upstream_id, "result"], "value_type": "string", "variable": "aa"}],
    }}, x, y)


def aggregator_node(nid: str, variables: list[list[str]], x: float, y: float) -> dict:
    return _pos({"id": nid, "height": 160, "data": {
        "desc": "", "output_type": "string", "selected": False, "title": "统一结果聚合",
        "type": "variable-aggregator", "variables": variables,
        "advanced_settings": {"group_enabled": False, "groups": []},
    }}, x, y)


def edge(src: str, tgt: str, nodes: dict, handle: str = "source") -> dict:
    return {"data": {"isInIteration": False, "isInLoop": False,
                     "sourceType": nodes[src]["data"]["type"], "targetType": nodes[tgt]["data"]["type"]},
            "id": f"{src}-{handle}-{tgt}-target", "source": src, "sourceHandle": handle,
            "target": tgt, "targetHandle": "target", "type": "custom", "zIndex": 0}


# ---------------------------------------------------------------- 构建主流程

def build_workflow() -> dict:
    catalog = load_catalog()
    digest = catalog_digest(catalog)
    base = yaml.safe_load(BASE_YML.read_text(encoding="utf-8"))
    base_nodes = {n["id"]: n for n in base["workflow"]["graph"]["nodes"]}
    wf = copy.deepcopy(base)
    wf["app"]["name"] = "一致性核查正式版V6"
    wf["app"]["description"] = (
        f"正式升级版 V{WORKFLOW_VERSION}（目录 {catalog['catalog_version']} / {digest}，面向 {MODEL_NAME}）："
        "全部分支经统一结果聚合进入唯一确定性门控（维度/高危类别/时限/来源规则由 app/services/qc_audit_catalog.json 注入）；"
        "标准 JSON 校验+轻量修复闭环；新增第 7 类医嘱关联质控（单 LLM 直出 JSON）。"
        "本文件为 scripts/dify/build_consistency_workflow.py 编译产物，禁止直接修改。"
    )
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    agg_repairs: list[list[str]] = []
    agg_finals: list[list[str]] = []
    types = active_types(catalog)

    # Start：mr_type 选项 = 目录主值 + 别名
    start = copy.deepcopy(base_nodes[START_ID])
    for var in start["data"]["variables"]:
        if var.get("variable") == "mr_type":
            var["options"] = [mr for t in types for mr in [t["mr_type"], *t.get("mr_type_aliases", [])]]
    nodes[START_ID] = start

    # 路由：按目录生成 case（OR 匹配主值与别名），ELSE 失败关闭
    router = copy.deepcopy(base_nodes[ROUTER_ID])
    legacy_case_by_value = {cond.get("value"): case["case_id"]
                            for case in router["data"]["cases"] for cond in case.get("conditions", [])}
    cases, branch_entry = [], {}
    for spec in types:
        case_id = legacy_case_by_value.get(spec["mr_type"]) if spec["dify"]["template"] == "legacy_v5" else None
        case_id = case_id or f"{spec['code']}-case"
        values = [spec["mr_type"], *spec.get("mr_type_aliases", [])]
        cases.append({"case_id": case_id, "id": case_id, "logical_operator": "or", "conditions": [
            {"comparison_operator": "is", "id": f"cond-{spec['code']}-{i}", "value": v, "varType": "string",
             "variable_selector": [START_ID, "mr_type"]} for i, v in enumerate(values)]})
        branch_entry[spec["code"]] = case_id
    router["data"]["cases"] = cases
    nodes[ROUTER_ID] = router
    nodes[UNSUPPORTED_ID] = code_node(UNSUPPORTED_ID, "不支持的 mr_type（失败关闭）", read_src("code/unsupported_mr_type.js"),
                                      [("mr_type", [START_ID, "mr_type"])], 1000, 2600)
    nodes[UNSUPPORTED_END_ID] = end_node(UNSUPPORTED_END_ID, "路由失败输出", UNSUPPORTED_ID, 1340, 2600)
    pending_edges: list[tuple[str, str, str]] = [(START_ID, ROUTER_ID, "source"), (ROUTER_ID, UNSUPPORTED_ID, "false"), (UNSUPPORTED_ID, UNSUPPORTED_END_ID, "source")]

    def finalize(spec: dict, final_id: str, upstream_id: str, checker_id: str, ifelse_id: str, repair_id: str,
                 ok_case: str, y: float) -> None:
        expected = [d["code"] for d in spec["dimensions"]]
        nodes[checker_id] = code_node(checker_id, f"{spec['name']}JSON校验", render_code("code/json_checker.js", {"EXPECTED_CODES": expected}),
                                      [("llmjson", [final_id, "text"])], 2380, y)
        nodes[ifelse_id] = ifelse_node(ifelse_id, f"{spec['name']}JSON是否合法", checker_id, ok_case, 2720, y)
        nodes[repair_id] = llm_node(repair_id, f"{spec['name']}JSON轻量修复", repair_prompt(spec, upstream_id), [upstream_id, "text"], 0, 3600, 3060, y + 120)
        pending_edges.extend([(final_id, checker_id, "source"), (checker_id, ifelse_id, "source"),
                              (ifelse_id, AGG_ID, ok_case), (ifelse_id, repair_id, "false"), (repair_id, AGG_ID, "source")])
        agg_repairs.append([repair_id, "text"])
        agg_finals.append([final_id, "text"])

    for idx, spec in enumerate(types):
        code, dify = spec["code"], spec["dify"]
        y = 200 + idx * 340
        case_id = branch_entry[code]
        if dify["template"] == "legacy_v5":
            analysis_id, convert_id = LEGACY_PROMPT_FILES[code]
            if code in LEGACY_FILTER_CODE:
                entry_id, fname = LEGACY_FILTER_CODE[code]
                nodes[entry_id] = code_node(entry_id, base_nodes[entry_id]["data"]["title"], read_src(f"code/{fname}"),
                                            [("mr_txt", [START_ID, "mr_txt"])], 1000, y)
            else:
                entry_id = dify["guard_node"]
                nodes[entry_id] = code_node(entry_id, f"{spec['name']}文本清洗",
                                            render_code("code/text_guard.js", {"MAX_CHARS": dify["guard_max_chars"], "BRANCH_LABEL": spec["mr_type"]}),
                                            [("mr_txt", [START_ID, "mr_txt"])], 1000, y)
            analysis_max_tokens = int(dify.get("analysis_max_tokens") or 3600)
            convert_max_tokens = int(dify.get("convert_max_tokens") or 3600)
            nodes[analysis_id] = llm_node(analysis_id, base_nodes[analysis_id]["data"]["title"], legacy_prompt(code, 0), [entry_id, "result"], 0.1, analysis_max_tokens, 1340, y)
            nodes[convert_id] = llm_node(convert_id, base_nodes[convert_id]["data"]["title"], legacy_prompt(code, 1), [analysis_id, "text"], 0, convert_max_tokens, 1680, y)
            pending_edges.extend([(ROUTER_ID, entry_id, case_id), (entry_id, analysis_id, "source"), (analysis_id, convert_id, "source")])
            if dify["gate"] == "admission_cdb":
                gate_id = dify["gate_node"]
                gate_vars = [(v["variable"], list(v["value_selector"])) for v in base_nodes[gate_id]["data"]["variables"]]
                if dify.get("checker_node") and dify.get("ifelse_node") and dify.get("repair_node") and dify.get("agg_node"):
                    chk_id, if_id, rep_id, adm_agg_id = (
                        dify["checker_node"], dify["ifelse_node"], dify["repair_node"], dify["agg_node"]
                    )
                    expected = [d["code"] for d in spec["dimensions"]]
                    nodes[chk_id] = code_node(chk_id, f"{spec['name']}JSON校验", render_code("code/json_checker.js", {"EXPECTED_CODES": expected}),
                                              [("llmjson", [convert_id, "text"])], 2020, y)
                    nodes[if_id] = ifelse_node(if_id, f"{spec['name']}JSON是否合法", chk_id, JSON_OK_CASE, 2360, y)
                    nodes[rep_id] = llm_node(rep_id, f"{spec['name']}JSON轻量修复", repair_prompt(spec, analysis_id), [analysis_id, "text"], 0, convert_max_tokens, 2700, y + 120)
                    nodes[adm_agg_id] = aggregator_node(adm_agg_id, [[rep_id, "text"], [convert_id, "text"]], 3040, y)
                    nodes[adm_agg_id]["data"]["title"] = f"{spec['name']}结果聚合"
                    gate_vars = [(var, [adm_agg_id, "output"] if var == "llmjson" else sel) for var, sel in gate_vars]
                    nodes[gate_id] = code_node(gate_id, base_nodes[gate_id]["data"]["title"], read_src("code/admission_cdb_gate.js"),
                                               gate_vars, 3380, y)
                    nodes[ADMISSION_END_ID] = end_node(ADMISSION_END_ID, base_nodes[ADMISSION_END_ID]["data"]["title"], gate_id, 3720, y)
                    pending_edges.extend([
                        (convert_id, chk_id, "source"), (chk_id, if_id, "source"),
                        (if_id, adm_agg_id, JSON_OK_CASE), (if_id, rep_id, "false"),
                        (rep_id, adm_agg_id, "source"), (adm_agg_id, gate_id, "source"),
                        (gate_id, ADMISSION_END_ID, "source"),
                    ])
                else:
                    nodes[gate_id] = code_node(gate_id, base_nodes[gate_id]["data"]["title"], read_src("code/admission_cdb_gate.js"),
                                               gate_vars, 2020, y)
                    nodes[ADMISSION_END_ID] = end_node(ADMISSION_END_ID, base_nodes[ADMISSION_END_ID]["data"]["title"], gate_id, 2380, y)
                    pending_edges.extend([(convert_id, gate_id, "source"), (gate_id, ADMISSION_END_ID, "source")])
            else:
                ok_case = LEGACY_IFELSE_OK_CASES.get(dify["ifelse_node"], JSON_OK_CASE)
                finalize(spec, convert_id, analysis_id, dify["checker_node"], dify["ifelse_node"], dify["repair_node"], ok_case, y)
        elif dify["template"] == "standard_direct_json":
            prefix = dify["node_id_prefix"]
            pre_id, ana_id, chk_id, if_id, rep_id = (f"{prefix}01", f"{prefix}02", f"{prefix}03", f"{prefix}04", f"{prefix}07")
            nodes[pre_id] = code_node(pre_id, f"{spec['name']}预处理器", read_src(dify["prefilter_code"]),
                                      [("mr_txt", [START_ID, "mr_txt"])], 1000, y)
            prompt = resolve_includes(read_src(dify["analysis_prompt"])).replace("{{PREFILTER_OUTPUT}}", f"{{{{#{pre_id}.result#}}}}")
            nodes[ana_id] = llm_node(ana_id, dify["analysis_title"], prompt, [pre_id, "result"], dify["temperature"], dify["max_tokens"], 1340, y)
            pending_edges.extend([(ROUTER_ID, pre_id, case_id), (pre_id, ana_id, "source")])
            finalize(spec, ana_id, ana_id, chk_id, if_id, rep_id, JSON_OK_CASE, y)
        else:
            raise ValueError(f"{code}: 未知 dify.template={dify['template']}")

    gate_values = {"GATE_CATALOG": gate_catalog(catalog), "CATALOG_VERSION": catalog["catalog_version"],
                   "CATALOG_DIGEST": digest, "WORKFLOW_VERSION": WORKFLOW_VERSION}
    # 修复节点在前：同一分支修复路径执行时优先取修复结果（Dify 变量聚合取首个有值变量）。
    nodes[AGG_ID] = aggregator_node(AGG_ID, agg_repairs + agg_finals, 3400, 1200)
    nodes[GATE_ID] = code_node(GATE_ID, "统一确定性门控（目录驱动）", render_code("code/gate_core.js", gate_values),
                               [("llmjson", [AGG_ID, "output"]), ("mr_type", [START_ID, "mr_type"]),
                                ("patient_id", [START_ID, "patient_id"]), ("patient_name", [START_ID, "patient_name"]),
                                ("visit_number", [START_ID, "visit_number"]), ("mr_txt", [START_ID, "mr_txt"])], 3740, 1200)
    nodes[MAIN_END_ID] = end_node(MAIN_END_ID, "统一质控结果输出", GATE_ID, 4080, 1200)
    pending_edges.extend([(AGG_ID, GATE_ID, "source"), (GATE_ID, MAIN_END_ID, "source")])

    for src, tgt, handle in pending_edges:
        edges.append(edge(src, tgt, nodes, handle))
    for nid, node in nodes.items():  # 存量节点沿用 V5 坐标
        if nid in base_nodes and "position" in base_nodes[nid]:
            _pos(node, base_nodes[nid]["position"]["x"], base_nodes[nid]["position"]["y"])
    wf["workflow"]["graph"]["nodes"] = list(nodes.values())
    wf["workflow"]["graph"]["edges"] = edges
    return wf


def dump(wf: dict) -> str:
    return yaml.safe_dump(wf, allow_unicode=True, sort_keys=False, width=200)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="仅比对产物与源文件是否一致")
    args = parser.parse_args()
    wf = build_workflow()
    if args.check:
        committed = yaml.safe_load(OUT_YML.read_text(encoding="utf-8")) if OUT_YML.exists() else None
        if committed != wf:
            print(f"[FAIL] {OUT_YML.name} 与目录/源文件不一致，请运行 build_consistency_workflow.py 重新构建")
            return 1
        print(f"[PASS] {OUT_YML.name} 与目录/源文件一致")
        return 0
    OUT_YML.write_bytes(dump(wf).encode("utf-8"))
    print(f"[OK] 已构建 {OUT_YML} nodes={len(wf['workflow']['graph']['nodes'])} edges={len(wf['workflow']['graph']['edges'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
