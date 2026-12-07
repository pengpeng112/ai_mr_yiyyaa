# PROMPT-WP03 · 无厂商 JHEMR 投影表通道、`FILEVERIFY` 脚本包与提醒接口联动（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md`、`开发起步包/prompts-068/PROMPT-00_068通用事实基线_架构约束与交付红线_必读.md`、`docs/ACTIVE/068_HIGH_RISK_RECHECK_CLOSURE_AND_VENDORLESS_JHEMR_REMINDER_PLAN_20261202.md` §一~§二，以及 `review/068-wp02/DELIVERY.md`。  
> **本包定位**：① 修复 `GET /api/integrations/jhemr/ai-reminders` 在高危定向复跑开启后的闭环防绕过口径；② 落地**用户已正式拍板（2026-12-02，决策 D2）的无厂商接入方案 1（177 独立投影表 + `FILEVERIFY CHECK_TYPE=4`，零客户端改造）**：后端只读投影聚合 + 受控写回器（默认关闭 + `dry_run` + 三重门禁） + 可审批的 `scripts/sql/` 177 Vastbase DDL/DML 脚本包（含「非强制 ↔ 可切强制」一键切换与 1 秒回滚语句），开发完成后将直接按方案 1 履行生产审批与灰度上线。  
> **固定回执落位**：`review/068-wp03/{DELIVERY.md,EXEC_LOG.md,TEST_REPORT.md}`。  
> **严格禁止**：**严禁向生产 177 Vastbase 执行任何 DDL/DML！** 严禁触碰 `review/jhemr-fileverify-056/` 既有冻结文件；严禁修改 `prearchive_service/`、`prompts/`、`qc_audit_catalog.json`；禁止 Git 写与修改 `01/02` 台账。

---

## 一、本包白名单修改范围

- **允许修改的既有文件**：
  1. `app/routers/jhemr_integration.py`（升级 `GET /api/integrations/jhemr/ai-reminders` 高危未复核通过不排除逻辑 + 新增 `recheck_status` / `recheck_status_label` 返回字段）
  2. `app/schemas.py`（新增 `JhemrProjectionConfig`）
  3. `config/config.json.template`（新增默认关闭的 `jhemr_projection` 配置段）
  4. `app/scheduler.py`（注册独立定时任务 `jhemr_projection_sync`，开关 `jhemr_projection.enabled=False` 时不注册）
  5. `app/routers/config.py` 或 `app/routers/jhemr_integration.py`（仅新增管理员受控预览端点 `POST /api/integrations/jhemr/projection/preview`，**默认只读 `dry_run`，严禁通过该接口直接开启生产写入**）
- **允许新建的文件**：
  1. `app/services/jhemr_reminder_projection.py`（提醒投影聚合引擎 + 受控写回器 + 三重门禁 + `dry_run` 演练器）
  2. `scripts/sql/vastbase_ddl_ai_mrzk_reminder_projection_20261202.sql`（177 独立投影表建表、索引、最小授权与回滚 SQL）
  3. `scripts/sql/vastbase_dml_fileverify_ai_reminder_rules_20261202.sql`（2 条 `CHECK_TYPE=4` `ENABLE=0` AI 提醒规则 INSERT、非强制/软阻断/强阻断切换与 1 秒回滚 SQL）
  4. `tests/test_068_wp03_jhemr_reminders_and_projection.py`（全覆盖自动化测试）

---

## 二、分阶段防呆执行步骤（S0 → S5，严格按序执行）

