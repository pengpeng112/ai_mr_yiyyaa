# PROMPT-WP01 · 高危整改复核数据模型、EMR 修改探测与状态机基础层（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md` 与 `开发起步包/prompts-068/PROMPT-00_068通用事实基线_架构约束与交付红线_必读.md`。  
> **本包定位**：为「高危定向 AI 复跑才结案、中低危修改记录即结案」打牢数据层、配置层、状态机层与 EMR 只读修改探测层（**不发起真实 Dify 调用**，复跑消费流水线留给 WP02）。  
> **固定回执落位**：`review/068-wp01/{DELIVERY.md,EXEC_LOG.md,TEST_REPORT.md}`。  
> **严格禁止**：禁止修改 `prearchive_service/`、`prompts/`、`qc_audit_catalog.json`、`review/jhemr-fileverify-056/`；禁止执行任何生产写或 Git 写；禁止改 `01/02` 台账。

---

## 一、本包白名单修改范围

- **允许修改的既有文件**：
  1. `app/models.py`（扩展 `QCFeedback` 标量列 + 新增 `QCRecheckJob` ORM 模型）
  2. `app/database.py`（SQLite + Oracle 双库迁移 `_migrate_*` + `_verify_required_schema()`）
  3. `app/schemas.py`（新增 `HighRiskRecheckConfig`、`QCRecheckJobItem`、`QCFeedbackWaiveRequest` 及 `QCFeedbackItem` 扩展字段）
  4. `config/config.json.template`（新增默认全关的 `high_risk_recheck` 配置段）
  5. `app/routers/qc_feedback.py`（接入高危状态机 + 新增人工豁免接口 `POST /api/qc-feedback/{feedback_id}/waive`）
  6. `app/routers/patient_qc.py`（`POST /api/patient-qc/feedback/quick-action` 接入高危状态机）
  7. `app/routers/mobile_timeliness.py`（`POST /api/mobile/timeliness/ai-qc/feedback` 接入高危状态机）
- **允许新建的文件**：
  1. `app/services/high_risk_recheck_policy.py`（高危闭环状态机、配置加载、`mr_text` 归一化 SHA-256 指纹工具、入队幂等逻辑、人工豁免逻辑）
  2. `app/services/emr_edit_detector.py`（基于 `jhemr_reader.list_files()` 的只读 EMR `last_modify_date_time` 修改探测服务）
  3. `tests/test_068_wp01_recheck_state_and_detector.py`（全覆盖自动化测试）

---

## 二、分阶段防呆执行步骤（S0 → S6，严格按序执行）

### S0 · 现场保护与基线核验（15 分钟）
1. 创建 `review/068-wp01/`，初始化 `EXEC_LOG.md`。
2. 运行并粘贴输出至 `EXEC_LOG.md`：
   ```powershell
   git rev-parse HEAD
   git status --short
   git diff --stat
   ```
3. 通读以下目标文件片段，核对真实行号与字段，严禁凭记忆修改：
   - `app/models.py`（`PushLog`、`QCFeedback`、`QCFeedbackHistory`）
   - `app/database.py`（`_migrate_qc_feedback_columns` 或同类迁移函数、`_verify_required_schema`）
   - `app/routers/qc_feedback.py`（`update_feedback`、`submit_rectification`）
   - `app/routers/patient_qc.py`（`feedback_quick_action`）
   - `app/routers/mobile_timeliness.py`（`submit_mobile_ai_qc_feedback` 或 1800 行附近接口）
   - `app/timeliness/jhemr_reader.py`（`list_files` 函数）
