# PROMPT-WP05R · `065` 计划 `WP-01 ~ WP-05` 独立走查 6 项缺陷集中修复

> **所属总计划**：`docs/ACTIVE/065_DIFY_V6_ORDERS_QC_AND_MOBILE_UPGRADE_PLAN_20261123.md`  
> **前置背景**：`WP-01 ~ WP-05` 本地已交付并通过 `--full` 门禁，`WP-06` 只读阶段已产出 `review/065-wp06/{HANDOVER_20261125.md, COMPLETION_STATUS_20261125.md}`。在进入 `WP-06` 生产写阶段（S1/S2/S3 执行/S4）前，主控 AI 对 `WP-01 ~ WP-05` 源码及 `COMPLETION_STATUS_20261125.md` 进行了全量独立核查，确认 **6 项必须在生产发布前修复的代码缺陷** 及 **4 项交接/发布清单纠偏**。  
> **安全红线**：纯本地代码修复与测试验证，**零生产写入、零容器重启、零 Git 写操作（禁 `commit/push/reset/checkout --`）**；严禁触碰工作区既有未提交改动。

---

## 〇、主控对 `COMPLETION_STATUS_20261125.md` 的复核裁定与交接纠偏（必读）

1. **`WP-05` 越界根修 3 个测试文件（`COMPLETION_STATUS` §五 #8）——主控复核裁定【全部通过，保留勿回退】**：
   - 经逐行 `git diff` 核验：`test_mobile_his_empno_20261117.py`（缓存版本同步 `20261123a`）、`test_relation_policy.py`（补第 7 类）、`test_wp01_perf_and_overview.py`（3 处桩补 `patient_id/visit_id`）均属于行为升级后的合理断言同步，零削弱，**确认保留**。
2. **【纠偏 A · 防 S2 发布漏件】`app/services/qc_audit_catalog.json` 必须纳入 S2 发布清单**：
   - `review/065-wp06/md5_diff_report.txt` 只比对了 `*.py` 文件，导致 `COMPLETION_STATUS` §四.2 / `HANDOVER` §五 S2 的发布清单**漏掉了非 `.py` 核心文件 `app/services/qc_audit_catalog.json`**！若漏传该文件，容器启动后 `qc_audit_catalog.py` 会报 `FileNotFoundError` 降级为空目录，全站中文类型名与双栏标签失效。
   - 另核实：`md5_diff_report.txt` 的 36 个 `.py` 差异中有 18 个为 `064` 既有文件在 Windows CRLF 与容器 LF 下的纯换行符差异；实际 `065` 新增/修改的 `app/` 文件仅 20 个 `.py` + 1 个 `.json`。本包交付报告 `review/065-wp05r/DELIVERY.md` 中需单独附上一份**精确的 S2 待发布文件清单（显式包含 `app/services/qc_audit_catalog.json`）**。
3. **【纠偏 B · S3-A 盘点口径预警】必须先完成本包修复 2（P0-2）再进 S2 / S3-A**：
   - `COMPLETION_STATUS` §三 中的 `has_doc=0 / no_doc=5,576` 仅统计了应用库 `MED_TL_EVENT.MATCHED_FILE_UNIQUE_ID`，未区分为“真正在院”与“已出院”，也未查 177 文书表；若不先修好 P0-2（`scanner.py` 按 `target_json` 调用 `find_completion` 匹配目标文书），S2/S3-A 上线后 `reconcile_stale_active_events` 会把大量仅写过《入院记录》的已出院患者误判为已完成《出院记录》/《首次查房》！
4. **【纠偏 C · Git 与 S3-C 事实勘误】**：
   - 经 `git log -n 1 --stat` 核实：`064` S6 的 6 个 `prearchive_service/` 文件已于 commit `a787c7d` 提交入库，工作区 `prearchive_service/` 当前为 **0 改动**；本包收尾更新 `开发起步包/02_协作任务板.md` 时顺手把底部“工作区未提交改动”里过时的 `prearchive_service/ 6 文件` 描述更正为真实状态。
   - S3-C 复核生产 `notify.channels` 时须检查嵌套字段 **`channel["config"]["url"]`**（而非顶层 `channel["url"]`），S2 上线后持续验证 S7 的 392 次 `app.notifier` 报错归零。

