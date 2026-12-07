# PROMPT-00 · `068` 高危定向复跑闭环与无厂商 JHEMR 提醒通用基线与交付红线（每包必读）

> **适用范围**：`开发起步包/prompts-068/PROMPT-WP01 ~ WP04` 全部 4 个研发工作包的**最高前置约束**。  
> **冲突裁定规则**：`仓库真实代码 > AGENTS.md > 本文件（PROMPT-00）> 具体工作包（PROMPT-WP0x）`。发现行号偏移或函数签名细微变化时，以当前代码为准并在 `EXEC_LOG.md` 与 `DELIVERY.md` 的「偏差说明」中如实记录，**严禁猜测编造**。

---

## 一、六大不可触碰的死红线

1. **零生产写入 & 默认全关**：
   - 严禁连接生产 `10.10.8.84` / `10.10.8.216` / `10.10.8.177` 执行任何 `INSERT/UPDATE/DELETE/DDL/GRANT` 或容器重启。
   - 新增的所有运行期开关（`high_risk_recheck.enabled`、`high_risk_recheck.emr_poll_enabled`、`jhemr_projection.enabled`）**默认值必须严格为 `False`**，确保开关关闭时系统 100% 保持既有行为零回归。
   - **绝对不触碰、不修改** `review/jhemr-fileverify-056/` 下的冻结 v4 候选包与执行器，也不触碰 `prompts/一致性核查正式版V6.yml`、`prompts/一致性核查正式版V5.yml`、`app/services/qc_audit_catalog.json`、`prearchive_service/` 下任何文件！
2. **严守预检物理隔离**：`prearchive_service/` 与主应用 `app/` 禁止互相 `import`。本系列（`068`）不改 `prearchive_service/`。
3. **保护工作区既有他人未提交改动**：开工先运行 `git status --short`、`git diff --stat` 记录现场；严禁回滚、覆盖或清理与本包白名单无关的未提交改动。
4. **零 Git 写操作 & 零新第三方依赖**：严禁执行 `git add/commit/push/reset/clean/checkout --`；严禁 `pip install` / `npm install`。Python 固定使用 `.venv\Scripts\python.exe`（3.11）。
5. **零 PHI / 零密钥落盘**：所有测试夹具、日志、文档、回执禁止出现真实患者姓名、住院号、真实 6 位+ 患者 ID、手机号、身份证、Dify `app-*` API Key、数据库口令、`SECRET_KEY`、`Bearer <真token>`。
6. **严禁跳过测试或削弱既有断言**：交付前必须按白名单跑完定向 `pytest` / `vitest` / 门禁检查；同类失败连续 3 次无新证据立即触发 **3-Strike 熔断**，停止重试并在 `EXEC_LOG.md` 如实记录阻塞原因、已尝试动作与最小下一步。

---

## 二、已核验的代码事实锚点（开工直接对照，禁止臆造）

### 2.1 数据库模型与手工迁移铁律（无 Alembic）
- 模型定义：`app/models.py`
  - `PushLog`（`__tablename__ = _table_name("push_log")`，Oracle 映射 `MED_PUSH_LOG`）：含 `id`, `push_time`, `patient_id`, `visit_number`, `audit_type_code`, `source_record_key`, `dept`, `status`, `pushed_flag`, `reviewed_flag`, `manual_override`, `audit_run_mode`, `superseded_by`, `superseded_at`, `severity`, `alert_level`，以及 **4 个大 CLOB**（`mr_text`、`ai_result`、`request_json`、`response_json`——列表/聚合查询必须 `orm.defer()`！）。
  - `QCFeedback`（`__tablename__ = _table_name("qc_feedback")`）：现存列含 `id`, `push_log_id`, `dept_id`, `severity`, `status`（`pending`/`acknowledged`/`rectified`/`closed`）, `assigned_to`, `feedback_text`, `is_viewed`, `viewed_at`, `view_count`, `rectification_clicked`, `rectification_clicked_at`, `suppress_ai_push`, `rectification_text`, `rectification_date`, `created_by`, `created_at`, `updated_at`。
  - `QCFeedbackHistory`（`__tablename__ = _table_name("qc_feedback_history")`）：含 `id`, `feedback_id`, `old_status`, `new_status`, `changed_by`, `change_reason`, `created_at`。
