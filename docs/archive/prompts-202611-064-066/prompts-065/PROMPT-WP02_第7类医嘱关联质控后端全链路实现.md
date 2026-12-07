# PROMPT-WP02 · 第 7 类「医嘱与病程及护理核查」后端全链路实现

> **所属总计划**：`docs/ACTIVE/065_DIFY_V6_ORDERS_QC_AND_MOBILE_UPGRADE_PLAN_20261123.md`  
> **前置依赖**：须先完成 `WP-01` 并通读 `AGENTS.md` 与 `开发起步包/prompts-065/PROMPT-00_通用事实基线与勘误_必读.md`。  
> **预计工时**：约 3 小时（纯本地后端代码 + 单元测试，零生产写操作、零 Oracle DDL、零 Git 写操作）。

---

## 一、本包目标与文件白名单

### 目标
基于已在 `10.10.8.216` 只读核实的 `HIS.ORDERS` 89 列结构与 `HIS.ORDER_CLASS_DICT / HIS.ORDER_STATUS_DICT` 字典，在 `ai_mrzk` 后端打通第 7 类质控 **`orders_vs_progress_nursing`（`mr_type = "医嘱与病程及护理核查"`）** 全链路，确保能够与 `prompts/一致性核查正式版V6.yml` 的第 7 分支无缝对接：
1. 契约、维度、高危守卫与语义 Shadow 注册；
2. 新建高临床信噪比报文构建器 `app/services/orders_payload_builder.py`（强过滤作废/草稿/化验检查/常规溶媒、保留高警示/抗菌药/备血/输血/护理/膳食/手术抢救/关键词处置、长期医嘱区间化、字数硬控 ≤ 3,500 字、无重点医嘱前置跳过）；
3. 接入多源加载（Oracle `HIS.ORDERS` + Vastbase 病程/入院过敏史 + Oracle `ydhl.v_hljl` 护理）、双模式调度（在院核心 4+1 维 / 出院激活出院带药 6 维）、跳过策略与导出；
4. 补齐隔离演示 fixture 与全面单测。

### 允许修改的文件白名单
- `app/services/audit_type_contracts.py`
- `app/services/result_contract_validator.py`
- `app/services/dify_schema_parser.py`
- `app/services/high_risk_semantic_shadow.py`
- `app/services/source_field_contract.py`
- `app/services/relation_policy.py`
- `app/services/audit_type_registry.py`
- **新增**：`app/services/orders_payload_builder.py`
- `app/services/payload_composer.py`
- `app/services/audit_precheck.py`
- `app/services/push_skip_policy.py`
- `app/services/push_executor.py`、`app/services/bulk_push_executor.py`
- `app/services/scheduler_run_modes.py`
- `app/services/export_service.py`（核对中文类型名/维度展示）
- `app/demo_support/dataset.py`（仅按需兼容新类型，不破坏既有 12 科门禁基线）
- `config/config.json.template`（新增 `orders_vs_progress_nursing` 安全关闭模板 `enabled: false`）
- **新增测试**：`tests/test_wp02_orders_qc_pipeline.py`
- 留痕：`review/065-wp02/{git_status_before.txt, exec-log.md, DELIVERY.md}`、`开发起步包/01_统一修改记录.md`、`开发起步包/02_协作任务板.md`

---

## 二、分步执行指令（严格按序，防呆零猜测）

### 步骤 1：现场保护与现状阅读
1. 创建 `review/065-wp02`，执行 `git status --short > review/065-wp02/git_status_before.txt`。
2. 逐一通读：`app/services/lab_exam_payload_builder.py`（参考既有结构化多源 Builder 写法）、`app/services/payload_composer.py`、`app/services/push_skip_policy.py`、`app/services/high_risk_semantic_shadow.py`、`app/services/scheduler_run_modes.py`。

### 步骤 2：注册契约、6 个固定维度与高危硬门槛（与 `qc_audit_catalog.json` 单一事实源对齐）
> **架构标准化要求**：`app/services/qc_audit_catalog.json` 已预置 `orders_vs_progress_nursing` 的 6 个维度、3 个高危 `safety_category`、双栏 `evidence_labels` 与 `source_rules`。以下注册需与该目录完全对齐（优先通过 `WP-01` 新建的 `app/services/qc_audit_catalog.py` 读取或确保 `tests/test_dify_consistency_workflow.py` 三端零漂移门禁 100% 通过）：

