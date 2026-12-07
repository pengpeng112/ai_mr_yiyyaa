# PROMPT-00 · `065` 计划通用事实基线与防坑勘误（所有执行 AI 必读）

> **最高裁定优先级**：**当前仓库可执行代码 > 本文件（`PROMPT-00`）> 各包任务书（`PROMPT-WPxx`）**。开工任何工作包前，必须先通读本文件与 `AGENTS.md`，再用 `git status --short` 保护工作区既有未提交改动。

---

## 一、绝对红线（触碰即判定失败）

1. **全程禁止生产写操作**：严禁连接或写入 `10.10.8.84`、`10.10.8.177`、`10.10.8.216`、`10.10.10.93`；本地开发与单测一律使用内存/临时 SQLite 或 Mock/Fixture，绝不依赖真库。
2. **全程禁止 Git 写操作**：严禁执行 `git commit`、`git push`、`git reset`、`git clean`、`git checkout -- <file>`、`git stash drop`！工作区存在其他任务未提交改动时必须完整保留，只修改本包白名单内的文件。
3. **全程禁止修改 Dify 工作流及其源文件**：`prompts/一致性核查正式版V5.yml`（冻结基线）、`prompts/一致性核查正式版V6.yml`（**编译产物**）、`prompts/dify/consistency/**`（提示词/代码源文件）、`scripts/dify/*.py`（构建与验证脚本）均由架构师维护，执行 AI **只读参考，严禁修改**。审计类型目录 `app/services/qc_audit_catalog.json` 是维度/高危类别/mr_type 的**唯一机器源**，执行 AI 只读（后端常量必须与之一致，`tests/test_dify_consistency_workflow.py` 自动比对）；如确需改目录，停止并上报。
4. **严守 Dify 命名与隔离红线**：
   - Builder 输出、本地存储与业务代码一律用 **`mr_text`**；**`mr_txt`** 仅允许出现在 `app/dify_pusher.py` 映射或 Dify 配置字段中；提交交付前必须通过 `.venv\Scripts\python.exe scripts\check_naming_convention.py`。
   - `prearchive_service/` 严禁 `import app.*`（本计划无需改动 `prearchive_service/`）。
5. **严禁输出患者 PHI 或密钥**：日志、单测 fixture、交付报告一律使用脱敏合成数据（如 `P001`、`测试甲`）。
6. **严禁跳过测试或削弱断言凑绿**：改坏既有测试必须修根因，不得删除或放宽既有断言。

---

## 二、已核实的真实代码路径与事实锚点（禁止凭记忆编造路径）

### 2.1 后端核心文件（已逐一核实存在）
- Dify 契约与解析：
  - `app/services/audit_type_contracts.py`（注意：现有 `DEPRECATED_AUDIT_TYPE_CODES` 含 `"orders_vs_progress"`；本计划第 7 类正式编码为 **`orders_vs_progress_nursing`**，避免与旧弃用占位冲突！）
  - `app/services/result_contract_validator.py`（`EXPECTED_DIMENSIONS` 权威表：6/6/10/9/4 维）
  - `app/services/dify_schema_parser.py`（`_HIGH_RISK_GOVERNED_AUDIT_TYPES`、`_HIGH_RISK_SAFETY_CATEGORIES`、`_NURSING_SIDE_AUDIT_TYPES`、`_dimension_code_from_name`）
  - `app/services/high_risk_semantic_shadow.py`
  - `app/services/audit_result_mapper.py`
  - `app/dify_pusher.py`、`app/services/dify_output_resolver.py`
- 取数、构造、推送与调度：
  - `app/services/data_source_loader.py`、`app/services/source_field_contract.py`、`app/services/relation_policy.py`
  - `app/services/payload_composer.py`、`app/services/builder_registry.py`
  - `app/services/audit_type_registry.py`、`app/services/audit_precheck.py`、`app/services/push_skip_policy.py`
  - `app/services/push_executor.py`、`app/services/bulk_push_executor.py`
  - `app/services/scheduler_run_modes.py`、`app/services/export_service.py`
  - `config/config.json.template`
- 病历时效与手机端：
  - `app/timeliness/jhemr_reader.py`、`app/timeliness/his_oracle_reader.py`、`app/timeliness/scanner.py`
  - `app/routers/timeliness.py`、`app/routers/mobile_timeliness.py`、`app/routers/patient_qc.py`
  - `app/services/timeliness_access.py`、`app/services/data_scope.py`、`app/services/dept_visibility.py`