- **迁移铁律**：`app/database.py` 同时支持 SQLite 和 Oracle：
  - 新增表或列时，**必须同时更新**：① `app/models.py`；② `app/database.py` 中的 `_migrate_*`（SQLite `ALTER TABLE` + Oracle `ALTER TABLE`，注意 Oracle 布尔列用 `NUMBER(1) DEFAULT 0`，时间列用 `TIMESTAMP NULL`，字符串用 `VARCHAR2(N)`，若有 `CLOB/Text` 列放模型末尾且**本计划禁止新增大 CLOB**）；③ `app/database.py` 中的 `_verify_required_schema()` 必选表/列清单；
  - Oracle SQL 禁忌：禁 `FETCH FIRST`；布尔列 SQL 过滤用 `== True`/`== False`（禁 `.is_(True)`）；严禁写 `col != ""`（Oracle 视 `""` 为 `NULL`，改在 Python 侧或用 `isnot(None)` 判断）。

### 2.2 既有反馈闭环与提醒入口（全仓共 5 处关键点）
1. `app/routers/qc_feedback.py`：
   - `PUT /api/qc-feedback/{feedback_id}`（`update_feedback`）
   - `POST /api/qc-feedback/{feedback_id}/rectify`（`submit_rectification`）
2. `app/routers/patient_qc.py`：
   - `POST /api/patient-qc/feedback/quick-action`（`feedback_quick_action`，注意保留并核查权限边界，勿放宽权限）
3. `app/routers/mobile_timeliness.py`：
   - `POST /api/mobile/timeliness/ai-qc/feedback`（已有 `_can_submit_ai_qc_feedback` 权限守卫，必须保留）
4. `app/routers/jhemr_integration.py`：
   - `GET /api/integrations/jhemr/ai-reminders`（走 `_verify_request` + `jhemr_ai_reminder.enabled` + `JhemrReminderPolicy`）
5. `app/services/push_skip_policy.py`：
   - `get_skip_reason(..., replace_current=False, allow_rectified=False)`：常规推送在 `QCFeedback.suppress_ai_push==True` 且 `status=="rectified"` 时返回 `rectified_suppressed`；定向复跑必须显式传 `replace_current=True, allow_rectified=True`。

### 2.3 既有单病例推送、EMR 只读与调度锁能力（必须复用，禁止造重复轮子）
- **EMR 只读**：`app/timeliness/jhemr_reader.py::list_files(patient_visits)`（小批 ≤50 对，返回 `patient_id`, `visit_id`, `last_modify_date_time`, `first_mr_sign_date_time` 等小写键字典，复用 177 只读连接）。
- **单病例推送与覆盖**：`app/services/push_executor.py::PushExecutor`（支持 `replace_current=True, allow_rectified=True` 并自动将旧 `PushLog.superseded_by` 指向新 `PushLog.id`）及 `app/services/current_result_filter.py::apply_current_result_filter`。
- **调度器与锁**：`app/scheduler.py`（生产强制单 worker，锁机制复用 `SchedulerRunLock`，注册定时任务参考 `register_timeliness_job(_scheduler)` 模式：开关关闭时直接不注册或安全空跑）。
- **JHEMR 受控写通道范式**：参考 `app/timeliness/jhemr_writer.py`（专用 `timeliness.jhemr_write` 写账号，禁复用 `aizk_user`，三重门禁：`enabled=True` + `pilot_dept_codes` 白名单 + 硬编码 SQL 模板 + 写前审计日志）。

### 2.4 前端与企微 H5 硬规范
- PC 端（`frontend/`）：
  - `frontend/src/api/client.ts` 写请求自动带 `X-Requested-With: XMLHttpRequest`；
  - 所有面向医务人员的文案必须使用清晰简体中文，严禁裸露 `recheck_queued`、`recheck_still_high` 等英文枚举键；
  - 配置页编辑/保存必须保留 `rawExtras` 无损往返；
  - 改动前端后必须跑 `cd frontend && npm run typecheck && npm run test:unit && npm run build`（自动同步至 `static/ui-next/`）。