1. **`app/services/result_contract_validator.py`**：在 `EXPECTED_DIMENSIONS` 中新增：
   ```python
   "orders_vs_progress_nursing": [
       "allergy_order_safety",
       "critical_order_documentation",
       "medication_progress_consistency",
       "nursing_order_execution_consistency",
       "discharge_medication_consistency",
       "order_timeline_consistency",
   ],
   ```
2. **`app/services/audit_type_contracts.py`**：
   - 保持 `"orders_vs_progress"` 仍在 `DEPRECATED_AUDIT_TYPE_CODES`（不破坏历史测试）；
   - 在 `_SPECS` 新增 `"orders_vs_progress_nursing"`：
     - `name`: `"医嘱与病程及护理质控"`
     - `sort_order`: `70`
     - `builder`: `"orders_progress_nursing"`
     - `mr_type`: `"医嘱与病程及护理核查"`
     - `dimensions`: 上述 6 个维度编码
     - `sources`: 4 个源 `orders`（Oracle）、`progress`（`emr_vastbase`, `document_kind: "progress"`）、`nursing`（Oracle, `load_strategy: "fanout"`, `required: False`）、`discharge`（`emr_vastbase`, `document_kind: "discharge"`, `required: False`）。
3. **`app/services/dify_schema_parser.py`**：
   - 将 `"orders_vs_progress_nursing"` 加入 `_HIGH_RISK_GOVERNED_AUDIT_TYPES` 与 `_NURSING_SIDE_AUDIT_TYPES`；
   - 在 `_HIGH_RISK_SAFETY_CATEGORIES` 新增（与 `qc_audit_catalog.json` 一致）：
     ```python
     "orders_vs_progress_nursing": {
         "allergy_medication",
         "high_alert_drug_conflict",
         "life_support_or_critical_order_conflict",
     },
     ```
   - 在 `_dimension_code_from_name` 补全 6 个中文维度名映射（或委托 `qc_audit_catalog.py` 的中文维度名解析，含简称与全称）。
4. **`app/services/high_risk_semantic_shadow.py`**：
   - 补充医嘱质控假阳性语义护栏（命中时按现有 shadow 机制记录/降级）：
     - ① 证据提示“已停嘱/停止执行”且无同时间窗重叠；
     - ② 涉及“皮试阴性/已脱敏/改用”说明；
     - ③ 涉及纯配药溶媒（0.9%氯化钠/5%葡萄糖/灭菌注射用水）。
5. **`app/services/source_field_contract.py`、`relation_policy.py`、`audit_type_registry.py`、`push_executor.py`**：
   - `source_field_contract.py`：`SOURCE_CANONICAL_FIELDS["orders"]` 补齐 `PROMPT-00 §2.4` 核实字段；`TIME_KEY_CANDIDATES["orders"] = ["start_time", "enter_date_time", "event_time"]`；
   - `relation_policy.py`：注册 `("orders_vs_progress_nursing", RUN_MODE_DAILY)` 与 `("orders_vs_progress_nursing", RUN_MODE_DISCHARGE)`（锚点 `orders`，必需源 `orders`+`progress`，上下文源 `nursing`、`discharge`）；
   - `push_executor.py`：`MR_TYPE_BY_AUDIT_CODE["orders_vs_progress_nursing"] = "医嘱与病程及护理核查"`，`MR_TYPE_BY_BUILDER["orders_progress_nursing"] = "医嘱与病程及护理核查"`；
   - `audit_type_registry.py`：在 `_REQUIRE_QUERY_DATE_AND_DEPT_FILTER` 新增 `"orders_vs_progress_nursing": {"orders"}`（注：仅对 Oracle SQL 源要求 `:query_date` 与 `{dept_filter}`，`emr_vastbase` 源走托管加载不强制 SQL）。

### 步骤 3：核心交付 — 新建 `app/services/orders_payload_builder.py`
**严守 `mr_text` 命名规范（绝不出现 `mr_txt` 变量名）**！实现 `build_orders_progress_nursing_payload(audit_type, bundle, query_date, audit_run_mode="daily_increment") -> tuple[dict[str, Any], str]`：

