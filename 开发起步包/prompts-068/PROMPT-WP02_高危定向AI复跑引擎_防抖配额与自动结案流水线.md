# PROMPT-WP02 · 高危定向 AI 复跑引擎、防抖配额与自动结案流水线（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md`、`开发起步包/prompts-068/PROMPT-00_068通用事实基线_架构约束与交付红线_必读.md` 以及 `review/068-wp01/DELIVERY.md`（确认 WP01 已落地且相关测试通过）。  
> **本包定位**：落地高危定向 AI 复跑消费引擎（内容哈希去噪 → 单病例单类型定向推送 → `superseded_by` 替换 → 自动结案/仍高危回写 → 防抖/冷却/每日配额），注册独立调度任务与管理员手动触发/查询接口。  
> **固定回执落位**：`review/068-wp02/{DELIVERY.md,EXEC_LOG.md,TEST_REPORT.md}`。  
> **严格禁止**：禁止触发真实生产 Dify 推送或生产写；禁止修改 `prearchive_service/`、`prompts/`、`qc_audit_catalog.json`、`review/jhemr-fileverify-056/`；禁止 Git 写；禁止改 `01/02` 台账。

---

## 一、本包白名单修改范围

- **允许修改的既有文件**：
  1. `app/scheduler.py`（注册独立定时任务 `high_risk_recheck_poll` 与 `high_risk_recheck_worker`，开关关闭时不注册，使用独立 DB 锁防互跳）
  2. `app/routers/qc_feedback.py`（新增复跑任务查询与手动触发接口，全部受权限校验保护）
  3. `app/services/high_risk_recheck_policy.py`（如有需要，补充只读辅助函数，保持 WP01 契约向后兼容）
- **允许新建的文件**：
  1. `app/services/high_risk_recheck_runner.py`（高危定向复跑消费引擎与单条隔离执行器）
  2. `tests/test_068_wp02_recheck_runner_and_scheduler.py`（全覆盖自动化测试）

---

## 二、分阶段防呆执行步骤（S0 → S5，严格按序执行）

