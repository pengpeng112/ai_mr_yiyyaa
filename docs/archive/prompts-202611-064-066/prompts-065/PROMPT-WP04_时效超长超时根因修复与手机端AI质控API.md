# PROMPT-WP04 · 时效超长超时根因修复（25,983h/3,429条）与手机端「AI 质控」后端 API

> **所属总计划**：`docs/ACTIVE/065_DIFY_V6_ORDERS_QC_AND_MOBILE_UPGRADE_PLAN_20261123.md`  
> **前置必读**：开工前必须通读 `AGENTS.md` 与 `开发起步包/prompts-065/PROMPT-00_通用事实基线与勘误_必读.md`。  
> **预计工时**：约 2.5 小时（纯本地后端代码 + 单元测试，零生产写操作、零 Oracle DDL、零 Git 写操作）。

---

## 一、生产根因铁证（禁止猜测，直接按根因精准根治）

线上 2026-11-23 只读现场取证已查明手机端出现「已超时 25,983.1 小时 / 已超时未签 3,429 条 / 未登记姓名」的 4 个精确根因：
1. **70.7% 的 `OVERDUE` 事件所属患者早已出院**：`MED_TL_EVENT` 当前 3,437 条 `OVERDUE` 覆盖 1,799 位住院次，其中 **1,272 位（70.7%）已不在 `177 jhemr.pats_in_hospital`**（出院超 7 天后脱离 `scanner.py` 7 天扫描窗，永不再更新或闭环，超时小时数按 `now - deadline` 无限上涨）；
2. **`jhemr.pats_in_hospital` 残留历史已出院/僵尸行**：`jhemr_reader.list_inpatients()` 联查 `pat_visit` 时未滤除 `v.discharge_date_time IS NOT NULL`（线上实证 9 例已出院残留），且未标识超过 365 天的历史僵尸在院行（如 2023-12-06 入院、无管床医生、超时 25,983.1 小时的 1 例）；
3. **手机端 Tab 2「在院预警」把已出院旧账和 3 年前僵尸顶在首屏**：`/api/mobile/timeliness/events` 未按在院状态过滤，且默认 `ORDER BY deadline ASC` 把 2023 年记录永久置顶；`_remain_text()` 超过 48 小时仍以小时显示；
4. **`未登记姓名` 未回退 `jhemr.pat_master_index`**：历史僵尸记录不在 `V_QYBR` 中导致姓名空白（`177` 上 `aizk_user` 已核实拥有 `jhemr.pat_master_index` 只读权！）。

同时，本包为手机端新增 **「AI 质控」只读与轻量闭环后端 API**，统一挂在 **`/api/mobile/timeliness/ai-qc/*`** 前缀下 —— **天然穿过 `10.10.8.84:3000` Nginx 与外网前置机 `ydbi.sdent.com.cn` 既有代理白名单，零新增 Nginx/防火墙改造！**

### 允许修改的文件白名单
- `app/timeliness/jhemr_reader.py`
- `app/timeliness/scanner.py`
- `app/routers/timeliness.py`（仅扩展 `_patient_name_map` 可选兜底或共享小工具，**严禁改坏既有 PC 端端点返回契约**）
- `app/routers/mobile_timeliness.py`
- **新增测试**：`tests/timeliness/test_wp04_overdue_cleanup_and_mobile_ai_qc.py`
- 留痕：`review/065-wp04/{git_status_before.txt, exec-log.md, DELIVERY.md}`、`开发起步包/01_统一修改记录.md`、`开发起步包/02_协作任务板.md`

---

## 二、分步执行指令（严格按序）

### 步骤 1：现场保护与现状阅读
1. 创建 `review/065-wp04`，执行 `git status --short > review/065-wp04/git_status_before.txt`。
2. 通读 `app/timeliness/jhemr_reader.py`、`app/timeliness/scanner.py`、`app/routers/mobile_timeliness.py`、`app/routers/patient_qc.py`（核对患者汇总与详情的查询与 `orm_defer` 用法）、`tests/timeliness/test_mobile_timeliness_20261116.py`、`tests/timeliness/test_scanner.py`。

### 步骤 2：修复 `jhemr_reader.py`（在院读数防已出院脏行 + 历史事件批量对账辅助 + 姓名兜底）
1. **`list_inpatients()`**：
   - 在 `JOIN jhemr.pat_visit v` 后增加过滤条件 **`WHERE v.discharge_date_time IS NULL`**（拦截已出院却残留于 `pats_in_hospital` 的脏行！）；
   - 若现有单测 mock 了 SQL 文本，检查 `tests/timeliness/test_jhemr_reader.py` 并同步确认兼容。
