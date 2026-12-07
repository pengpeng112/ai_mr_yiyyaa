# 一致性核查 Dify 工作流源文件（V6.1 目录驱动架构）

> `prompts/一致性核查正式版V6.yml` 是**编译产物**，禁止在 Dify 界面或手工直接修改；所有维护都改本目录源文件或审计类型目录，再重新构建。

## 1. 三类唯一机器源

| 维护对象 | 唯一机器源 | 谁在用 |
| :--- | :--- | :--- |
| 审计类型、维度编码/中文名、受控高危类别、闭环时限、来源完整性规则、mr_type 及别名、双栏来源标签 | `app/services/qc_audit_catalog.json` | Dify 构建脚本（注入统一门控）、后端契约与解析（WP-01 起逐步改读目录）、`tests/test_dify_consistency_workflow.py` 三方一致性守护 |
| 各分支临床提示词 | `prompts/*.md`（`<code>.analysis.md` / `<code>.convert.md`；`_json_repair.template.md` 为全分支共用修复模板） | 构建脚本 |
| 代码节点 | `code/*.js`（`gate_core.js` 统一门控唯一实现；`text_guard.js`/`json_checker.js` 为模板；其余为分支预处理） | 构建脚本 |
| 共享片段 | `shared/*.md`（提示词中以 `{{> 名称}}` 引用，如 `human_readable_rules`） | 构建脚本 |

结构基线 `prompts/一致性核查正式版V5.yml` 只提供 app 元信息与 Start/路由坐标，冻结不改。

## 2. 图结构（V6.1）

```
Start → 路由（目录生成 case，主值+别名 OR 匹配；ELSE 失败关闭）
  ├─ 6 条 unified 分支：清洗/预处理 → 分析 LLM →（存量两段式再转换）→ JSON 校验 →
  │     合法 ─┐                                                     
  │     不合法 → 轻量修复 LLM ─┤→ 统一结果聚合 → 统一确定性门控（目录注入）→ 统一质控结果输出（hcjg/aa）
  └─ 入院首程：清洗 → 分析 → 转换 → 入院专用强引擎（admission_cdb_gate.js）→ 独立输出（hcjg/aa）
```

门控输出根节点附带 `_meta`：`workflow_version` / `catalog_version` / `catalog_digest` / `gate_version` / `audit_type_code`，后端与排障据此判断工作流与目录版本是否一致。

## 3. 日常维护（改提示词 / 调时限 / 增减高危类别）

```powershell
# 1) 修改源文件或目录（维度/高危类别变化须同步后端契约，见 §4）
# 2) 重新编译产物
.venv\Scripts\python.exe scripts\dify\build_consistency_workflow.py
# 3) 三层验证（图完整性 → Node.js 实跑 → ai_mrzk 真实契约）
.venv\Scripts\python.exe scripts\dify\verify_consistency_workflow.py
.venv\Scripts\python.exe -m pytest tests/test_dify_consistency_workflow.py -q
# 4) 在 Dify 以“新建应用”导入新产物做影子验证，达标后再切 Key（旧版应用保留用于秒级回滚）
```

## 4. 新增第 N 类质控（标准模板，零改构建脚本）

1. 在 `app/services/qc_audit_catalog.json` 追加条目：`lifecycle="pilot"`、`dify.template="standard_direct_json"`、未占用的 `dify.node_id_prefix`、维度/高危类别/来源规则/来源标签；
2. 新建 `prompts/<code>.analysis.md`（单 LLM 直出 `version:"2.1"` JSON，必须逐一写出目录全部维度编码，用 `{{PREFILTER_OUTPUT}}` 引用预处理结果、`{{> human_readable_rules}}` 引用人话规范），按需新建 `code/<code>_prefilter.js`；
3. 构建 + 三层验证全绿（验证器会检查分析提示词是否覆盖全部维度、路由/Start 是否覆盖全部 mr_type）；
4. 后端同步（由执行 AI 按任务书完成）：`result_contract_validator.EXPECTED_DIMENSIONS`、`dify_schema_parser._HIGH_RISK_SAFETY_CATEGORIES` / 治理集合、builder 取数与跳过策略、`config.json.template` 安全关闭模板；`tests/test_dify_consistency_workflow.py` 会自动比对后端与目录；
5. 生产先影子运行（关闭告警）3–7 天，抽检达标后把目录 `lifecycle` 改为 `active`。

## 5. 红线

- End 节点必须双键输出 `hcjg`/`aa`；未知 mr_type 必须失败关闭；高危降级只降不升、不得吞中危。
- 源文件内禁止出现真实患者信息；只读归档旧版产物须二进制拷贝并校验 SHA-256。