1. **医嘱强过滤与分级降噪函数 `filter_and_classify_orders(raw_orders: list[dict]) -> tuple[list[dict], dict]`**：
   - **硬过滤（必丢弃）**：
     - `order_status` 非空且不在 `{"1", "2", "3", "6", "7"}`（强删 `4=作废`、`5=草稿`、`8=医生作废`）；
     - `order_class` 属于 `{"C", "D", "B", "G"}`（化验/检查由 `jyjc` 查，贴敷/局麻低价值）；
     - `order_class == "A"` 且 `order_text` 匹配纯配药溶媒正则（`^(?:0\.9%\s*氯化钠|5%\s*葡萄糖|10%\s*葡萄糖|葡萄糖氯化钠|灭菌注射用水|复方氯化钠|乳酸钠林格)`）且非高警示/无皮试记录；
     - `order_class == "E"`（处置）中不含关键临床词的白名单外纯计费项（仅保留含：`吸氧|氧气|心电监护|血氧|监护|抢救|复苏|呼吸机|无创通气|导尿|引流|穿刺|透析|血滤|记24|出入量|雾化|冰毯|泵入`）；
     - `order_class == "Z"`（其他）中仅保留含：`病危|病重|会诊|出院|转科|抢救|过敏|隔离|约束|跌倒|压疮`（剔除“留陪人/敷料”等）。
   - **强制全量保留并自动打临床标签**：
     - `X`（输血执行）→ `category="输血"`, `priority=1`, `high_alert=True`
     - `AA`（嘱托/备血）→ `category="备血/嘱托用药"`, `priority=1`, `high_alert=("红细胞"|"血浆"|"血小板"|"冷沉淀" in text)`
     - `F`（手术/抢救）→ `category="手术/抢救"`, `priority=1`
     - `H`（护理医嘱）→ `category="护理"`, `priority=2`
     - `I`（膳食）→ 仅保留含 `禁饮食|禁食|流质|半流|糖尿病|低盐|低脂|鼻饲|肠内` 的治疗性膳食，`priority=3`
     - `A`（有效西药，已滤溶媒）：
       - 命中高警示词（`氯化钾|胰岛素|肝素|华法林|利伐沙班|阿哌沙班|达比加群|氯吡格雷|替格瑞洛|阿司匹林|肾上腺素|去甲肾上腺素|多巴胺|硝酸甘油|硝普钠|胺碘酮|地高辛|吗啡|芬太尼|哌替啶|羟考酮|咪达唑仑|丙泊酚|紫杉醇|顺铂|卡铂|奥沙利铂|甲氨蝶呤|环磷酰胺|地塞米松|甲泼尼龙|泼尼松`）或 `limit_class in {2,3,"2","3"}` 或 `special_resistance_flag == 1` 或有 `skin_date`/`perform_result` → `priority=1, high_alert=True`；
       - 常见抗菌药（含 `头孢|青霉素|阿莫西林|哌拉西林|美罗培南|亚胺培南|万古霉素|利奈唑胺|左氧氟沙星|莫西沙星|阿奇霉素|克林霉素|甲硝唑|奥硝唑|替加环素|氟康唑|伏立康唑`）→ `priority=2`；
       - 其余常规西药 → `priority=4`（仅在字符预算有余时按优先级截断保留）。
   - **排序与预算硬控**：按 `(priority ASC, 是否有效执行中 DESC, start_time DESC)` 排序，最多保留 60 条重点医嘱；构造发给 Dify 的结构化 JSON 字符串（`mr_text`，总长度硬控 ≤ 9,500 字，其中医嘱区 ≤ 3,500 字、病程区 ≤ 3,500 字、护理区 ≤ 1,500 字、出院区 ≤ 1,000 字）。
   - **自动提取过敏史**：从 `patient_info` 及 `progress`（如含“过敏史：...”或“青霉素过敏”片段）正则摘出 `allergy_summary` 放入 payload 顶层，显著降低 `Qwen3-30B-A3B` 跨文书查找过敏史的推理负担！
   - **明确 `source_status`（必须与 `qc_audit_catalog.json` 的 `source_rules` 键名严格一致）**：写入 `{"orders_present", "orders_count", "progress_record_present", "nursing_record_present", "discharge_present", "audit_run_mode"}`（注：`progress_record_present` 与 `nursing_record_present` 供 Dify V6.1 统一确定性门控 `gate_core.js` 按 `required_source_groups` 做缺源判定）。
2. **注册到 `payload_composer.py`**：在 `defaults` 中注册 `"orders_progress_nursing": build_orders_progress_nursing_payload`。