---

## 一、允许修改的文件白名单

1. `config/config.json.template`（修 P0-1：`orders_vs_progress_nursing.sources.orders` SQL 关联 `jhemr.v_qybr a` 并输出 `visit_number`）
2. `app/services/scheduler_run_modes.py`、`app/services/orders_payload_builder.py`（修 P0-1：daily 模式对 `orders` 源同时注入 `a."出院日期" IS NULL` 与 `o.*` 有效医嘱窗口；`mr_text` 头部直接嵌入 `source_status` JSON 行与 Dify V6.1 门控双保险对齐）
3. `app/timeliness/scanner.py`（修 P0-2：`reconcile_stale_active_events` 按事件所属 `TLRuleVersion` 调用权威 `find_completion` 匹配目标文书，严禁把入院记录误判为出院记录/查房已完成）
4. `app/routers/mobile_timeliness.py`（修 P1-3、P1-4、P2-6：AI 质控 4 处查询补 `apply_current_result_filter` + `discharge_dept` 科室兼容；`can_feedback` 与 `POST /ai-qc/feedback` 补角色反馈写权限校验拦截纯只读 `timeliness_reader`；`/events` `sort` 兼容 `"overdue"` 别名）
5. `frontend/src/features/quality/components/PatientQcDetailView.vue`（修 P1-5：`scrollToIssue` 兼容 `issue-card-${key}` DOM ID 并自动切 `issueMode` 确保定位与闪烁生效）
6. `static/templates/mobile/timeliness_h5.html`、`static/scripts/mobile/timeliness_h5.js`（修 P2-6：「超时最久」按钮与高亮状态统一用 `'oldest'`；AI 质控科室胶囊显示当前已选科室名并在 `aiDeptSheet` 增加科室搜索框）
7. 测试文件（更新/新增回归断言，严禁削弱既有断言）：
   - `tests/test_wp02_orders_qc_pipeline.py`
   - `tests/timeliness/test_wp04_overdue_cleanup_and_mobile_ai_qc.py`
   - `frontend/tests/unit/patient-qc-human-display.test.ts`
   - `frontend/tests/unit/mobile-h5-render.test.ts`
8. 留痕文件：`review/065-wp05r/{git_status_before.txt, exec-log.md, DELIVERY.md}`、`开发起步包/01_统一修改记录.md`、`开发起步包/02_协作任务板.md`

---

## 二、6 项缺陷根因与精确修复指令（严格按序执行）

### 开工前现场保护
1. 创建 `review/065-wp05r/`，执行 `git status --short > review/065-wp05r/git_status_before.txt`。

---

### 修复 1（P0-1）：第 7 类医嘱 `orders` 源 SQL 关联 `jhemr.v_qybr a` 并补齐 `visit_number`（防 `ORA-00904` 与 100% 丢包）

- **缺陷根因**：
  1. `oracle_client._build_oracle_dept_filter()` 会把 `{dept_filter}` 展开为 `a."所在科室编码" IN (...)` 或 `a."所在科室名称" IN (...)`；`scheduler_run_modes.py` 出院终末会注入 `AND a."出院日期" >= ...`。原模板 SQL 写的是 `FROM HIS.ORDERS a`，`HIS.ORDERS` 无任何中文列，生产运行必报 `ORA-00904`！
  2. `source_field_contract.py` 强制要求 `REQUIRED_GROUP_KEYS = ("patient_id", "visit_number")`；原模板 SQL 只选了 `a.VISIT_ID AS visit_id` 未选 `visit_number`，经 `normalize_source_record` 校验会 100% 报 `missing_group_fields:visit_number` 被整批静默丢弃！