- 通知、调度与 Oracle 连接池（2026-11-24 S7 巡检承接）：
  - `app/notifier.py`（`send_notification`，S7 实证空 webhook URL 导致 3 日 392 次 ERROR+Traceback 刷屏）
  - `app/scheduler.py`（577–675 行瞬时 `ORA-12609` 重试逻辑；重试前须调用 `app.oracle_client.reset_oracle_pool()`）
  - `app/oracle_client.py`（第 604 行已有 `reset_oracle_pool() -> None`）
  - `app/services/nursing_record_adapter.py`（S7 观测到 3 次 `ORA-24459` 连接池耗尽，须确保所有分支 `finally` 归还连接）
  - 手机端静态文件（**三件套**）：
    - `static/templates/mobile/timeliness_h5.html`
    - `static/styles/mobile/timeliness_h5.css`
    - `static/scripts/mobile/timeliness_h5.js`

### 2.2 前端核心文件（已逐一核实存在）
- `frontend/src/features/quality/components/PatientQcDetailView.vue`
- `frontend/src/features/quality/PatientQcPage.vue`
- `frontend/src/features/quality/components/AuditRecordListPanel.vue`
- `frontend/src/features/governance/AuditTypesPage.vue`（**注意：在 `features/governance/`，不在 `features/rules/`！**）
- `frontend/src/features/governance/components/AuditTypeWizardDrawer.vue`
- 已有强断言单测文件（改动对应界面前**必须先通读**，严禁破坏断言）：
  - `frontend/tests/unit/patient-qc-detail-view.test.ts`（断言保留 `patient-banner`、`repeat(4, minmax(120px, 1fr))`、`病历 / 医嘱摘录`、`佐证材料（护理 / 检验 / 手术）`、`issue.issue_summary || issue.explanation`、`整改建议：` 等默认回退文案与区块结构！）
  - `frontend/tests/unit/mobile-h5-render.test.ts`（在 jsdom 真运行 `timeliness_h5.js`，断言主界面含 `待审批锁定`、`超时解锁`、默认启动带 `dept=040112` 请求 `/events?`、`/approvals?`、`/stats?`，点击文本为 `全院` 的按钮清 `dept=`！）

### 2.3 Dify V6 真实契约锚点（`prompts/一致性核查正式版V6.yml`）

> **权威顺序**：`app/services/qc_audit_catalog.json`（目录，唯一机器源）> 下表（摘录）> 其他文档。下表若与目录不一致，以目录为准。

- **V6.1 输出增强（后端可直接使用）**：统一门控为每个维度写入 `extra.source_labels = {"a": "...", "b": "..."}`（双栏证据来源中文名，取自目录 `evidence_labels`），并在结果根节点附 `_meta = {workflow_version, catalog_version, catalog_digest, gate_version, audit_type_code}`；`dify_schema_parser` 已透传 `extra`，根节点未知键会被安全忽略。
- **必须保持全绿的守护测试**：`tests/test_dify_consistency_workflow.py`（目录 ↔ 后端常量 ↔ V6.yml 三方一致；本机有 `node` 时还会实跑门控并走真实契约）。
- **输出键**：所有 End 节点同时输出 **`hcjg`**（生产 `config.json` 当前使用）与 **`aa`**（模板默认）；后端解析保持同时兼容。
- **7 类 `audit_type_code` ↔ `mr_type` ↔ 维度数权威对照表**：

| `audit_type_code` | `mr_type`（主值 / 兼容别名） | 维度数 | 允许的 `safety_category` |
| :--- | :--- | :---: | :--- |
| `progress_vs_nursing` | `病程与护理核查` | 6 | `allergy_medication`, `current_vital_or_life_support` |
| `jyjc_vs_bcnursing` | `检验检查与病程护理核查` / `检验检查与病历护理核查` | 6 | `critical_diagnosis_basis` |
| `syssvsscbc` | `首页手术与首次病程` / `首页手术诊断与首次病程核查` | 4 | `wrong_site_or_side`, `wrong_procedure_or_implant` |
| `admission_vs_first_progress` | `入院与首次病程核查` | 10 | `patient_identity`, `allergy_medication`, `wrong_site_or_side`, `critical_diagnosis_basis` |
| `surgery_chain` | `围手术期核查` | 10 | `patient_identity`, `wrong_site_or_side`, `wrong_procedure_or_implant` |
| `discharge_vs_frontpage` | `出院与首次病程核查` / `出院与病案首页核查` | 9 | `patient_identity`, `allergy_medication`, `wrong_site_or_side`, `critical_diagnosis_basis` |
| **`orders_vs_progress_nursing`** | **`医嘱与病程及护理核查`** | **6** | **`allergy_medication`, `high_alert_drug_conflict`, `life_support_or_critical_order_conflict`** |