### S0 · 现场核对与前序承接检查（15 分钟）
1. 创建 `review/068-wp03/`，初始化 `EXEC_LOG.md`，记录 `git rev-parse HEAD`、`git status --short`、`git diff --stat`。
2. 跑既有 JHEMR 提醒测试与 WP01/WP02 测试建立基线：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_wp06_jhemr_ai_reminders.py tests/test_jhemr_integration.py tests/test_068_wp01_recheck_state_and_detector.py tests/test_068_wp02_recheck_runner_and_scheduler.py -q
   ```
3. 完整阅读：
   - `app/routers/jhemr_integration.py`（第 228~462 行）
   - `app/timeliness/jhemr_writer.py`（参考独立写账号与三重门禁写法，**本包不修改 `jhemr_writer.py`**）
   - `review/jhemr-fileverify-056/v4_vastbase_candidate.json`（只读参考 20 列精确表结构、本院代码 `49557032X`、`CURRENT_TIMESTAMP::oradate`、`TIP_TYPE` 写法）

### S1 · 修复 `GET /api/integrations/jhemr/ai-reminders` 闭环口径（30 分钟）
检查 `app/routers/jhemr_integration.py:345-460`，完成以下精确升级（保持 `high_risk_recheck.enabled == False` 时 100% 既有行为不变）：
1. 读取 `high_risk_recheck` 配置；
2. 查关联 `QCFeedback` 时不再只取 `push_log_id`，一并取 `status`, `recheck_required`, `recheck_status`, `severity`；
3. **排除（已闭环不再提醒）判定规则**：
   - 若 `feedback.status == "closed"` 或 `feedback.recheck_status == "manual_waived"` → **排除**；
   - 若 `not high_risk_recheck_enabled` 或 `log.severity != "high"` → 保持既有口径：`feedback.status == "rectified"` 即**排除**；
   - 若 `high_risk_recheck_enabled == True` 且 `log.severity == "high"`：
     - **仅当** `feedback.status == "rectified"` **且** `feedback.recheck_status == "recheck_passed"` 时才**排除**；
     - 医生仅点整改但处于 `recheck_queued` / `recheck_running` / `recheck_still_high` / `awaiting_edit` / `edit_detected` / `recheck_failed` 时，**严禁排除**，必须继续返回提醒！
4. 在每条返回 `items[i]` 新增 2 个向后兼容字段：
   - `"recheck_status"`: 当前 `recheck_status`（无则 `""`）
   - `"recheck_status_label"`: 中文状态标签（调用 `get_recheck_status_label`）；
   - 当存在 `recheck_status_label` 时，可在 `message` 末尾温和补充状态提示（如 `（当前状态：复核仍高危·需继续整改）`），保持总长度可控（≤240 字）。
5. 确认保留 4 个 CLOB `orm_defer()`、`apply_current_result_filter()` 与既有 `test_wp06_jhemr_ai_reminders.py` 全部断言全绿！

### S2 · 无厂商 177 投影表同步服务 `app/services/jhemr_reminder_projection.py`（45 分钟）
1. 在 `app/schemas.py` 新增 `JhemrProjectionConfig`（字段严格对齐 `PROMPT-00 §三`，默认 `enabled=False`、`pilot_dept_codes=[]`、`target_schema="jhemr"`、`target_table="ai_mrzk_reminder_projection"`、`max_summary_chars=150`），同步加入 `config/config.json.template`。
2. 在 `app/services/jhemr_reminder_projection.py` 实现两大独立模块：
   - **模块 A：纯只读投影快照构建器 `build_reminder_projection_rows(db: Session, *, config: dict | None = None, limit: int = 200) -> list[dict]`**
     - 复刻/共用与 `get_jhemr_ai_reminders` 完全一致的规则筛选（`delivery_mode in ("fileverify_write", "both", "pull_api")` 且开启 `jhemr_reminder_policy.enabled`）、4 CLOB `defer`、`apply_current_result_filter` 与 S1 高危复跑排除口径；
     - 按 `(patient_id, visit_number)` 聚合生成单行精简字典：
       - `patient_id`（字符串）
       - `visit_id`（整数或数字字符串，校验合法性，跳过异常空值）
       - `dept_code` / `dept_name`（来自 `PushLog.discharge_dept` 或 `PushLog.dept`）
       - `high_count`（未闭环高危条数）
       - `block_count`（命中 `policy.block_submit == True` 的未闭环条数）
       - `recheck_pending_count`（处于 `recheck_queued`/`recheck_running`/`edit_detected` 条数）
       - `summary_text`（精简中文问题摘要，**严格剥离任何可能含患者姓名/住院号的字段**，只拼 `[审计类型中文名] 维度/摘要`，并截断至 `<= max_summary_chars`，过滤单引号/控制符防显示错乱）
       - `status`（`OPEN` / `PENDING_RECHECK` / `CLOSED`）
       - `source_max_push_log_id`（当前最新 `PushLog.id`，便于对账）
       - `updated_at`（UTC/本地时间戳）
     - **零外部连接**，完全可在 SQLite 内存库与本地 Demo 上跑通！
   - **模块 B：三重门禁受控写回器 `sync_reminder_projection_to_jhemr(db: Session, *, config: dict | None = None, dry_run: bool = True, connect_fn=None) -> dict`**
     - **标识白名单校验**：对 `target_schema` 与 `target_table` 强制正则 `^[a-zA-Z_][a-zA-Z0-9_]*$`，且硬限制 `target_table == "ai_mrzk_reminder_projection"`（绝不允许动态拼装写入嘉和任何业务表！）；
     - **门禁 1**：若 `not dry_run` 且 `not proj_cfg.enabled` → 直接拦截返回 `{"status": "blocked", "reason": "jhemr_projection_disabled"}`；
     - **门禁 2（写账号分离）**：严禁复用只读 `aizk_user`！仅当 `timeliness.jhemr_write.enabled == True` 且提供独立写连接配置（或测试注入 `connect_fn`）才允许非 `dry_run` 执行，否则返回 `{"status": "blocked", "reason": "jhemr_write_disabled"}`；
     - **门禁 3（科室白名单）**：当 `pilot_dept_codes` 非空时，只同步命中白名单科室的行；非 `dry_run` 时若 `pilot_dept_codes` 为空且未显式允许全院，默认返回 `{"status": "blocked", "reason": "pilot_dept_codes_empty"}` 防止意外全院写爆；
     - **硬编码参数化 UPSERT 模板**：使用 Vastbase/PostgreSQL `INSERT INTO jhemr.ai_mrzk_reminder_projection (...) VALUES (%s, ...) ON CONFLICT (patient_id, visit_id) DO UPDATE SET ...`，以及对已结案病例将对应行更新为 `status='CLOSED', high_count=0, block_count=0`（绝不 `DELETE` 全表）；
     - **`dry_run=True` 模式**：完全不连接 177，返回将同步的行数、科室分布、`high_count`/`block_count` 统计与脱敏样例（患者 ID 统一经 `sha256[:8]` 脱敏）。
3. **调度与预览接口接线**：
   - 在 `app/scheduler.py` 注册 `jhemr_projection_sync`（仅当 `jhemr_projection.enabled == True` 时注册，使用独立锁 `jhemr_projection_sync`，每 5 分钟调用 `sync_reminder_projection_to_jhemr(..., dry_run=False)`）；
   - 新增管理员只读预览接口 `GET /api/integrations/jhemr/projection/preview`（要求 `admin` 角色，内部固定传 `dry_run=True`，返回投影统计与脱敏预览，绝不写库）。

### S3 · 产出规范 `scripts/sql/` 177 Vastbase 可审批脚本包（30 分钟）
严格遵守 `开发起步包/00_AI协作规则.md` §3 命名与文件头规范（写明目标库/方言、用途、参数、关联任务 `068`、预检、验证与回滚说明）：

1. **`scripts/sql/vastbase_ddl_ai_mrzk_reminder_projection_20261202.sql`**：
   - 目标库：`10.10.8.177:5432/jhemr`（Vastbase/openGauss，**仅限人工审批后执行**）；
   - 包含：
     - Part 0 只读预检（确认目标库身份、表尚未存在、账号 `jhemr` 与 `mrzk_timeliness_write` 存在）；
     - Part 1 `CREATE TABLE jhemr.ai_mrzk_reminder_projection (...)`（主键 `(patient_id, visit_id)`，列含 `dept_code`, `high_count`, `block_count`, `recheck_pending_count`, `summary_text VARCHAR(300)`, `status VARCHAR(24)`, `source_max_push_log_id BIGINT`, `updated_at TIMESTAMP`）+ `idx_ai_mrzk_proj_status_dept` 索引；
     - Part 2 最小权限授予：`GRANT SELECT ON jhemr.ai_mrzk_reminder_projection TO jhemr;` 与 `GRANT SELECT, INSERT, UPDATE ON jhemr.ai_mrzk_reminder_projection TO mrzk_timeliness_write;`；
     - Part 3 验收只读查询 + Part 4 完整回滚脚本（`DROP TABLE IF EXISTS jhemr.ai_mrzk_reminder_projection;`）。
2. **`scripts/sql/vastbase_dml_fileverify_ai_reminder_rules_20261202.sql`**：
   - 严格对齐 `review/jhemr-fileverify-056/v4_vastbase_candidate.json` 的 **20 列全列 INSERT**（本院代码 `49557032X`、`CHECK_TYPE=4`、`CATALOG_CODE='0'`、`CURRENT_TIMESTAMP::oradate`、`ENABLE=0`、`PILOT-PENDING` 科室门控）：
     - **`20261202AIQC05`（AI 高危非强制提醒，默认 `TIP_TYPE=2` 软确认带具体摘要）**：
       - `SETTING_SQL`：`select high_count, summary_text from jhemr.ai_mrzk_reminder_projection p where p.patient_id='{1}' and p.visit_id='{2}' and p.status in ('OPEN','PENDING_RECHECK') and p.high_count>0 and p.block_count=0 and exists (select 1 from pat_visit g where g.patient_id='{1}' and g.visit_id='{2}' and g.dept_discharge_from='PILOT-PENDING')`
       - 说明：命中时嘉和原生 `TIP_TYPE=2` 弹窗展示第 2 列 `summary_text` 具体高危内容，询问是否继续完成——医生点「是」照常完成（非强制），点「否」返回修改；若临床希望彻底无「是/否」按钮，按文件内附带 SQL 一键改 `TIP_TYPE=1`（静态纯提示不阻断）！
     - **`20261202AIQC06`（AI 高危按规则强制阻断，默认 `ENABLE=0` + `TIP_TYPE=0`）**：
       - `SETTING_SQL`：`select block_count, summary_text from jhemr.ai_mrzk_reminder_projection p where p.patient_id='{1}' and p.visit_id='{2}' and p.status in ('OPEN','PENDING_RECHECK') and p.block_count>0 and exists (select 1 from pat_visit g where g.patient_id='{1}' and g.visit_id='{2}' and g.dept_discharge_from='PILOT-PENDING')`
       - 说明：只有管理员在系统内将某类规则的 `jhemr_reminder_policy.block_submit` 显式设为 `true` 时，`block_count` 才会 > 0 并触发强阻断；其余全部默认走 `20261202AIQC05` 非强制提醒。
     - 附带 **Part 3 运维切换速查表**：
       - 切换非强制纯提示（`TIP_TYPE=1`） / 带摘要软确认（`TIP_TYPE=2`） / 强阻断（`TIP_TYPE=0`）的单条 `UPDATE`；
       - 单科灰度启用（替换 `PILOT-PENDING` + `ENABLE=1`）；
       - **1 秒紧急停用回滚**（`UPDATE jhemr.jhmr_file_cum_fileverify SET ENABLE=0 WHERE ID IN ('20261202AIQC05','20261202AIQC06');`）。
     - **长度自检**：保证每条 `SETTING_SQL` 长度远小于 `1500` 字节、`TIPMESSGE` 长度远小于 `150` 字符！

### S4 · 自动化测试与静态 SQL 校验（25 分钟）
新建 `tests/test_068_wp03_jhemr_reminders_and_projection.py`，覆盖 **≥13 个用例**：
1. `high_risk_recheck.enabled=False` 时，`ai-reminders` 保持既有逻辑（`status=="rectified"` 即排除）；
2. `high_risk_recheck.enabled=True` 时，高危记录仅 `recheck_queued` / `recheck_still_high` / `awaiting_edit` 不被排除，返回结果带中文 `recheck_status_label`；
3. `high_risk_recheck.enabled=True` 时，高危记录在 `recheck_passed` 或 `manual_waived` 或 `closed` 后正确排除；
4. 中低危记录（若在策略 `severities` 中配置）`status=="rectified"` 仍直接排除；
5. `build_reminder_projection_rows` 正确汇总多条未闭环记录的 `high_count`、`block_count`、`recheck_pending_count`，且 `summary_text` 严格截断 ≤150 字、不含患者姓名/住院号；
6. `sync_reminder_projection_to_jhemr(dry_run=True)` 零外部写连接，正确返回脱敏预览与统计；
7. 门禁拦截：`jhemr_projection.enabled=False` 时非 `dry_run` 被拦截 `jhemr_projection_disabled`；
8. 门禁拦截：`timeliness.jhemr_write.enabled=False` 时非 `dry_run` 被拦截 `jhemr_write_disabled`；
9. 门禁拦截：`pilot_dept_codes=[]` 时非 `dry_run` 被拦截 `pilot_dept_codes_empty`；
10. 非法表名/schema（如试图写 `pat_visit`）被硬拦截抛错；
11. 全门禁开启 + mock 假连接（fake cursor）成功执行参数化 `UPSERT` 并对已结案病例写 `CLOSED`；
12. `GET /api/integrations/jhemr/projection/preview` 鉴权：非 admin 返回 403，admin 返回 200 且无裸患者 ID；
13. 静态 SQL 校验测试：解析 `scripts/sql/vastbase_ddl_ai_mrzk_reminder_projection_20261202.sql` 与 `scripts/sql/vastbase_dml_fileverify_ai_reminder_rules_20261202.sql`，断言含 `ENABLE=0`、`PILOT-PENDING`、`49557032X`、`CURRENT_TIMESTAMP::oradate`、20 列完整、`SETTING_SQL < 1500`、`TIPMESSGE < 150` 且带回滚段。

### S5 · 门禁复检与三件套回执交付（15 分钟）
1. 运行并记录输出至 `review/068-wp03/EXEC_LOG.md`：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_wp06_jhemr_ai_reminders.py tests/test_jhemr_integration.py tests/test_068_wp01_recheck_state_and_detector.py tests/test_068_wp02_recheck_runner_and_scheduler.py tests/test_068_wp03_jhemr_reminders_and_projection.py -q
   .venv\Scripts\python.exe -m compileall app tests scripts
   .venv\Scripts\python.exe scripts/check_naming_convention.py
   .venv\Scripts\python.exe scripts/check_documentation_20261002.py
   .venv\Scripts\python.exe scripts/run_gates_20260906.py --quick
   git diff --check
   ```
2. 按 `PROMPT-00 §五` 输出 `review/068-wp03/{DELIVERY.md,EXEC_LOG.md,TEST_REPORT.md}` 后**立即停止，不继续执行 WP04**。