- **精确改法**：
  1. 在 `config/config.json.template` 的 `orders_vs_progress_nursing.sources.orders.query_sql` 中，改为以 `jhemr.v_qybr a` 为主表别名 `a`、`HIS.ORDERS o` 为医嘱表别名 `o`（同时兼容 `execute_with_view_compat` 视图降级）：
     ```sql
     SELECT
         a."患者ID" AS patient_id,
         a."次数" AS visit_number,
         o.VISIT_ID AS visit_id,
         a."住院号" AS admission_no,
         a."患者姓名" AS patient_name,
         a."所在科室名称" AS dept,
         o.ORDER_NO AS order_no,
         o.ORDER_SUB_NO AS order_sub_no,
         o.REPEAT_INDICATOR AS repeat_indicator,
         o.ORDER_CLASS AS order_class,
         o.ORDER_CODE AS order_code,
         o.ORDER_TEXT AS order_text,
         o.DOSAGE AS dosage,
         o.DOSAGE_UNITS AS dosage_units,
         o.ADMINISTRATION AS administration,
         o.FREQUENCY AS frequency,
         o.START_DATE_TIME AS start_time,
         o.STOP_DATE_TIME AS stop_date_time,
         o.ENTER_DATE_TIME AS enter_date_time,
         o.ORDER_STATUS AS order_status,
         o.STOP_FLAG AS stop_flag,
         o.ORDERING_DEPT AS ordering_dept,
         o.DOCTOR AS doctor,
         o.STOP_DOCTOR AS stop_doctor,
         o.PERFORM_RESULT AS perform_result,
         o.SKIN_DATE AS skin_date,
         o.LIMIT_CLASS AS limit_class,
         o.SPECIAL_RESISTANCE_FLAG AS special_resistance_flag,
         o.URGENT AS urgent,
         o.DRUG_BILLING_ATTR AS drug_billing_attr
     FROM jhemr.v_qybr a
     JOIN HIS.ORDERS o
       ON o.PATIENT_ID = a."患者ID"
      AND o.VISIT_ID = a."次数"
     WHERE {dept_filter}
       AND o.ORDER_STATUS IN ('2', '3', '6')
       AND o.ORDER_CLASS NOT IN ('C', 'D', 'B', 'G')
       AND o.ENTER_DATE_TIME >= TO_DATE(:query_date, 'yyyy-mm-dd') - 7
       AND o.ENTER_DATE_TIME < TO_DATE(:query_date, 'yyyy-mm-dd') + 1
     ORDER BY a."患者ID", a."次数", o.START_DATE_TIME
     ```
  2. 在 `app/services/scheduler_run_modes.py` 的 `_convert_for_inpatient_mode`（`code == "orders_vs_progress_nursing"` 分支）中，识别表别名（若 SQL 含 `JOIN HIS.ORDERS o` 则医嘱别名为 `o` 且 `a` 为 `v_qybr`，否则回退 `a`）：
     - 当含 `jhemr.v_qybr a` 时注入 `AND a.出院日期 IS NULL` 以及 `(o.STOP_DATE_TIME IS NULL OR o.STOP_DATE_TIME >= TO_DATE(:query_date, 'yyyy-mm-dd') OR o.ENTER_DATE_TIME >= TO_DATE(:query_date, 'yyyy-mm-dd') OR o.START_DATE_TIME >= TO_DATE(:query_date, 'yyyy-mm-dd'))`；
  3. 在 `app/services/orders_payload_builder.py` 的 `build_orders_progress_nursing_payload` 中，将 `source_status` 构造提前到 `mr_text` 拼接前，并在 `header_lines` 末尾追加两行：
     ```python
     header_lines.append("【数据源完整性 source_status】")
     header_lines.append(json.dumps(source_status, ensure_ascii=False))
     ```
     使发给 Dify 的 `mr_text` 文本自身直接携带机器精确计算的 `source_status` JSON（与 Dify V6.1 `orders_prefilter.js`、`gate_core.js` 的 `required_source_groups` / `optional_source_dims` 形成双保险闭环！）。
  4. 在 `tests/test_wp02_orders_qc_pipeline.py` 中：
     - 更新 `test_scheduler_run_modes_conversions_and_warnings` 对齐 `jhemr.v_qybr a JOIN HIS.ORDERS o`；
     - **新增断言**：用模板 SQL 选出的字段构造一条医嘱 dict 喂给 `normalize_source_record("orders", record, {}, "2026-11-24")`，断言 `errors == []` 且 `canonical["patient_id"]`、`canonical["visit_number"]` 均非空；同时断言 `mr_text` 中包含 `"【数据源完整性 source_status】"` 与 `"\"discharge_present\": false"`！