### 步骤 4：前置跳过策略与双模式调度
1. **`app/services/push_skip_policy.py` & `app/services/audit_precheck.py`**：
   - 新增 `get_empty_orders_skip_reason(payload: dict) -> str`：当 `payload.get("audit_type_code") == "orders_vs_progress_nursing"` 时：
     - 若 `payload.get("orders")`（过滤后的重点医嘱）为空 → 返回 `"无重点临床医嘱（仅常规溶媒/计费或为空），跳过 Dify 推送"`（`skip_reason = "empty_key_orders"`）；
     - 若 `progress_records` 与 `nursing_records` 均为空 → 返回 `"病程和护理记录均为空，跳过 Dify 推送"`（`skip_reason = "empty_progress_nursing"`）。
   - 在 `audit_precheck.py` 的 `SKIP_REASON_LABELS` 新增 `"empty_key_orders": "无重点临床医嘱"` 并在 `summarize_bundles` 支持 `builder == "orders_progress_nursing"`。
   - 在 `PushExecutor._push_single_record` 和 `BulkPushExecutor._process_single` **同步接入**该跳过判断（与 `_get_empty_lab_exam_skip_reason` 位置并列）。
2. **`app/services/scheduler_run_modes.py`**：
   - `_convert_for_inpatient_mode` 增加 `orders_vs_progress_nursing` 分支：对 `orders` 源清理出院日期过滤并在 `{dept_filter}` 后注入在院条件（`a.出院日期 IS NULL` 且有效长期医嘱 `STOP_DATE_TIME IS NULL` 或当日新开/停止医嘱）；
   - `audit_type_for_run_mode`（`discharge_final`）增加 `orders_vs_progress_nursing` 分支（或走通用 `{dept_filter}` 注入 `a."出院日期"`），确保 `discharge_effectiveness_warnings` 静态检查通过！
3. **`config/config.json.template`**：追加一条完整的 `orders_vs_progress_nursing` 模板项（`enabled: false`，`default_for_schedule: false`，附上 Oracle 11g 兼容的标准 `HIS.ORDERS` 示例只读 SQL，含 `ORDER_STATUS IN ('2','3','6')`、`ORDER_CLASS NOT IN ('C','D','B','G')`、`:query_date`、`{dept_filter}` 与表别名 `a`）。

### 步骤 5：编写完整单测（`tests/test_wp02_orders_qc_pipeline.py`）
至少覆盖 10 个核心用例：
1. 作废医嘱（`4/5/8`）、化验检查（`C/D`）、纯氯化钠/葡萄糖溶媒、普通计费处置（`E` 注射费/换药费）、噪音嘱托（`Z` 留陪人）全部被精准过滤；
2. 高警示药（`15%氯化钾`、`胰岛素`）、抗菌药（`LIMIT_CLASS=2`）、备血（`AA`）、输血（`X`）、护理级别（`H`）、禁饮食（`I`）、手术抢救（`F`）、吸氧/心电监护（`E`）、病危/会诊/出院（`Z`）全部保留并正确分级；
3. 长期医嘱起止区间与 `已停嘱`/`有效执行中` 状态正确生成；
4. 病程中过敏史片段自动抽入 `allergy_summary`；
5. 超多医嘱（如 300 条）时 `mr_text` 严格遵守长度上限不撑爆；
6. 仅有常规溶媒的患者触发 `empty_key_orders` 跳过，不调用 Dify；
7. `dify_schema_parser` + `result_contract_validator` 对 `orders_vs_progress_nursing` 6 维输出（含 `allergy_medication` 合法 high、非法 safety_category 降中危、在院缺出院记录 `unknown`）全部通过；
8. `high_risk_semantic_shadow` 识别已停嘱/皮试阴性假阳性；
9. `scheduler_run_modes` 在 `daily_increment` 与 `discharge_final` 下转换 SQL 正确且 `discharge_effectiveness_warnings` 返回空；
10. `scripts/check_naming_convention.py` 100% 通过。

---

## 三、验收与必跑验证命令

```powershell
.venv\Scripts\python.exe -m compileall app tests
.venv\Scripts\python.exe scripts\check_naming_convention.py
.venv\Scripts\python.exe scripts\dify\verify_consistency_workflow.py
.venv\Scripts\python.exe -m pytest tests/test_wp02_orders_qc_pipeline.py tests/test_wp01_dify_v6_contract_alignment.py tests/test_dify_consistency_workflow.py tests/test_dify_pusher.py tests/test_source_field_contract_standalone.py -q
.venv\Scripts\python.exe scripts\run_gates_20260906.py --quick
```
按 `PROMPT-00` §四 产出 `review/065-wp02/` 留痕与登记。