- 企微 H5（`static/templates/mobile/timeliness_h5.html` + `static/scripts/mobile/timeliness_h5.js`）：
  - 严格 CSP：零内联 `<script>`、零 `on*=` 事件属性；
  - 状态经 `Vue.reactive(state)`；更新 JS 时同步递增 HTML 中 `?v=...` 缓存参数；
  - 胶囊/标签强制 `white-space: nowrap; flex-shrink: 0`。

---

## 三、统一配置 Schema（`config/config.json.template` 与 `app/schemas.py`）

全系列统一在 `config.json` 顶层新增两个默认关闭的配置段（WP01 建 `high_risk_recheck`，WP03 建 `jhemr_projection`，保持旧配置文件缺失该段时优雅回退默认值，零破坏性）：

```json
"high_risk_recheck": {
  "enabled": false,
  "emr_poll_enabled": false,
  "poll_cron": "*/10 * * * *",
  "worker_cron": "*/2 * * * *",
  "scan_discharge_window_days": 14,
  "debounce_minutes": 15,
  "signed_debounce_minutes": 3,
  "doctor_claim_debounce_minutes": 1,
  "cooldown_minutes": 30,
  "max_daily_rechecks_per_case": 3,
  "max_jobs_per_tick": 10,
  "suppress_ai_push_on_pass": true,
  "require_content_change_for_doctor_claim": true
},
"jhemr_projection": {
  "enabled": false,
  "sync_cron": "*/5 * * * *",
  "pilot_dept_codes": [],
  "target_schema": "jhemr",
  "target_table": "ai_mrzk_reminder_projection",
  "max_summary_chars": 150,
  "batch_limit": 200
}
```

---

## 四、统一枚举契约（全四包必须一字不差）

- **`QCFeedback.recheck_status`**（字符串，最大长度 32）：
  - `""`：无需复核（中低危或历史存量）
  - `"awaiting_edit"`：高危已发现，等待病历修改
  - `"edit_detected"`：已探测到 EMR 病历修改，防抖等待中
  - `"recheck_queued"`：已进入定向 AI 复跑队列
  - `"recheck_running"`：定向 AI 复跑执行中
  - `"recheck_passed"`：AI 复跑通过（高危解除），已自动结案
  - `"recheck_still_high"`：AI 复跑仍为高危，需继续修改
  - `"manual_waived"`：质控科人工豁免/裁定误报，已结案
  - `"recheck_failed"`：复跑异常（网络/Dify 超时或超每日配额，可重试或转人工）
- **中文展示映射（PC 与 H5 共用同一口径）**：
  - `awaiting_edit` → `待修改病历`
  - `edit_detected` → `检测到修改·待复核`
  - `recheck_queued` → `已提交整改·待AI复核`
  - `recheck_running` → `AI复核中`
  - `recheck_passed` → `AI复核通过·已结案`
  - `recheck_still_high` → `复核仍高危·需继续整改`
  - `manual_waived` → `质控科人工豁免`
  - `recheck_failed` → `复核异常·待重试`

---

## 五、每包标准化三件套回执与交卷自检

每包交付必须在固定目录 `review/068-wp0X/` 输出以下 **3 份文件**（禁止在根目录或 `docs/` 顶层留散文件；不要修改 `01_统一修改记录.md` 与 `02_协作任务板.md`，由主控统一验收后汇总登记）：
1. **`DELIVERY.md`**：变更文件清单、核心设计/偏差说明、接口/字段变更对照、验证命令与退出码汇总、已知风险与下一包交接点。
2. **`EXEC_LOG.md`**：开工 `git status --short` + 受保护资产核对、按阶段（S0~Sn）实际执行的每条命令与真实输出摘要、收尾 `git status --short` 与 `git diff --stat`。
3. **`TEST_REPORT.md`**：新增/运行的所有单测、集成测试与门禁明细表（含正向、边界、异常、权限越权与开关关闭零回归用例）。

### 收尾必跑防线检查命令（粘贴输出到 `EXEC_LOG.md`）
```powershell
.venv\Scripts\python.exe -m compileall app tests scripts
.venv\Scripts\python.exe scripts/check_naming_convention.py
.venv\Scripts\python.exe scripts/check_documentation_20261002.py
.venv\Scripts\python.exe scripts/run_gates_20260906.py --quick
git diff --check
```