---

### 修复 2（P0-2）：`reconcile_stale_active_events` 必须按规则 `target_json` 匹配目标文书（防跨文书张冠李戴误结案）

- **缺陷根因**：`app/timeliness/scanner.py` 当前的 `_has_signed_file(files)` 未检查规则的 `target_json`（`mr_class`、标题关键词等），只要该住院次有任何一份已签文书（例如每个病人必有的《入院记录》），就会把该病人欠缺的《出院记录》或《主治首次查房》`OVERDUE` 事件全部错误转成 `COMPLETED_LATE`！
- **精确改法**：
  1. 在 `app/timeliness/scanner.py` 中导入权威匹配器：
     ```python
     from app.timeliness.engine.matchers import (
         COMPLETION_BASIS_FIRST_SIGN,
         find_completion,
     )
     from app.timeliness.engine.evaluate import REQUIRE_TIME_GE_T0_DEFAULTS
     ```
  2. 在 `reconcile_stale_active_events` 中预加载涉及的 `TLRuleVersion` 映射（按 `event.rule_version_id`，若为空则按 `event.rule_code` 取当前版本）：
     - 若能取到 `version` 且 `version.target_json` 非空（解析后有匹配条件）：调用 `find_completion(files_for_pair, target=version.target_json, completion_basis=version.completion_basis or COMPLETION_BASIS_FIRST_SIGN, t0=event.t0, require_time_ge_t0=REQUIRE_TIME_GE_T0_DEFAULTS.get(version.trigger_type, False), staff_titles=snapshot.get("staff_title_map") or {})`；
     - 仅当 `find_completion` 返回非 `None` 的 `CompletionResult` 时，才判定为情况 A（已补签目标文书），取 `completion.completed_at` 与 `completion.file_unique_id` 转 `COMPLETED_LATE` / `COMPLETED_ON_TIME`；
     - 若该患者只有不匹配 `target_json` 的其他已签文书（例如事件规则是 `FIRST_COURSE` 首次病程，但患者只有 `mr_class="EMR09.00.01"` title=`"入院记录"`），`find_completion` 返回 `None`，**必须走情况 B（标 `patient_discharged=true` 冻结，绝不转 `COMPLETED_LATE`）**！
  3. 在 `tests/timeliness/test_wp04_overdue_cleanup_and_mobile_ai_qc.py` 中：
     - 确保 `test_reconcile_case_a_signed_file_completes_late_with_history` 的测试文书带上匹配 `FIRST_COURSE` 种子规则 `target_json` 的 `mr_class: "EMR10.00.01"` 与 `topic: "首次病程记录"`；
     - **新增回归测试 `test_reconcile_unrelated_signed_file_does_not_false_complete`**：事件规则为 `FIRST_COURSE`，患者已出院且只有已签名的《入院记录》（`mr_class="EMR09.00.01", topic="入院记录", first_mr_sign_date_time=非空`），断言对账后该事件**走情况 B 冻结（`status == "OVERDUE"` 且 `patient_discharged is True`），绝不被误判为 `COMPLETED_LATE`**！

---

### 修复 3（P1-3）：手机端 AI 质控 4 处查询补齐 `apply_current_result_filter` 与 `discharge_dept` 科室过滤

