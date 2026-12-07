---
name: dify-workflow-engineering
description: >-
  Med-Audit Dify 工作流（prompts/*.yml，DSL 0.5.0）审计、程序化升级、面向 Qwen3-30B-A3B 的
  提示词降载与 Node.js + ai_mrzk 离线闭环验证规程。当用户要求排查/修改/新增 Dify 质控工作流分支、
  调优高危门控 JS 或排查 Dify 输出契约不匹配时激活本技能。
---

# Med-Audit Dify 工作流审计、改造与离线验证规程

## 1. 不可妥协的契约红线（改动前必核）
1. **双键输出兼容**：生产 `config.json` 现役类型使用 `workflow_output_key="hcjg"`，模板默认 `"aa"`；工作流中**所有 End 节点必须同时输出 `hcjg` 与 `aa`**，禁止删除任一键。
2. **单一事实源注册表驱动（`qc_audit_catalog.json`）**：全部 7+ 类质控的 `mr_type`（含别名）、固定 `dimensions`、`allowed_safety_categories`、`evidence_labels` 与 `source_rules` 统一声明在 `app/services/qc_audit_catalog.json`，并与 `app/services/result_contract_validator.py::EXPECTED_DIMENSIONS` 及 `app/services/dify_schema_parser.py::_HIGH_RISK_SAFETY_CATEGORIES` 由 `tests/test_dify_consistency_workflow.py` 做三端零漂移门禁守护。
3. **模块化源码编译、禁止手改 3,000 行 YAML**：提示词与 JS 节点只改 `prompts/dify/consistency/{prompts,code,shared}/` 独立源码，经 `python scripts/dify/build_consistency_workflow.py` 确定性编译生成 `prompts/一致性核查正式版V6.yml`；保留旧版 `prompts/一致性核查正式版V5.yml` 原字节归档用于秒级回滚。
4. **运行期数据资产落位与热更必带**：`qc_audit_catalog.json` 固定置于 `app/services/` 下以便随 `Dockerfile` `COPY app/ ./app/` 自动入镜；生产局部热更推送 `app/` 时**必须同步拷贝该 `.json` 文件**（勿只扫 `*.py`），否则容器启动后目录读取器将降级为空目录。

## 2. 面向 `Qwen3-30B-A3B-Instruct-2507` 的架构与提示词铁律
1. **统一聚合确定性门控（`gate_core.js` / `formal_high_gate_v3`）**：全部 `unified` 分支先完成「JSON 校验 → `if-else` → 轻量修复 LLM」，再经 `variable-aggregator` 汇聚至**唯一一个**共享确定性门控节点，自动按 `mr_type` 从注入的 `CATALOG` 查表执行维数补齐/去重/裁剪、跨维 `event_key` 去重、`value_a/value_b` 子串闭环、缺源判定、注入 `extra.source_labels` 与顶层 `_meta`。
2. **高危降级禁吞中危（防 V5 死代码回归）**：`insufficient`（降 `unknown/gray`）仅限证据/结构化 issue 真缺失；双侧证据齐全但仅 `safety_category` 或 `level` 不达红色门槛时，必须保留为 `warn/medium/yellow`。`status === 'pass'` 固定 `closure_hours=0, push_strategy='review_only', outcome_bucket='none'`。
3. **防幻觉与防超时**：提示词必须列出**封闭枚举** `safety_category`（禁写“或其他安全风险”）；全部 LLM 节点必配 `retry_config`（`max_retries: 2`）与 `max_tokens` 上限；每条分支入口必有前置清洗与长度截断保护。
4. **临床人话输出**：共享片段 `prompts/dify/consistency/shared/human_readable_rules.md` 与 `gate_core.js` 双重剔除英文机器字段词（`status=warn`/`high_eligible` 等），强制 `issue_summary` 以 `【核心冲突点】` 一句话直给矛盾双方，并在降级后自动重写 `overall_conclusion` 与 `overall_qc_summary`。
5. **预处理器双模输入兼容（JSON + 格式化 `mr_text`）**：`PushExecutor` 发给 Dify 主变量 `mr_txt` 时实际传入格式化文本而非原始 JSON；分支预处理器（如 `orders_prefilter.js`）必须同时支持 JSON 对象与格式化文本双输入，并在文本模式下自动解析/透传标准 `【数据源完整性 source_status】` JSON 行（后端 Builder 头部同步嵌入，构成双保险）。

## 3. 标准化构建与 3 层离线验证闭环
1. **编译与新鲜度检查**：执行 `.venv\Scripts\python.exe scripts\dify\build_consistency_workflow.py` 生成 YAML（CI/测试用 `--check` 校验产物与源码零漂移）。
2. **一键 3 层离线验证**：执行 `.venv\Scripts\python.exe scripts\dify\verify_consistency_workflow.py` 与 `.venv\Scripts\python.exe -m pytest tests/test_dify_consistency_workflow.py -q`：
   - **第 1 层 · 图完整性与目录覆盖校验**：无重复/孤立/死端节点，`if-else` 无死分支，所有 `{{#node.var#}}` 引用真实存在，目录全部活跃类型均在路由、`CATALOG` 与聚合器中闭环（且 `agg_repairs` 排在 `agg_finals` 之前）。
   - **第 2 层 · Node.js 真执行全部 JS 节点**：实测 `pass` 归零、中危保留、缺证据 `unknown`、合法 `high` 放行、跨维去重、按类型 `source_rules` 缺源判定、`_meta` 与 `extra.source_labels` 注入及全部预处理器。
   - **第 3 层 · 接入 `ai_mrzk` 真实契约校验**：将 Node.js 跑出的每条分支正/负样本喂给 `parse_dify_structured_output()` 与 `validate_result_contract()`，确认全部 `parse_success=True` 且 `contract_valid=True`。