- **第 7 类 `orders_vs_progress_nursing` 固定 6 个维度编码与中文名**：
  1. `allergy_order_safety` — 过敏史与用药医嘱安全
  2. `critical_order_documentation` — 危重/抢救/输血医嘱与病程
  3. `medication_progress_consistency` — 重点用药医嘱与病程计划
  4. `nursing_order_execution_consistency` — 护理/监测/膳食医嘱与护理执行
  5. `discharge_medication_consistency` — 出院带药与出院记录
  6. `order_timeline_consistency` — 医嘱与文书时间逻辑

### 2.4 生产 `HIS.ORDERS` 实证字段与字典（`10.10.8.216` Oracle 11g 兼容）
- **有效状态**：`ORDER_STATUS IN ('2', '3', '6')`（`'2'`=执行、`'3'`=停止、`'6'`=医生提交；严格排除 `'4'`=作废、`'5'`=草稿、`'8'`=医生作废）。
- **长/临标识**：`REPEAT_INDICATOR = 1` 长期医嘱（有 `START_DATE_TIME` ~ `STOP_DATE_TIME`）；`0` 临时医嘱。
- **分类码**：`A`=西药药疗、`AA`=嘱托药疗（含备血）、`X`=输血执行、`H`=护理、`I`=膳食、`F`=手术/抢救、`E`=处置、`Z`=其他嘱托、`C`=化验（剔除）、`D`=检查（剔除）。
- **已核实字段**：`PATIENT_ID`, `VISIT_ID`, `ORDER_NO`, `ORDER_SUB_NO`, `REPEAT_INDICATOR`, `ORDER_CLASS`, `ORDER_CODE`, `ORDER_TEXT`, `DOSAGE`, `DOSAGE_UNITS`, `ADMINISTRATION`, `FREQUENCY`, `START_DATE_TIME`, `STOP_DATE_TIME`, `ENTER_DATE_TIME`, `ORDER_STATUS`, `STOP_FLAG`, `ORDERING_DEPT`, `DOCTOR`, `STOP_DOCTOR`, `PERFORM_RESULT`, `SKIN_DATE`, `LIMIT_CLASS`, `SPECIAL_RESISTANCE_FLAG`, `URGENT`, `DRUG_BILLING_ATTR`。
- **Oracle 11g SQL 铁律**：禁 `FETCH FIRST`；禁 `col != ''`；布尔比较用 `== True`/`== False`；批量查询按单列 `PATIENT_ID IN (...)` 分批（每批 ≤ 50）并在内存中精确匹配 `(patient_id, visit_id)`，连接在 `finally` 中释放。
- **Oracle `MED_PUSH_LOG` CLOB 铁律**：列表/聚合接口必须 `orm_defer(PushLog.ai_result, PushLog.request_json, PushLog.response_json, PushLog.mr_text)`，严禁全表扫 CLOB！

---

## 三、Windows PowerShell 可直接执行的命令规范

- **Python 解释器固定**：`.venv\Scripts\python.exe`
- **Pytest 必须写完整文件路径**（PowerShell 不展开 `*.py` 通配符！）：
  ```powershell
  .venv\Scripts\python.exe -m pytest tests/test_dify_pusher.py tests/test_contract_validator_fault_20261011.py -q
  ```
- **前端检查（在 `frontend/` 目录内）**：
  ```powershell
  cd frontend
  npm run typecheck
  npm run test:unit
  npm run build
  ```
- **快速门禁与文档检查**：
  ```powershell
  .venv\Scripts\python.exe scripts\check_naming_convention.py
  .venv\Scripts\python.exe scripts\check_documentation_20261002.py
  .venv\Scripts\python.exe scripts\run_gates_20260906.py --quick
  ```
- **全量门禁（WP-05 终包必跑）**：
  ```powershell
  .venv\Scripts\python.exe scripts\run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json
  ```

---

## 四、每包强制交付与留痕协议

1. 开工前先执行 `git status --short > review/065-wpNN/git_status_before.txt`；
2. 过程中持续记录改动与命令结果至 `review/065-wpNN/exec-log.md`；
3. 交付前产出 `review/065-wpNN/DELIVERY.md`（含：变更文件清单、每项验收标准实测证据、全部验证命令与退出码、已知限制或偏差说明）；
4. 在 `开发起步包/01_统一修改记录.md` 末尾**追加一行**（禁改历史行）并更新 `开发起步包/02_协作任务板.md`；
5. 遇连续 3 次同类失败无新证据立即停止并上报阻塞，严禁盲猜或乱改白名单外文件。