- **缺陷根因**：`app/routers/mobile_timeliness.py` 中 `_ai_qc_high_pending_count`、`mobile_ai_qc_summary`、`mobile_ai_qc_patients`、`mobile_ai_qc_patient_detail` 仅过滤了 `PushLog.status == "success"`，未过滤已被重推/终末替代的旧版本（`superseded_by IS NOT NULL`）和契约校验失败行（`contract_valid == 0`），且 `_apply_ai_qc_dept_filter` 未兼容 `PushLog.discharge_dept`。
- **精确改法**：
  1. 在 `app/routers/mobile_timeliness.py` 导入 `from sqlalchemy import or_` 与 `from app.services.current_result_filter import apply_current_result_filter`；
  2. 在 `_ai_qc_high_pending_count`、`mobile_ai_qc_summary`、`mobile_ai_qc_patients`、`mobile_ai_qc_patient_detail` 的 `PushLog` 查询上统一调用 `query = apply_current_result_filter(query)`；
  3. 将 `_apply_ai_qc_dept_filter(query, names)` 中的 `query.filter(PushLog.dept.in_(names))` 升级为：
     ```python
     return query.filter(or_(PushLog.dept.in_(names), PushLog.discharge_dept.in_(names)))
     ```
     并在 `mobile_ai_qc_patient_detail` 与 `mobile_ai_qc_feedback` 的单条科室越权校验中，允许 `row_dept in names or str(row.discharge_dept or "").strip() in names`。
  4. 在 `test_wp04_overdue_cleanup_and_mobile_ai_qc.py` 新增断言：被 `superseded_by=999` 或 `contract_valid=0` 的高危 `PushLog` 不会计入 `/overview` 的 `ai_qc_high_pending`、`/ai-qc/summary` 和 `/ai-qc/patients`。

---

### 修复 4（P1-4）：手机端 AI 质控反馈闭环补齐角色权限校验（拦截纯只读 `timeliness_reader`）

- **缺陷根因**：全院同步的 2,380 名员工默认角色为只读 `timeliness_reader`（仅 `timeliness_view` 权限）。当前 `mobile_ai_qc_patient_detail` 对所有非 HIS 虚拟身份均返回 `can_feedback=True`，且 `POST /api/mobile/timeliness/ai-qc/feedback` 未检查写权限，导致只读查看员也能直接把高危质控标为已整改/关闭并抑制推送。
- **精确改法**：
  1. 在 `app/routers/mobile_timeliness.py` 新增权限判定函数：
     ```python
     _AI_QC_FEEDBACK_PERMS = {
         "create_feedback", "edit_feedback", "approve_feedback",
         "timeliness_admin", "timeliness_approve",
     }

     def _can_submit_ai_qc_feedback(db: Session, current_user: User) -> bool:
         if _is_his_virtual(current_user):
             return False
         role_name = _get_user_role(current_user.id, db)
         if role_name == "admin":
             return True
         user_perms = set(_get_user_permissions_list(current_user.id, db) or [])
         return bool(user_perms & _AI_QC_FEEDBACK_PERMS)
     ```
  2. `mobile_ai_qc_patient_detail` 返回 `"can_feedback": _can_submit_ai_qc_feedback(db, current_user)`；
  3. `mobile_ai_qc_feedback` 入口处校验：若 `not _can_submit_ai_qc_feedback(db, current_user)`，抛出 `HTTPException(status_code=403, detail="requires feedback or timeliness approve permission")`；
  4. 在 `test_wp04_overdue_cleanup_and_mobile_ai_qc.py` 中：
     - 新增/验证仅拥有 `timeliness_view` 权限的只读用户访问详情时 `can_feedback is False`，调用 `POST /ai-qc/feedback` 返回 `403`；
     - 给需要测试跨科 `403` 或正常反馈的角色赋予 `edit_feedback` 或 `timeliness_approve` 权限以验证科室隔离与写权限双层守卫。

---

### 修复 5（P1-5）：PC 端 `PatientQcDetailView.vue`「核心问题速览」点击定位 DOM ID 对齐

- **缺陷根因**：`buildFocusBulletPoints` 生成的 `bullet.key` 为 `${push_log_id}-${dimension_code}`，而卡片 DOM `:id="issueDomKey(issue)"` 为 `issue-card-${push_log_id}-${dimension_code}`。`scrollToIssue(bullet.key)` 调 `document.getElementById(key)` 因缺 `issue-card-` 前缀恒为 `null`，点击定位与高亮完全不触发。
- **精确改法**：
  1. 保持 `buildFocusBulletPoints` 返回的 `key` 格式不变（兼容既有单测 `expect(bullets[0].key).toBe('9-allergy')`）；
  2. 修改 `frontend/src/features/quality/components/PatientQcDetailView.vue` 的 `scrollToIssue(key: string)`：
     ```ts
     function scrollToIssue(key: string): void {
       const domId = key.startsWith('issue-card-') ? key : `issue-card-${key}`
       const target = document.getElementById(domId) || document.getElementById(key)
       if (!target) return
       target.scrollIntoView({ behavior: 'smooth', block: 'start' })
       flashKey.value = domId
       window.setTimeout(() => {
         if (flashKey.value === domId) flashKey.value = ''
       }, 1200)
     }
     ```
  3. 在 `frontend/tests/unit/patient-qc-human-display.test.ts` 新增断言：验证 `scrollToIssue` 将 `bullet.key` 映射为 `issue-card-${key}` 查找 DOM 并设置 `flashKey`。

