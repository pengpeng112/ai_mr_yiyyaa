# PROMPT-WP01 · 后端 Dify V6 契约对齐、权威患者字段透传与人话解析增强

> **所属总计划**：`docs/ACTIVE/065_DIFY_V6_ORDERS_QC_AND_MOBILE_UPGRADE_PLAN_20261123.md`  
> **前置必读**：开工前必须完整阅读 `AGENTS.md` 与 `开发起步包/prompts-065/PROMPT-00_通用事实基线与勘误_必读.md`。  
> **预计工时**：约 3 小时（纯本地后端代码 + 单元测试，零生产操作、零 Git 写操作）。

---

## 一、本包目标与文件白名单

### 目标
配合已完成验证的新版 Dify 工作流 `prompts/一致性核查正式版V6.yml`（**只读参考，严禁修改**）及 2026-11-24 `064` WP-10 S7 3 日线上观察实测发现，集中解决后端 7 项问题：
0. **【V6.1 标准化前置】新建审计类型目录读取器 `app/services/qc_audit_catalog.py`**：只读加载唯一机器源 `app/services/qc_audit_catalog.json`（`functools.lru_cache` 缓存），提供 `load_catalog()`、`get_audit_spec(code) -> dict | None`、`resolve_code_by_mr_type(mr_type) -> str`（主值与别名均可）、`evidence_labels(code) -> tuple[str, str]`、`dimension_codes(code) -> list[str]`；本包新增的所有映射（来源标签、mr_type 别名等）**必须读目录，禁止再手写第二份常量字典**；目录文件只读，严禁修改；
1. 对齐 `audit_type_contracts.py` 与 `config/config.json.template` 中的 `mr_type` 和默认维度清单，消除与 V6 / `result_contract_validator.py` 的漂移；
2. 修复 `push_executor.py` 中 `MR_TYPE_BY_BUILDER["legacy_progress_nursing"]` 的历史残留映射（防止误路由至新医嘱分支），并在 `PushExecutor` 与 `BulkPushExecutor` 调 Dify 时将权威 `patient_id / patient_name / visit_number` 透传进 `extra_inputs`；
3. 在 `dify_schema_parser.py` 增强人类可读性后处理（**优先保留 V6.1 统一门控已写入的 `extra.source_labels`**，缺失时才经 `qc_audit_catalog.evidence_labels()` 按 `audit_type_code` 补齐；结果根节点 `_meta` 原样保留为 `result["workflow_meta"]` 供排障；清洗残留机器字段词、兼容 V6 `version: "2.1"`），**严格保持既有返回键 100% 向后兼容**；
4. **【S7 承接 · 止血日志刷屏】** 修复 `app/notifier.py`：当 `webhook` 渠道未配置 URL（为空或空白）时，不再反复抛 `ERROR + Traceback` 并刷写失败通知日志（S7 实测 3 日刷了 392 次，占全容器 ERROR 84%！），改为模块级去重 `WARNING` 一次后安全跳过；
5. **【S7 承接 · 修复 `ORA-12609` 重试失效与 `ORA-24459` 池耗尽】** 在 `app/scheduler.py` 检测到瞬时 Oracle 错误（`ORA-12609` 等）准备 15s 后重试前，**主动调用 `app.oracle_client.reset_oracle_pool()` 重建业务连接池**再重试；并核查 `app/services/nursing_record_adapter.py` 全部异常分支，确保连接 100% 在 `finally` 归还，杜绝 `ORA-24459`；
6. 补齐完整回归单测。

### 允许修改的文件白名单（严禁改动白名单外业务代码）
- **新增**：`app/services/qc_audit_catalog.py`（目录读取器；`app/services/qc_audit_catalog.json` 只读）
- `app/services/audit_type_contracts.py`
- `app/services/dify_schema_parser.py`
- `app/services/push_executor.py`
- `app/services/bulk_push_executor.py`
- `app/notifier.py`
- `app/scheduler.py`
- `app/services/nursing_record_adapter.py`
- `config/config.json.template`
- 新增测试：`tests/test_wp01_dify_v6_contract_alignment.py`
- 如现有测试断言旧 `mr_type` 或旧 6 维模板，仅允许最小化同步对应测试断言并在 `DELIVERY.md` 说明
- 留痕：`review/065-wp01/{git_status_before.txt, exec-log.md, DELIVERY.md}`、`开发起步包/01_统一修改记录.md`、`开发起步包/02_协作任务板.md`