4. 先跑既有反馈测试确认基线：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_qc_feedback.py -q
   ```
   （若文件名略有不同，先用 `Get-ChildItem tests -Filter "*feedback*"` 查出真实测试文件并全跑。）

### S1 · 数据模型与 SQLite / Oracle 双库迁移（30 分钟）
1. **在 `app/models.py` 的 `QCFeedback` 新增 7 个轻量标量列（严禁新增大 CLOB）**：
   - `recheck_required = Column(Boolean, default=False, index=True)`
   - `recheck_status = Column(String(32), default="", index=True)`
   - `source_edit_detected_at = Column(DateTime, nullable=True)`
   - `source_content_hash = Column(String(64), default="")`
   - `recheck_push_log_id = Column(Integer, nullable=True)`
   - `recheck_attempts = Column(Integer, default=0)`
   - `last_recheck_at = Column(DateTime, nullable=True)`
2. **在 `app/models.py` 新增 `QCRecheckJob` ORM 模型**（`__tablename__ = _table_name("qc_recheck_job")`，Oracle 映射 `MED_QC_RECHECK_JOB`）：
   - 字段：
     - `id = _id_column("qc_recheck_job")`
     - `feedback_id = Column(Integer, ForeignKey(_foreign_key("qc_feedback")), nullable=True, index=True)`
     - `original_push_log_id = Column(Integer, ForeignKey(_foreign_key("push_log")), nullable=False, index=True)`
     - `new_push_log_id = Column(Integer, nullable=True, index=True)`
     - `patient_id = Column(String(50), nullable=False, index=True)`
     - `visit_number = Column(String(20), default="", index=True)`
     - `audit_type_code = Column(String(64), nullable=False, index=True)`
     - `trigger_source = Column(String(32), nullable=False, default="doctor_claim")`（`doctor_claim` / `emr_edit_poll` / `manual_admin`）
     - `status = Column(String(32), nullable=False, default="pending", index=True)`（`pending` / `debouncing` / `running` / `passed` / `still_high` / `failed` / `skipped_quota` / `skipped_unchanged` / `cancelled`）
     - `before_severity = Column(String(16), default="")`
     - `after_severity = Column(String(16), default="")`
     - `before_content_hash = Column(String(64), default="")`
     - `after_content_hash = Column(String(64), default="")`
     - `emr_last_modify_at = Column(DateTime, nullable=True)`
     - `eligible_after = Column(DateTime, nullable=False, index=True)`（防抖截止时间）
     - `error_message = Column(String(500), default="")`
     - `created_by = Column(String(64), default="")`
     - `created_at = Column(DateTime, nullable=False, default=datetime.now, index=True)`
     - `started_at = Column(DateTime, nullable=True)`
     - `finished_at = Column(DateTime, nullable=True)`
   - 联合索引：`idx_recheck_job_case_status (patient_id, visit_number, audit_type_code, status)` 与 `idx_recheck_job_status_eligible (status, eligible_after)`。
3. **在 `app/database.py` 补齐双库手工迁移与 Schema 校验**：
   - 在 SQLite 与 Oracle 迁移分支为 `qc_feedback`（Oracle `MED_QC_FEEDBACK`）幂等追加上述 7 列（SQLite 用 `BOOLEAN DEFAULT 0` / `VARCHAR(32) DEFAULT ''` / `DATETIME` / `INTEGER DEFAULT 0`；Oracle 用 `NUMBER(1) DEFAULT 0` / `VARCHAR2(32) DEFAULT ''` / `TIMESTAMP NULL` / `NUMBER(10) DEFAULT 0`）；
   - 确保 `init_db()` 能自动建 `qc_recheck_job` 表，且在 `_verify_required_schema()` 登记 `qc_feedback` 新增列与 `qc_recheck_job` 必选列；
   - **自检**：编写隔离 SQLite 老库升级测试（先建不含新列的旧表 → 调迁移函数 → 校验新列与新表存在且 `_verify_required_schema` 通过）。

### S2 · 配置模型与 `high_risk_recheck_policy.py` 核心服务（35 分钟）
1. 在 `app/schemas.py` 新增：
   - `HighRiskRecheckConfig(BaseModel)`：严格按 `PROMPT-00 §三` 定义全部字段、默认值（`enabled=False`, `emr_poll_enabled=False`）与合理数值范围校验（如 `debounce_minutes >= 0`, `max_daily_rechecks_per_case >= 1`）。
   - `QCFeedbackWaiveRequest(BaseModel)`：`reason: str = Field(..., min_length=4, max_length=500, description="质控科人工豁免/误报裁定理由")`。
   - `QCFeedbackItem` 补充可选兼容字段（带安全默认值，不破坏旧调用方）：`recheck_required: bool = False`、`recheck_status: str = ""`、`recheck_status_label: str = ""`、`source_edit_detected_at: Optional[datetime] = None`、`recheck_push_log_id: Optional[int] = None`、`recheck_attempts: int = 0`、`last_recheck_at: Optional[datetime] = None`。
2. 在 `config/config.json.template` 添加 `high_risk_recheck` 配置段（保持合法 JSON 与既有键顺序，**绝不删改任何现有键**）。
3. 新建 `app/services/high_risk_recheck_policy.py`，实现以下纯内聚函数：
   - `get_high_risk_recheck_config(config: dict | None = None) -> HighRiskRecheckConfig`（缺失配置段时安全回退默认关闭）；
   - `compute_normalized_mr_hash(mr_text: str | None) -> str`（统一 `\r\n→\n`、折叠多余空白后计算 SHA-256 十六进制 64 位，空串返回 `""`）；
   - `requires_high_risk_recheck(push_log_or_severity, config: dict | None = None) -> bool`（仅当 `cfg.enabled == True` 且 `severity == "high"` 时返回 `True`）；
   - `get_recheck_status_label(recheck_status: str | None) -> str`（严格按 `PROMPT-00 §四` 返回中文标签）；
   - `enqueue_recheck_job(db: Session, *, push_log: PushLog, feedback: Optional[QCFeedback], trigger_source: str, actor: str = "system", emr_last_modify_at: Optional[datetime] = None, debounce_minutes: Optional[int] = None, config: dict | None = None) -> tuple[QCRecheckJob, bool]`：
     - **幂等去重**：若同一 `(patient_id, visit_number, audit_type_code)` 已有 `status in ("pending", "debouncing", "running")` 的活动任务：
       - 若正在 `running`：不重复新建，返回 `(existing, False)`；
       - 若处于 `pending` / `debouncing`：更新 `emr_last_modify_at`（取较新值），并按防抖策略更新 `eligible_after`（医生主动声明 `doctor_claim` 可将 `eligible_after` 提前至 `now + doctor_claim_debounce_minutes`；EMR 新修改则向后顺延 `now + debounce_minutes`），返回 `(existing, False)`；
     - 否则创建新 `QCRecheckJob`，设置 `before_severity = push_log.severity or ""`、`before_content_hash = compute_normalized_mr_hash(getattr(push_log, "mr_text", None))`（注意若 `push_log` 未加载 CLOB 仅在需要时按 id 延迟取或由 WP02 补齐），返回 `(job, True)`。
   - `handle_feedback_rectification_claim(db: Session, *, feedback: QCFeedback, push_log: PushLog, rectification_text: str, actor_user_id: int, actor_name: str, config: dict | None = None) -> dict`：
     - **当 `not requires_high_risk_recheck(push_log.severity or feedback.severity, config)`**（开关关闭 或 中/低危）：
       - 100% 沿用既有直闭环逻辑：`feedback.status = "rectified"`、`feedback.rectification_text = rectification_text`、`feedback.rectification_date = now`、`feedback.rectification_clicked = True`、`feedback.recheck_required = False`、写 `QCFeedbackHistory`；
     - **当 `requires_high_risk_recheck(...) == True`**（开关开启且为高危）：
       - **禁止直接置 `rectified` 与 `suppress_ai_push=True`**！
       - 设置 `feedback.status = "acknowledged"`（若原本为 `pending` 或 `acknowledged`）、`feedback.recheck_required = True`、`feedback.recheck_status = "recheck_queued"`、`feedback.rectification_clicked = True`、`feedback.rectification_clicked_at = now`、`feedback.rectification_text = rectification_text`、`feedback.suppress_ai_push = False`；
       - 调用 `enqueue_recheck_job(..., trigger_source="doctor_claim", actor=actor_name)`；
       - 写 `QCFeedbackHistory`（`change_reason="高危问题已提交整改，已进入定向AI复核队列"`）；
       - 返回结构化结果 `{"direct_closed": False, "recheck_queued": True, "recheck_job_id": job.id, "recheck_status": "recheck_queued"}`。
   - `waive_high_risk_feedback(db: Session, *, feedback: QCFeedback, reason: str, actor_user_id: int, actor_name: str) -> QCFeedback`：
     - 取消该病例挂起的 `pending`/`debouncing` 复跑任务（标 `cancelled`）；
     - 置 `feedback.status = "closed"`、`feedback.recheck_status = "manual_waived"`、`feedback.rectification_text` 追加或保留豁免说明、`feedback.suppress_ai_push = True`；
     - 写 `QCFeedbackHistory`（`old_status → closed`，记录完整理由与操作人）。

### S3 · 接入 3 处业务反馈入口 + 新增人工豁免端点（30 分钟）
1. **`app/routers/qc_feedback.py`**：
   - 改造 `POST /api/qc-feedback/{feedback_id}/rectify`：查关联 `PushLog`（只加载必要标量列，`defer` 4 个 CLOB），调用 `handle_feedback_rectification_claim`；
   - 改造 `PUT /api/qc-feedback/{feedback_id}`：当请求把高危反馈改为 `status="rectified"` 且 `requires_high_risk_recheck(...)` 为真时，同样走 `handle_feedback_rectification_claim`（防止绕过 `/rectify` 直接 PUT 改状态！）；允许有 `approve_feedback` 权限的用户通过 `closed` 走正常结案或豁免；
   - 新增 **`POST /api/qc-feedback/{feedback_id}/waive`**（入参 `QCFeedbackWaiveRequest`，严格要求 `_require_feedback_permission("approve_feedback", current_user, db)` + `_check_feedback_permission(feedback, current_user, db)`，普通临床医生调此接口必须返回 **403**）；
   - 确保反馈列表/详情序列化自动填充 `recheck_status`、`recheck_status_label`、`recheck_required`、`source_edit_detected_at`、`recheck_push_log_id`、`recheck_attempts`。
2. **`app/routers/patient_qc.py`**：
   - 改造 `POST /api/patient-qc/feedback/quick-action`：当 `body.action == "rectified"` 时，同样走 `handle_feedback_rectification_claim`，返回清晰中文 `message`（例如「已提交整改说明，高危问题已进入 AI 定向复核队列」 vs 中低危「已标记整改完成」）。**注意**：不要破坏任何既有权限校验或响应结构兼容性。
3. **`app/routers/mobile_timeliness.py`**：
   - 改造 `POST /api/mobile/timeliness/ai-qc/feedback`：当 `action == "rectified"` 时接入 `handle_feedback_rectification_claim`，在响应中附加 `recheck_queued`、`recheck_status`、`recheck_status_label`（保持既有响应字段零破坏）。

### S4 · EMR 病历修改只读探测服务 `app/services/emr_edit_detector.py`（30 分钟）
1. **严格只读，零写入 177**：通过依赖注入默认调用 `app.timeliness.jhemr_reader.list_files`（测试中可轻松 mock，不连真实数据库）。
2. 实现 `detect_emr_edits_for_open_high_risk(db: Session, *, config: dict | None = None, list_files_fn=None, now: datetime | None = None) -> dict`：
   - **双闸保护**：若 `not cfg.enabled` 或 `not cfg.emr_poll_enabled`，直接返回 `{"skipped": True, "reason": "disabled", "scanned_cases": 0, "edits_detected": 0, "jobs_enqueued": 0}`；
   - **筛选候选高危记录**：查询 `PushLog`（强制 `defer` 4 个 CLOB + `apply_current_result_filter`）：
     - `status == "success"`、`severity == "high"`、`push_time >= now - timedelta(days=cfg.scan_discharge_window_days)`；
     - 排除已人工复核关闭或关联 `QCFeedback` 已为 `recheck_status in ("recheck_passed", "manual_waived")` / `status == "closed"` 的记录；
   - **小批查询（≤50 对/批）**：收集去重 `(patient_id, visit_number)`，按 50 对分批调 `list_files_fn(batch)`；单批异常记录日志并降级继续，不中断整轮；
   - **修改判定**：对每个病例计算其有效文书最大 `last_modify_date_time`（以及是否已有新于 `push_time` 的 `first_mr_sign_date_time`）：
     - 若 `max_modify > push_log.push_time`：
       - 若该病例已有关联 `QCFeedback` 且尚未记录该时间点（`source_edit_detected_at is None or max_modify > source_edit_detected_at`）：更新 `source_edit_detected_at = max_modify`、置 `recheck_required = True`；若当前 `recheck_status in ("", "awaiting_edit", "recheck_still_high", "recheck_failed")` 则更新为 `"edit_detected"`；
       - 计算防抖时长：若存在 `first_mr_sign_date_time > push_log.push_time` 用 `signed_debounce_minutes`，否则用 `debounce_minutes`；
       - 调用 `enqueue_recheck_job(..., trigger_source="emr_edit_poll", emr_last_modify_at=max_modify, debounce_minutes=debounce)`；
   - 返回脱敏汇总计数（严禁把患者姓名/住院号打印进日志或返回值）。

### S5 · 自动化测试编写与验证（25 分钟）
新建 `tests/test_068_wp01_recheck_state_and_detector.py`，必须覆盖以下 **≥14 个独立测试用例**：
1. 开关关闭（默认 `enabled=False`）：高危走 `/rectify`、`PUT`、`quick-action`、手机端 feedback 全部 100% 保持原直闭环行为（零回归）；
2. 开关开启 + 中/低危：走 `/rectify`、`quick-action` 直接置 `rectified`，不建 `QCRecheckJob`；
3. 开关开启 + 高危：走 `/rectify` 不置 `rectified`、不置 `suppress_ai_push`，状态为 `acknowledged` + `recheck_status="recheck_queued"`，并创建 1 条 `QCRecheckJob`；
4. 开关开启 + 高危：通过 `PUT /api/qc-feedback/{id}` 试图直接改 `status="rectified"` 被状态机拦截转入 `recheck_queued`（防绕过）；
5. 开关开启 + 高危：通过 `quick-action` 与手机端 `ai-qc/feedback` 提交整改均统一转入 `recheck_queued`；
6. 幂等入队：同病例短时间重复点「已整改」不产生重复 `QCRecheckJob`；已有 `debouncing` 任务收到医生主动声明时 `eligible_after` 正确提前；
7. 人工豁免权限：普通医生调 `POST /api/qc-feedback/{id}/waive` 返回 **403**；质控科/管理员带合规理由返回 200，置 `status="closed"`、`recheck_status="manual_waived"`，且挂起任务被置 `cancelled`；
8. 人工豁免参数校验：理由过短（<4 字）返回 422；
9. `compute_normalized_mr_hash`：CRLF vs LF 与尾随空格归一化哈希一致，实质文字修改哈希变化；
10. EMR 探测开关关闭直接跳过，不调 `list_files_fn`；
11. EMR 探测命中修改（`last_modify_date_time > push_time`）：更新 `source_edit_detected_at`、`recheck_status="edit_detected"` 并按未签名（15m）与已首签（3m）差异化设置 `eligible_after`；
12. EMR 探测未修改（`last_modify_date_time <= push_time`）或已通过/已豁免病例：不入队；
13. EMR 探测分批（>50 病例）按 ≤50 对分批查询，无报错；
14. 老库迁移测试：空缺 7 列的 SQLite 老 `qc_feedback` 表经迁移函数升级后列齐全且 `_verify_required_schema` 通过。

### S6 · 门禁复检与三件套回执交付（15 分钟）
1. 依次运行并把完整命令、退出码与结果摘要写入 `review/068-wp01/EXEC_LOG.md`：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_068_wp01_recheck_state_and_detector.py -q
   .venv\Scripts\python.exe -m pytest tests/test_qc_feedback.py tests/test_patient_qc.py -q
   .venv\Scripts\python.exe -m compileall app tests scripts
   .venv\Scripts\python.exe scripts/check_naming_convention.py
   .venv\Scripts\python.exe scripts/check_documentation_20261002.py
   .venv\Scripts\python.exe scripts/run_gates_20260906.py --quick
   git diff --check
   ```
2. 按 `PROMPT-00 §五` 输出 `review/068-wp01/{DELIVERY.md,EXEC_LOG.md,TEST_REPORT.md}`；确认零未授权修改、零 PHI 泄露后**立即停止，不继续执行 WP02**。