---

### 修复 6（P2-6）：企微手机端 H5「超时最久」排序 400 修复与 AI 质控科室抽屉搜索增强

- **缺陷根因**：`static/templates/mobile/timeliness_h5.html` 第 197 行写成了 `@click="setEvtSort('overdue')"`，而后端 `/api/mobile/timeliness/events` 仅接受 `sort in ("recent", "oldest")`，点击会报 `400 invalid sort: overdue`。此外 AI 质控 Tab 的科室筛选按钮未显示当前已选科室名称，且 `aiDeptSheet` 抽屉缺少科室搜索框。
- **精确改法**：
  1. `static/templates/mobile/timeliness_h5.html` 第 197 行改为：
     ```html
     <button class="pill" :class="{ on: evtFilter.sort === 'oldest' }" @click="setEvtSort('oldest')">超时最久</button>
     ```
     同时在后端 `app/routers/mobile_timeliness.py` 的 `mobile_events` 中将 `if sort_text in ("oldest", "overdue"):` 均视为 `oldest`（前后端双保险）。
  2. `static/templates/mobile/timeliness_h5.html` 第 341 行 AI 质控科室胶囊改为：
     ```html
     <button class="pill" @click="aiDeptSheet = true">▾ 科室<span v-if="aiDeptName">：{{ aiDeptName }}</span></button>
     ```
     并在 `aiDeptSheet`（第 433-444 行）内增加科室搜索框（绑定 `aiDeptSheetKeyword`，列表遍历 `filteredAiDeptOptions`），在 `static/scripts/mobile/timeliness_h5.js` 的 `state` 中补 `aiDeptSheetKeyword: ''`，并将 `filteredAiDeptOptions` 改为读取 `this.aiDeptSheetKeyword`。
  3. 同步将 `timeliness_h5.html` 中的静态资源版本号及 `tests/timeliness/test_mobile_his_empno_20261117.py`、`frontend/tests/unit/mobile-h5-render.test.ts` 保持一致（或维持 `?v=20261123a` 不变以免触发额外版本号硬编码改动）。

---

## 三、验收与必跑验证命令（全部退出码必须为 0）

```powershell
.venv\Scripts\python.exe -m compileall app tests scripts
.venv\Scripts\python.exe scripts\check_naming_convention.py
.venv\Scripts\python.exe scripts\check_documentation_20261002.py
.venv\Scripts\python.exe scripts\dify\verify_consistency_workflow.py
.venv\Scripts\python.exe -m pytest tests/test_wp01_dify_v6_contract_alignment.py tests/test_wp02_orders_qc_pipeline.py tests/timeliness/test_wp04_overdue_cleanup_and_mobile_ai_qc.py tests/timeliness/test_mobile_his_empno_20261117.py tests/test_dify_consistency_workflow.py -q
cd frontend
npm run typecheck
npm run test:unit
npm run build
cd ..
.venv\Scripts\python.exe scripts\run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json
git diff --check
```

完成后产出 `review/065-wp05r/{git_status_before.txt, exec-log.md, DELIVERY.md}`（`DELIVERY.md` 必须附带核实后的 **S2 精确发布文件清单，显式列出 `app/services/qc_audit_catalog.json`**，并注明 `prearchive_service/` 早在 `a787c7d` 已入库），并在 `开发起步包/01_统一修改记录.md` 末尾追加一行、更新 `开发起步包/02_协作任务板.md`（同步修正底部过时的 `prearchive_service/` 未提交提示）后汇报，等待 `WP-06` 生产上线阶段指令。