---

## 二、分步执行指令（严格按序）

### 步骤 1：现场保护与基线探查
1. 创建目录 `review/065-wp01`，执行 `git status --short > review/065-wp01/git_status_before.txt`。
2. 逐一通读白名单内的 5 个目标文件及 `app/services/result_contract_validator.py`（核对真实函数签名与既有逻辑）。
3. 先跑一遍现有 Dify 相关单测确认基线全绿：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_dify_pusher.py tests/test_contract_validator_fault_20261011.py tests/test_dify_assembly_remediation_20261004.py -q
   ```

### 步骤 1.5：新建目录读取器 `app/services/qc_audit_catalog.py`（标准化前置）
1. 先通读 `app/services/qc_audit_catalog.json`（只读！）与 `prompts/dify/consistency/README.md`，理解 `audit_types[].{code, mr_type, mr_type_aliases, dimensions, allowed_safety_categories, evidence_labels, lifecycle}`。
2. 实现读取器（纯标准库，模块级 `lru_cache`，文件路径用 `Path(__file__).with_name("qc_audit_catalog.json")`）：`load_catalog()`、`get_audit_spec(code)`、`resolve_code_by_mr_type(mr_type)`、`evidence_labels(code)`（未知类型返回 `("病历 / 医嘱摘录", "佐证材料（护理 / 检验 / 手术）")`）、`dimension_codes(code)`、`catalog_version()`。文件缺失或 JSON 损坏时记 `logger.error` 并返回空目录（**绝不阻断推送主链路**）。
3. 守护测试 `tests/test_dify_consistency_workflow.py` 已由架构师提供，本包全程必须保持全绿（它会比对目录与 `EXPECTED_DIMENSIONS` / `_HIGH_RISK_SAFETY_CATEGORIES` / `MR_TYPE_BY_AUDIT_CODE`）。

### 步骤 2：对齐 `audit_type_contracts.py` 与 `config/config.json.template`
1. 在 `app/services/audit_type_contracts.py` 中核对 `_SPECS`：
   - `discharge_vs_frontpage`：`mr_type` 统一为 `"出院与首次病程核查"`；`dimensions` 对齐 `result_contract_validator.EXPECTED_DIMENSIONS["discharge_vs_frontpage"]`（9 维：`patient_info_consistency`, `chief_complaint_consistency`, `admission_diagnosis_consistency`, `diagnosis_backfill_validity`, `new_discharge_diagnosis_evidence`, `treatment_course_completeness`, `discharge_advice_consistency`, `discharge_condition_consistency`, `text_quality`）。
   - `surgery_chain`：`dimensions` 对齐 `EXPECTED_DIMENSIONS["surgery_chain"]`（10 维：`patient_info_consistency`, `timeline_consistency`, `preoperative_template_validity`, `diagnosis_consistency`, `operation_consistency`, `anesthesia_material_step_consistency`, `intraoperative_to_postoperative_consistency`, `postoperative_record_completeness`, `consent_subject_validity`, `text_quality`）。
   - `syssvsscbc`：`mr_type` 统一为 `"首页手术与首次病程"`；`dimensions` 对齐 `EXPECTED_DIMENSIONS["syssvsscbc"]`（4 维：`diagnosis_consistency`, `operation_consistency`, `diagnosis_operation_match`, `timeline_consistency`）。
2. 在 `config/config.json.template` 同步更新上述 3 类的 `dimension_codes` 与 `dify.extra_inputs.mr_type`。
3. **检查**：先 grep 全仓测试是否断言旧的 `audit_type_contracts` 维度（`Select-String -Path tests\*.py -Pattern "audit_type_contracts|出院与病案首页核查|首页手术诊断与首次病程核查"`），同步受影响断言但不得削弱安全测试。

### 步骤 3：修复 `push_executor.py` 与 `bulk_push_executor.py`
1. 在 `app/services/push_executor.py` 中：
   - 将 `MR_TYPE_BY_BUILDER["legacy_progress_nursing"]` 从 `"医嘱与病程及护理核查"` 改为 `"病程与护理核查"`（防止旧病程护理 builder 兜底误入 V6 新医嘱分支）；
   - 新增辅助函数 `inject_authoritative_patient_inputs(dify_cfg: dict | None, *, patient_id: str = "", patient_name: str = "", visit_number: str = "") -> dict`：复制 `dify_cfg` 及其 `extra_inputs`，在不覆盖已有显式非空值的前提下，把非空字符串 `patient_id`、`patient_name`、`visit_number` 写入 `extra_inputs`（供 Dify V6 Start 节点的 3 个可选入参与 `确定性修正` 使用）。
   - 在 `PushExecutor._push_single_record` 调用 `push_to_dify(...)` 前，从 `payload.get("patient_info")` / `real_patient_id` / `visit_number` 提取权威值并经 `inject_authoritative_patient_inputs` 注入 `dify_override`。
2. 在 `app/services/bulk_push_executor.py` 中：
   - 保持与 `PushExecutor` **双轨语义完全一致**（AGENTS.md §5.3 守则）：在 `_process_single` / `_push_with_empty_retry` 构建单次请求 `target_config` / `dify_override` 时，同样调用 `inject_authoritative_patient_inputs` 注入权威 `patient_id / patient_name / visit_number`。
3. **防回归核查**：注意不要破坏 `dify_output_resolver.sanitize_extra_inputs`（`patient_id/patient_name/visit_number` 不是保留键且不等于 `mr_txt`，会安全透传）。

### 步骤 4：增强 `dify_schema_parser.py` 人类可读输出与来源标签映射
1. **不得新增手写的来源标签字典**：来源标签统一经 `from app.services.qc_audit_catalog import evidence_labels` 获取（目录中 7 类均已定义，如 `progress_vs_nursing` → `病程记录 / 护理记录`、`orders_vs_progress_nursing` → `HIS 有效医嘱 / 病程 / 护理 / 过敏史`）。
2. 新增轻量清洗函数 `_sanitize_human_display_text(value: str) -> str`：去除模型偶发泄露的英文机器词（`high_eligible`、`safety_category`、`dimension_code`、`status=warn`、`status=fail`、`alert_level=red`、`push_strategy`、`outcome_bucket`）并压缩多余空白；注意**绝不修改原始 `extra.high_gate` / `extra.issues` 等机器审计结构**，仅清洗展示文本（`issue_summary`、`explanation`、`recommendation`、`overall_conclusion`、`overall_qc_summary`）。
3. 在 `_parse_new_schema()` 中，若根节点有 `_meta`（dict），写入 `result["workflow_meta"]`（原样，供排障与后续版本比对）；不改变其他既有键。
4. 在 `_post_process_result()` 中：
   - 对每个 `dim`，**若 `dim["extra"]["source_labels"]` 已存在（V6.1 统一门控写入）则原样保留**；缺失时才写入 `{"a": label_a, "b": label_b}`（取自 `evidence_labels(audit_type_code)`）；
   - 对展示文本调用 `_sanitize_human_display_text`；
   - 确保 `version: "2.1"` 正常识别进入 `_parse_new_schema`，且门控产出的 `pass`（`closure_hours=0, push_strategy="review_only", outcome_bucket="none"`）与 `warn/medium/yellow` 降级维度均完整保留，不被后续兜底覆写坏！

### 步骤 4.5：【S7 实测承接】止血空 Webhook 报错刷屏 & 修复 `ORA-12609` 重试前连接池重建
1. **`app/notifier.py`**：
   - 在 `send_notification()` 调用 `sender.send(...)` 前，对 `ch_type == "webhook"`（或其他依赖必填 URL 的渠道，如读取 `app/notify_channels.py` 核实配置键名 `url` / `webhook_url`）检查 URL 是否为空；
   - 若 URL 为空：通过模块级已告警集合 `_WARNED_UNCONFIGURED_CHANNELS` 仅打 1 次 `logger.warning("通知渠道 [%s] 未配置回调 URL，已跳过发送", ch_type)`，直接 `continue`（不抛 `ERROR + Traceback`，也不反复写垃圾 `NotifyLog`）。
   - **保留既有测试行为**：检查 `tests/` 中涉及 `notifier` 的既有单测，确保合法配置渠道发送及非空 URL 发送失败的错误处理 100% 不受影响。
2. **`app/scheduler.py`（575–680 行瞬时错误重试）**：
   - 在两处（并发/串行分支，第 600 行与第 671 行附近）检测到 `_transient_markers` 准备 `time.sleep(...)` 重试单审计类型前，安全调用 `from app.oracle_client import reset_oracle_pool; reset_oracle_pool()`（包裹在 `try/except` 中，池重建失败不阻断重试）并记 `logger.warning` 日志，防止 15s 后仍复用同一条失效 TNS 连接再次 `ORA-12609`！
3. **`app/services/nursing_record_adapter.py`**：
   - 通读全部获取 Oracle 连接的函数，核查是否存在异常路径漏关 `cursor` 或漏归还 `conn`（`finally` 必须先关 `cursor` 再 `conn.close()`），若发现归还漏洞立即补齐并加单测验证异常时 100% 释放连接。

### 步骤 5：编写回归单测（`tests/test_wp01_dify_v6_contract_alignment.py`）
至少覆盖 10 个用例：
1. `audit_type_contracts` 与 `result_contract_validator.EXPECTED_DIMENSIONS` 在全部既有 5 类固定维度上 100% 一致；
2. `config.json.template` 中 6 类的 `mr_type` 全部命中 `prompts/一致性核查正式版V6.yml` Start 节点的 `mr_type` 合法选项集合（测试直接用 PyYAML 只读加载 `V6.yml` 校验！）；
3. `resolve_mr_type` 对 `legacy_progress_nursing` 不再返回 `"医嘱与病程及护理核查"`，返回 `"病程与护理核查"`；
4. `inject_authoritative_patient_inputs` 在 `PushExecutor` 与 `BulkPushExecutor` 两条路径均透传 `patient_id / patient_name / visit_number` 且不覆盖已有显式 `mr_type`；
5. `parse_dify_structured_output` 解析 V6 `version: "2.1"` 输出（含 `hcjg` 键、`pass` 维度 `closure_hours=0`、降级 `warn/medium/yellow` 维度）时 `parse_success=True` 且 `contract_valid=True`；
6. 展示文本中的机器术语（如 `status=warn`、`high_eligible`）被清洗，但 `extra.high_gate` 完整保留；
7. 每个维度均写入准确的 `extra.source_labels`（如 `progress_vs_nursing` -> `病程记录 / 护理记录`）；
8. `notifier.send_notification` 遇 `enabled=True` 但 `url=""` 的 webhook 渠道时不抛错、不写失败 `NotifyLog` 且只警告 1 次；
9. `scheduler` 触发 `ORA-12609` 重试前确实调用了 `reset_oracle_pool()`；
10. `nursing_record_adapter` 查询抛 `DatabaseError` 时 `cursor.close()` 与 `conn.close()` 100% 执行；
11. `qc_audit_catalog`：主值与别名均能解析到正确 `code`（如 `出院与病案首页核查` → `discharge_vs_frontpage`），目录文件缺失时返回空目录不抛错；
12. 解析含 `_meta` 与门控 `extra.source_labels` 的 V6.1 输出时，`workflow_meta` 被保留且已有 `source_labels` 未被覆盖。

---

## 三、验收与必跑验证命令

逐条执行并确保全部退出码为 0：
```powershell
.venv\Scripts\python.exe -m compileall app tests
.venv\Scripts\python.exe scripts\check_naming_convention.py
.venv\Scripts\python.exe -m pytest tests/test_wp01_dify_v6_contract_alignment.py tests/test_dify_consistency_workflow.py tests/test_dify_pusher.py tests/test_contract_validator_fault_20261011.py tests/test_dify_assembly_remediation_20261004.py tests/test_task12_dify_priority_wiring_standalone.py -q
.venv\Scripts\python.exe scripts\dify\verify_consistency_workflow.py
.venv\Scripts\python.exe scripts\run_gates_20260906.py --quick
```
最后按 `PROMPT-00` §四 产出 `review/065-wp01/{exec-log.md, DELIVERY.md}` 并登记 `开发起步包/01_统一修改记录.md` 与 `02_协作任务板.md`。