### S0 · 现场核对与 WP01 承接检查（15 分钟）
1. 创建 `review/068-wp02/`，初始化 `EXEC_LOG.md`，记录 `git rev-parse HEAD`、`git status --short`、`git diff --stat`。
2. 跑 WP01 既有测试确认前置全绿：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_068_wp01_recheck_state_and_detector.py -q
   ```
3. 通读以下既有代码以精确复用（禁止另起炉灶重复实现 Dify 推送）：
   - `app/services/push_executor.py`（`PushExecutor.execute`、`replace_current`、`allow_rectified`、`_build_payload_and_mr_text`、`superseded_by` 更新路径）
   - `app/services/historical_rerun_service.py`（单病例记录抓取与替换参考，**注意本包不修改 `historical_rerun_service.py`**）
   - `app/scheduler.py`（`register_timeliness_job`、`SchedulerRunLock` 锁机制、`_add_cron_job_with_mode`）
   - `app/services/audit_type_registry.py`（按 `audit_type_code` 获取启用的 `AuditTypeConfig`）

### S1 · 核心执行引擎 `app/services/high_risk_recheck_runner.py`（50 分钟）
实现清晰、可依赖注入（方便全离线 mock 测试）的定向复跑流水线：

1. **冷却与每日配额检查 `check_recheck_quota(db, *, patient_id, visit_number, audit_type_code, cfg, now) -> tuple[bool, str]`**：
   - 查询当天（`created_at >= today_start`）该 `(patient_id, visit_number, audit_type_code)` 实际执行过 Dify 的 `QCRecheckJob`（`status in ("passed", "still_high", "failed")` 且 `started_at IS NOT NULL`）次数；若 `>= cfg.max_daily_rechecks_per_case`，返回 `(False, "daily_quota_exceeded")`；
   - 查询最近一次实际复跑完成时间 `finished_at`（或 `started_at`）；若 `(now - last_at) < timedelta(minutes=cfg.cooldown_minutes)`（注意：管理员显式 `trigger_source == "manual_admin"` 可传 `bypass_cooldown=True`），返回 `(False, "cooldown_active")`；
   - 否则返回 `(True, "")`。

2. **单任务内容哈希去噪 + 定向推送 `process_one_recheck_job(db, job_id, *, config=None, fetch_mr_fn=None, run_single_push_fn=None, now=None) -> QCRecheckJob`**：
   - **前置状态认领（防并发双跑）**：
     - 仅当 `job.status in ("pending", "debouncing")` 且 `job.eligible_after <= now` 时，将其置为 `running`、`started_at = now` 并立即 `commit()`；若不满足直接返回。
     - 同步更新关联 `QCFeedback.recheck_status = "recheck_running"`。
   - **前置检查 1（已人工结案/豁免则取消）**：
     - 若关联 `QCFeedback` 已为 `status == "closed"` 或 `recheck_status == "manual_waived"`，或原 `PushLog.superseded_by` 已指向一条更新且 `severity != "high"` 的记录，则直接将任务置 `cancelled` 返回。
   - **前置检查 2（配额与冷却）**：
     - `trigger_source != "manual_admin"` 时调用 `check_recheck_quota`：
       - `daily_quota_exceeded` → 任务置 `skipped_quota`、`error_message="超出单日自动复核配额，请次日再试或联系质控科人工复核"`；关联 `QCFeedback.recheck_status = "recheck_failed"`（不覆盖 `status`）；
       - `cooldown_active` → 任务延后至 `eligible_after = last_at + cooldown_minutes`、状态保持 `debouncing`，**不计失败、不消耗配额**！
   - **前置检查 3（文书内容哈希去噪 — 核心控成本护栏）**：
     - 查原 `PushLog`（仅按单 `id` 加载 `mr_text`），计算 `before_hash = job.before_content_hash or compute_normalized_mr_hash(orig_log.mr_text)`；
     - 通过 `fetch_mr_fn(audit_type, patient_id, visit_number, orig_log.query_date)` 拉取该病例该质控类型的最新组合 `mr_text`（默认适配器复用 `PushExecutor` / `payload_composer` 的单患者取数逻辑），计算 `after_hash = compute_normalized_mr_hash(latest_mr_text)`；
     - 写入 `job.before_content_hash = before_hash`、`job.after_content_hash = after_hash`；
     - 若 `before_hash` 与 `after_hash` 均非空且 **`before_hash == after_hash`**：
       - 若为 `emr_edit_poll` 自动探测，或 `doctor_claim` 且 `cfg.require_content_change_for_doctor_claim == True`：
         - **不调用 Dify（零算力消耗）**！
         - 任务置 `status = "skipped_unchanged"`、`finished_at = now`、`error_message = "未检测到相关病历文书实质内容变更，跳过AI复核"`；
         - 若关联 `QCFeedback` 存在：置 `recheck_status = "awaiting_edit"`（保留 `status="acknowledged"` 与医生原文），写 `QCFeedbackHistory`（`系统检测到病历内容无实质变更，请确认已在EMR保存修改后再申请复核`），直接返回！
   - **真实定向复跑（仅 1 例患者 × 1 个质控类型）**：
     - 调用 `run_single_push_fn(...)`（默认适配器以 `replace_current=True, allow_rectified=True` 调 `PushExecutor` 仅推送该 `patient_id + visit_number + audit_type_code`；注意遵循 `067` 已知 P0 教训：定向复跑只刷新质控结论，不主动群发常规企微全量通知，除非明确开启复核回执通知）；
     - 确保旧 `PushLog.superseded_by = new_push_log.id`、`superseded_at = now`（若 `PushExecutor` 已设置则幂等确认）；
     - 写入 `job.new_push_log_id = new_push_log.id`、`job.after_severity = new_push_log.severity or ""`、`job.finished_at = now`。
   - **结果自动裁决（双分支严格隔离）**：
     - **分支 A：新 `PushLog.status == "success"` 且 `new_push_log.severity != "high"`（高危解除）**：
       - `job.status = "passed"`；
       - 若关联 `QCFeedback` 存在：
         - `feedback.status = "rectified"`
         - `feedback.recheck_status = "recheck_passed"`
         - `feedback.recheck_push_log_id = new_push_log.id`
         - `feedback.source_content_hash = after_hash`
         - `feedback.recheck_attempts = (feedback.recheck_attempts or 0) + 1`
         - `feedback.last_recheck_at = now`
         - `feedback.rectification_date = now`
         - `feedback.suppress_ai_push = bool(cfg.suppress_ai_push_on_pass)`
         - 写 `QCFeedbackHistory`（`old_status → rectified`，`change_reason=f"AI定向复核通过（新记录#{new_push_log.id}，风险等级={new_push_log.severity or '无'}），已自动结案"`）；
     - **分支 B：新 `PushLog.status == "success"` 且 `new_push_log.severity == "high"`（仍为高危）**：
       - `job.status = "still_high"`；
       - 若关联 `QCFeedback` 存在：
         - **严禁置 `rectified`**！保持 `feedback.status = "acknowledged"`（或原非终态）
         - `feedback.recheck_status = "recheck_still_high"`
         - `feedback.recheck_push_log_id = new_push_log.id`
         - `feedback.source_content_hash = after_hash`
         - `feedback.recheck_attempts = (feedback.recheck_attempts or 0) + 1`
         - `feedback.last_recheck_at = now`
         - `feedback.suppress_ai_push = False`
         - 写 `QCFeedbackHistory`（`old_status → old_status`，`change_reason=f"AI定向复核仍检出高危风险（新记录#{new_push_log.id}），请继续完善病历"`）；
     - **分支 C：异常 / Dify 超时 / 非 success**：
       - `except Exception` 必须先 `db.rollback()` 再在独立事务把 `job.status = "failed"`、`error_message = str(exc)[:480]`、`finished_at = now`，关联 `feedback.recheck_status = "recheck_failed"`，绝不污染其他任务！

3. **批量滴答消费器 `run_pending_recheck_jobs(db, *, config=None, limit=None, ...) -> dict`**：
   - 双闸保护：若 `not cfg.enabled` 直接返回 `{"skipped": True, "processed": 0}`；
   - 按 `eligible_after ASC, id ASC` 查出最多 `min(limit or cfg.max_jobs_per_tick, 50)` 条 `status in ("pending", "debouncing")` 且 `eligible_after <= now` 的任务逐条隔离执行，返回汇总计数（`processed` / `passed` / `still_high` / `skipped_unchanged` / `skipped_quota` / `deferred_cooldown` / `failed`）。

### S2 · 注册独立调度任务（25 分钟）
1. 在 `app/scheduler.py` 仿照 `register_timeliness_job(_scheduler)` 注册两个独立定时任务（使用 `SchedulerRunLock` 独立锁名 `high_risk_recheck_poll` 与 `high_risk_recheck_worker`，**绝不共享 `daily_push` / `discharge_push` 锁**）：
   - `high_risk_recheck_poll`：仅当 `high_risk_recheck.enabled == True` 且 `high_risk_recheck.emr_poll_enabled == True` 时注册，按 `poll_cron` 调用 `detect_emr_edits_for_open_high_risk`；
   - `high_risk_recheck_worker`：仅当 `high_risk_recheck.enabled == True` 时注册，按 `worker_cron` 调用 `run_pending_recheck_jobs`；
   - 后台线程必须自建 `SessionLocal()` 并在 `except` 中 `rollback()`、`finally` 中 `close()`！
2. 当 `high_risk_recheck.enabled == False`（默认）时，两个任务**不注册、不跑库**，`/api/scheduler/status` 与既有调度测试零回归。

### S3 · 新增复跑运维与状态查询 API（25 分钟）
在 `app/routers/qc_feedback.py` 新增 3 个受权限保护端点（路由挂在既有 `/api/qc-feedback` 前缀下，复用鉴权与科室可见性）：
1. **`GET /api/qc-feedback/{feedback_id}/recheck-jobs`**：
   - 权限：既有反馈查看权限 + `_check_feedback_permission`（跨科返回 403）；
   - 返回该反馈关联的复跑历史列表（脱敏：含 `id`, `trigger_source`, `status`, `before_severity`, `after_severity`, `new_push_log_id`, `emr_last_modify_at`, `eligible_after`, `error_message`, `created_at`, `finished_at`）。
2. **`POST /api/qc-feedback/{feedback_id}/recheck-now`**（临床医生或质控科手动申请立即复核）：
   - 权限：`edit_feedback` + `_check_feedback_permission`（跨科 403）；
   - 若开关关闭返回 **409**（英文 detail：`High-risk recheck is disabled`）；若非高危返回 **400**（`Only high-risk feedback requires targeted recheck`）；
   - 正常情况下创建/提前 `QCRecheckJob`（若调用者具 `approve_feedback` 或 `admin` 角色，支持 `trigger_source="manual_admin"` 绕过冷却窗口），返回 200 + `job_id` + 中文提示。
3. **`POST /api/qc-feedback/recheck/run-once`**（仅 `admin` 角色可调，用于受控演练或运维手动消费一轮）：
   - 仅当 `high_risk_recheck.enabled == True` 执行一轮 `run_pending_recheck_jobs(limit<=10)` 并返回汇总计数；非管理员返回 **403**。

### S4 · 全覆盖自动化测试（30 分钟）
新建 `tests/test_068_wp02_recheck_runner_and_scheduler.py`，必须覆盖以下 **≥13 个独立用例**（全部离线 mock Dify 与 EMR，零外部网络调用）：
1. 内容哈希未变化（`before_hash == after_hash`）：跳过 Dify 调用（mock 调用次数 == 0），任务标 `skipped_unchanged`，反馈回到 `awaiting_edit` 且不结案；
2. 内容变化 + 复跑降级为 `medium` 或无问题：旧 `PushLog.superseded_by == new_log.id`，任务标 `passed`，反馈自动置 `status="rectified"` + `recheck_status="recheck_passed"` + `rectification_date` 非空 + `QCFeedbackHistory` 有记录；
3. 内容变化 + 复跑仍为 `high`：任务标 `still_high`，反馈**严禁**置 `rectified`，保持 `acknowledged` + `recheck_status="recheck_still_high"` + `suppress_ai_push=False`；
4. 冷却窗口保护：30 分钟内第 2 次自动触发被顺延为 `debouncing`（不调 Dify、不计失败）；
5. 每日配额保护：当日已复跑 3 次后第 4 次标 `skipped_quota`，反馈标 `recheck_failed`；
6. 管理员 `manual_admin` 显式复跑可绕过冷却窗口；
7. 异常隔离：第 1 条任务抛 `TimeoutError`，rollback 后标 `failed`，同一滴答的第 2 条正常任务仍能成功跑完并 `passed`；
8. 已人工豁免（`manual_waived` / `closed`）的挂起任务被自动 `cancelled`，不调 Dify；
9. `allow_rectified=True` 与 `replace_current=True` 验证：即便历史上曾设置过 `suppress_ai_push`，定向复跑仍能穿透 `push_skip_policy` 执行；
10. 调度注册开关验证：`enabled=False` 时不注册新 job；`enabled=True, emr_poll_enabled=False` 只注册 worker 不注册 poll；全开时双注册且使用独立锁名；
11. API 权限矩阵：跨科查 `recheck-jobs` 403；普通用户调 `recheck/run-once` 403；开关关调 `recheck-now` 409；
12. `eligible_after > now` 的防抖期内任务不会被提前消费；
13. 开关关闭时 `run_pending_recheck_jobs` 直接返回 `skipped=True` 且零查库/零调用。

### S5 · 门禁复检与三件套回执交付（15 分钟）
1. 依次运行并把完整输出贴入 `review/068-wp02/EXEC_LOG.md`：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_068_wp01_recheck_state_and_detector.py tests/test_068_wp02_recheck_runner_and_scheduler.py -q
   .venv\Scripts\python.exe -m pytest tests/test_scheduler.py tests/test_push_skip_policy.py -q
   .venv\Scripts\python.exe -m compileall app tests scripts
   .venv\Scripts\python.exe scripts/check_naming_convention.py
   .venv\Scripts\python.exe scripts/check_documentation_20261002.py
   .venv\Scripts\python.exe scripts/run_gates_20260906.py --quick
   git diff --check
   ```
   （若 `test_scheduler.py` / `test_push_skip_policy.py` 文件名略有差异，先查真实文件名再跑。）
2. 按 `PROMPT-00 §五` 输出 `review/068-wp02/{DELIVERY.md,EXEC_LOG.md,TEST_REPORT.md}` 后**立即停止，不继续执行 WP03**。