2. **新增只读批量查患者出院状态方法 `list_visit_discharges(patient_visits)`**：
   - 复用 `_select_with_pairs`（每批 ≤ 500 对），从 `jhemr.pat_visit` 读取 `(patient_id, visit_id, admission_date_time, discharge_date_time, dept_discharge_from, doctor_in_charge_id)`；用于对脱离 7 天窗口的历史活跃 `TLEvent` 做只读核验！
3. **新增只读患者姓名兜底方法 `list_patient_names(patient_ids)`**：
   - 从 `jhemr.pat_master_index`（已验证 `aizk_user` 可读，缺权时捕获 `TimelinessPermissionMissing` 返回 `{}` 绝不阻断）按 `patient_id = ANY(%s)` 批量取 `patient_id, name`；仅当 `V_QYBR` 查不到姓名时作为兜底！

### 步骤 3：修复 `scanner.py`（已出院历史活跃事件自动对账收口 + 僵尸标记，**零改表 DDL**）
在 `TimelinessScanner` 每次扫描末尾新增轻量方法 **`reconcile_stale_active_events(snapshot, run_id, now)`**（默认每轮最多处理 200 对历史活跃住院次，防拖慢 5 分钟单 worker 扫描）：
1. 查本地 `MED_TL_EVENT` 中 `status IN ('OVERDUE', 'WARNING', 'PENDING')`、且 `(patient_id, visit_id)` **不在** 本轮 `snapshot["inpatients"]` 且 **不在** `snapshot["discharges"]`（即已滚出 7 天出院窗口）的事件；
2. 若 `self.reader` 支持 `list_visit_discharges` & `list_files`：
   - 批量查这些历史住院次的 `pat_visit.discharge_date_time` 与 `jhmr_file_index`；
   - **情况 A（文书其实早已补签完成）**：若存在符合对应规则的已审签文书（`file_flag != 'T'` 或有 `first_mr_sign_date_time`），更新事件状态为 `COMPLETED_LATE`（或按截止时间判 `COMPLETED_ON_TIME`）、填 `completed_at` 与 `matched_file_unique_id`，写 `TLEventHistory(reason="reconciled_after_discharge_window")`；
   - **情况 B（患者确实已出院但文书仍未补签）**：保持其业务状态不篡改考核历史，但在 `event.source_ref_json` 中写入（合并 JSON 不丢原字段）：
     ```json
     {"patient_discharged": true, "discharge_date_time": "2026-11-10T10:00:00", "frozen_overdue_minutes": 1234}
     ```
     仅当 `source_ref_json` 尚未标记 `patient_discharged=true` 时才写回（严守脏写节流红线，零重复 `UPDATE`！）。
   - **【S7 性能承接 · 消除 30 分钟 965 行刷写峰值与单 worker 争用】**：2026-11-24 S7 3 日实测 `timeliness_scan` 均值 84.7s、每 30 分钟仍刷写 965~1,347 行 `OVERDUE` 并争用单 worker 导致 `/stats/severity` 瞬时跳至 1.6s。请在 `_persist_results` 中增加防护：**若既有 `TLEvent.source_ref_json` 已含 `"patient_discharged": true` 且 `status` 未发生变化，不再随 `now` 递增刷写 `overdue_minutes`（直接沿用冻结值，零 UPDATE！）**，大幅降低每 30 分钟的 Oracle 写入尖峰！
3. **异常僵尸在院防护**：在 `snapshot["inpatients"]` 中，若某行 `admission_date_time` 距 `now` 超过 **180 天** 且 `doctor_in_charge_id` 为空，落台账时在 `source_ref_json` 标注 `"stale_zombie_admission": true`（供前端/手机端与正常在院预警区分，不破坏规则引擎纯函数契约）。
4. **必须兼容假 Reader（Mock）**：若测试注入的 FakeReader 未实现 `list_visit_discharges`，安全跳过收口逻辑不抛 `AttributeError`。

### 步骤 4：修复手机端 Tab 2「在院预警」展示口径、时长格式化与默认排序（`app/routers/mobile_timeliness.py`）
1. **友好超时时长 `_remain_text(deadline, now, *, frozen_at=None)`**：
   - 若事件已标记 `patient_discharged=true` 且有 `discharge_date_time`，支持计算到出院时刻（或保留标注“已出院时超时 X 天 Y 小时”），**不再无限按今天累加**；
   - 时长格式化升级：
     - `< 60 分钟` → `已超时 {m} 分钟` / `剩余 {m} 分钟`
     - `1 小时 ~ 48 小时` → `已超时 {h:.1f} 小时` / `剩余 {h:.1f} 小时`
     - **`>= 48 小时` → `已超时 {days} 天 {rem_hours} 小时`**（例如 `已超时 3 天 5 小时`，绝不再出现令人困惑的 `25983.1 小时`！超过 30 天另返回 `is_stale_long: true` 供界面灰标“历史滞留”）。
2. **`GET /api/mobile/timeliness/events` 增强（100% 向后兼容旧参数）**：
   - 新增可选参数：
     - `scope: str = Query("in_hospital", description="in_hospital|discharged_unclosed|all")`：
       - `in_hospital`（默认）：排除已标记 `patient_discharged=true` 及 `stale_zombie_admission=true` 的历史僵尸行（提示：由于 `source_ref_json` 为短文本列，在应用层/SQL `NOT LIKE '%"patient_discharged": true%'` 均兼容 SQLite 与 Oracle，且不触碰大 CLOB！）；
       - `discharged_unclosed`：仅看已出院未闭环历史项；
       - `all`：全部（兼容全量查账）。
     - `sort: str = Query("recent", description="recent|oldest")`：
       - **`recent`（默认）**：按 `TLEvent.deadline.desc(), TLEvent.id.desc()` —— 把**当前最新发生/近几天最紧急的真正在院超时**排在首屏最前面！
       - `oldest`：按 `TLEvent.deadline.asc(), TLEvent.id.desc()`（保留旧排序可选）。
   - 返回项新增字段：`is_discharged: bool`、`is_stale_long: bool`、`admission_year_mismatch: bool`（当 `t0` 非今年时为 `True`），便于手机端决定是否显示完整年份。
   - **姓名兜底**：当 `_patient_name_map` 返回空串时，尝试经 `jhemr_reader.list_patient_names` 兜底补全（异常静默降级）。
3. **`GET /api/mobile/timeliness/overview` 同步**：
   - `in_hosp_overdue` / `in_hosp_warning` / `in_hosp_applying` 口径与 `scope="in_hospital"` 对齐（排除已标记 `patient_discharged=true` / `stale_zombie_admission=true` 的历史僵尸行），并新增 `discharged_unclosed_overdue` 与 `ai_qc_high_pending`（近 7 天可见科室 AI 质控高危未闭环数，供手机端底部 AI 质控 Tab 显示红点角标！查询 `PushLog` 时**必须 `defer` 4 个 CLOB 且异常降级为 0**）。

### 步骤 5：新增手机端「AI 质控」后端 API（挂在 `app/routers/mobile_timeliness.py`）
全部接口复用 `require_mobile_view` 鉴权（兼容系统账号与 HIS 虚拟工号直登），**科室数据隔离严格遵循统一口径**：
- 写辅助函数 `_mobile_ai_qc_dept_names(db, current_user) -> list[str] | None`：
  - 若 `_is_his_virtual(current_user)`：返回 `[current_user.dept_name]`（HIS 虚拟身份仅看本人所属科室，绝不越权看全院！若无科室名则返回 `[]` fail-closed）；
  - 否则复用 `app.services.dept_visibility.visible_dept_names(db, current_user)`（与 PC 端 `data_scope` 100% 统一：`None`=全院、`list[str]`=授权科室列表、`[]`=无权限）。
- **严守 Oracle CLOB 性能红线**：查询 `PushLog` 列表/统计时**必须** `.options(orm_defer(PushLog.ai_result), orm_defer(PushLog.request_json), orm_defer(PushLog.response_json), orm_defer(PushLog.mr_text))`！

新增以下 4 个接口（全部在 `/api/mobile/timeliness/ai-qc/...` 下）：
1. **`GET /api/mobile/timeliness/ai-qc/summary`**（参数：`days: int = Query(7, ge=1, le=90)`, `dept: str | None = None`）：
   - 返回当前用户可见科室范围内近 N 天 `status == 'success'` 的汇总：`high_patients`（高危患者数）、`medium_patients`（中危患者数）、`low_patients`、`total_patients`、`pending_feedback_count`（待闭环高/中危数）、`rectified_count`（已整改数）、`by_audit_type: [{code, name, high, medium, total}]`。
2. **`GET /api/mobile/timeliness/ai-qc/patients`**（参数：`severity: str = Query("focus", description="focus|high|medium|low|all")`, `audit_type_code: str | None = None`, `dept: str | None = None`, `keyword: str | None = None`, `days: int = Query(30, ge=1, le=180)`, `page: int = Query(1, ge=1)`, `limit: int = Query(20, ge=1, le=50)`）：
   - 按 `(patient_id, visit_number)` 聚合最新一次有效质控结果；`severity="focus"` 表示 `high` + `medium`（默认让医生一眼看到真正需要处理的问题！）；
   - 按风险最高优先（`high > medium > low`）+ `push_time DESC` 排序分页；
   - 每条返回：`patient_id`, `visit_number`, `patient_name`, `admission_no`, `dept`, `severity`, `severity_label`（高危/中危/低危）, `latest_push_time`, `overall_conclusion`（经人话清洗）, `audit_types: [{code, name, severity}]`, `issue_count`, `feedback_status`, `feedback_status_label`（待处理/已知晓/已整改/已关闭）。
3. **`GET /api/mobile/timeliness/ai-qc/patients/{patient_id}`**（参数：`visit_number: str | None = None`）：
   - 先校验该患者所属科室是否在 `_mobile_ai_qc_dept_names` 内（不在直接 `403` 防止跨科越权遍历！）；
   - 返回适合手机端清晰阅读的详情结构：
     - `patient`: `{patient_id, visit_number, patient_name, admission_no, dept, doctor_name}`
     - `summary`: `{high_count, medium_count, low_count, overall_conclusion, overall_qc_summary}`
     - `issues`: 列表（高危在前、中危次之、再其余），每项含 `push_log_id`, `audit_type_code`, `audit_type_name`, `dimension_code`, `dimension_name`, `status`, `severity`, `severity_label`, `issue_summary`, `recommendation`, `source_a_label`, `source_b_label`, `medical_evidence: list[str]`, `nursing_evidence: list[str]`, `feedback_status`, `feedback_status_label`；
     - `can_feedback`: `bool`（非 HIS 虚拟身份且具备常规登录身份或质控权限为 `True`，HIS 虚拟身份默认 `False` 保持只读）。
4. **`POST /api/mobile/timeliness/ai-qc/feedback`**（Body：`{push_log_id: int, action: Literal["acknowledged", "rectified", "closed"], reason: str = ""}`）：
   - 仅非 HIS 虚拟身份且目标 `PushLog` 在本人可见科室范围内才允许提交；
   - 写入/更新 `QCFeedback` + `QCFeedbackHistory`（复用既有状态流转语义，与 PC 端 `patient_qc.py` 闭环一致），返回 `{"ok": true, "status": action, "status_label": ...}`。

### 步骤 6：编写全面单测（`tests/timeliness/test_wp04_overdue_cleanup_and_mobile_ai_qc.py`）
至少覆盖 10 个核心用例：
1. `jhemr_reader.list_inpatients` SQL 明确含 `v.discharge_date_time IS NULL`；
2. `scanner.reconcile_stale_active_events` 对已补签出院患者自动转 `COMPLETED_LATE`，对未补签已出院患者写入 `patient_discharged=true` 且二次扫描零脏写；
3. `_remain_text` 对 25,983 小时输出 `已超时 1082 天 15 小时` 而不是小时小数，且对冻结出院事件停止增长；
4. `/api/mobile/timeliness/events` 默认 `scope=in_hospital` 排除已出院历史事件、`sort=recent` 按最新超时优先排序，`scope=all` 仍能查出全部；
5. `/api/mobile/timeliness/overview` 返回 `ai_qc_high_pending` 与净化的 `in_hosp_overdue`；
6. `/api/mobile/timeliness/ai-qc/summary` 与 `/patients` 正确按科室可见性隔离（admin 看全院、普通用户/HIS 虚拟身份仅看本科室，跨科查详情返回 `403`）；
7. `/api/mobile/timeliness/ai-qc/patients/{patient_id}` 返回精准动态 `source_a_label`/`source_b_label`（含第 7 类医嘱）且不触发 CLOB 列表加载；
8. `/api/mobile/timeliness/ai-qc/feedback` 正常落库 `QCFeedback` 并拒绝 HIS 虚拟身份（403）及跨科 `push_log_id`（403）。

---

## 三、验收与必跑验证命令

```powershell
.venv\Scripts\python.exe -m compileall app tests
.venv\Scripts\python.exe -m pytest tests/timeliness/test_wp04_overdue_cleanup_and_mobile_ai_qc.py tests/timeliness/test_mobile_timeliness_20261116.py tests/timeliness/test_scanner.py tests/timeliness/test_jhemr_reader.py tests/timeliness/test_api_timeliness.py -q
.venv\Scripts\python.exe scripts\run_gates_20260906.py --quick
```
按 `PROMPT-00` §四 产出 `review/065-wp04/` 留痕与登记。
