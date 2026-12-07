-- =====================================================================================
-- 文件名：vastbase_ddl_ai_mrzk_reminder_projection_20261202.sql
-- 目标库：10.10.8.177:5432/jhemr（Vastbase / openGauss 方言，兼容 PostgreSQL 9.x+ 语法）
-- 关联任务：068 高危定向复跑闭环与无厂商 JHEMR 提醒（用户拍板决策 D2 · 方案 1）
--           设计文档：docs/ACTIVE/068_HIGH_RISK_RECHECK_CLOSURE_AND_VENDORLESS_JHEMR_REMINDER_PLAN_20261202.md §2.1
-- 用    途：创建「AI 质控提醒」独立投影表 jhemr.ai_mrzk_reminder_projection。
--           嘉和客户端「病历完成」（FILEVERIFY CHECK_TYPE=4）经规则 SQL 只读本表，
--           实现零客户端改造的高危弹窗提醒；med-audit 侧仅经受控写回器 UPSERT 本表。
-- 执行方式：★ 仅限人工审批后由 DBA 手工执行 ★ AI 严禁直接向 177 执行本文件任何语句。
-- 参    数：无外部参数（全部字面量）；schema 固定 jhemr；表名固定 ai_mrzk_reminder_projection。
-- 授权原则：最小权限——客户端账号 jhemr 仅 SELECT；应用写账号 mrzk_timeliness_write
--           仅 SELECT/INSERT/UPDATE（无 DELETE/DDL；禁复用只读 aizk_user）。
-- =====================================================================================

-- ───────────────────────────────
-- Part 0 · 只读预检（执行前逐条确认，全部只读）
-- ───────────────────────────────
-- 0.1 确认连的是目标库（期望 jhemr / 177 实例，非本地或 216）
SELECT current_database(), current_user, inet_server_addr(), version();

-- 0.2 确认目标表尚未存在（期望返回 0 行；已存在则停止执行 Part 1，走 Part 4 评估）
SELECT schemaname, tablename FROM pg_tables
 WHERE schemaname = 'jhemr' AND tablename = 'ai_mrzk_reminder_projection';

-- 0.3 确认两个账号已存在（期望各返回 1 行；缺账号先走账号审批流程，勿继续）
SELECT rolename FROM pg_roles WHERE rolename = 'jhemr';
SELECT rolename FROM pg_roles WHERE rolename = 'mrzk_timeliness_write';

-- 0.4 确认规则依赖的基表可访问（嘉和原生表，只读探查）
SELECT count(1) FROM jhemr.pat_visit LIMIT 1;

-- ───────────────────────────────
-- Part 1 · 建表 + 索引
-- ───────────────────────────────
-- 列语义（与 app/services/jhemr_reminder_projection.py UPSERT 模板一一对应）：
--   patient_id/visit_id      ：业务身份（HIS 患者ID + 住院次），联合主键（幂等 UPSERT 键）
--   dept_code/dept_name      ：出院科室编码/名称（取 PushLog.discharge_dept，回退 dept）
--   high_count               ：该病例未闭环高危条数
--   block_count              ：命中 jhemr_reminder_policy.block_submit=true 的未闭环条数
--   recheck_pending_count    ：处于 recheck_queued/recheck_running/edit_detected 的条数
--   summary_text             ：≤150 字脱敏中文摘要（服务侧截断清洗，列余量 300）
--   status                   ：OPEN / PENDING_RECHECK / CLOSED
--   source_max_push_log_id   ：来源最新 PushLog.id（对账用）
--   updated_at               ：同步时间戳
CREATE TABLE jhemr.ai_mrzk_reminder_projection (
    patient_id             VARCHAR(64)  NOT NULL,
    visit_id               BIGINT       NOT NULL,
    dept_code              VARCHAR(64)  DEFAULT '',
    dept_name              VARCHAR(128) DEFAULT '',
    high_count             INTEGER      DEFAULT 0,
    block_count            INTEGER      DEFAULT 0,
    recheck_pending_count  INTEGER      DEFAULT 0,
    summary_text           VARCHAR(300) DEFAULT '',
    status                 VARCHAR(24)  DEFAULT 'OPEN',
    source_max_push_log_id BIGINT,
    updated_at             TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_ai_mrzk_reminder_projection PRIMARY KEY (patient_id, visit_id)
);

-- FILEVERIFY 规则按 status + dept 过滤查询（20261202AIQC05/06 的 WHERE 条件走此索引）
CREATE INDEX idx_ai_mrzk_proj_status_dept
    ON jhemr.ai_mrzk_reminder_projection (status, dept_code);

-- ───────────────────────────────
-- Part 2 · 最小权限授予（账号缺任一均须先补账号再授权）
-- ───────────────────────────────
-- 2.1 嘉和客户端账号：只读（FILEVERIFY 规则 SELECT 用）
GRANT USAGE ON SCHEMA jhemr TO jhemr;
GRANT SELECT ON jhemr.ai_mrzk_reminder_projection TO jhemr;

-- 2.2 med-audit 应用写账号：仅增改，无删除无 DDL（严禁复用只读 aizk_user）
GRANT USAGE ON SCHEMA jhemr TO mrzk_timeliness_write;
GRANT SELECT, INSERT, UPDATE ON jhemr.ai_mrzk_reminder_projection TO mrzk_timeliness_write;

-- ───────────────────────────────
-- Part 3 · 建后只读验收
-- ───────────────────────────────
-- 3.1 结构核对：期望 11 列 + 主键 (patient_id, visit_id)
SELECT column_name, data_type, character_maximum_length
  FROM information_schema.columns
 WHERE table_schema = 'jhemr' AND table_name = 'ai_mrzk_reminder_projection'
 ORDER BY ordinal_position;

-- 3.2 索引核对：期望 pk + idx_ai_mrzk_proj_status_dept
SELECT indexname FROM pg_indexes
 WHERE schemaname = 'jhemr' AND tablename = 'ai_mrzk_reminder_projection';

-- 3.3 账号视角冒烟（分别以 jhemr / mrzk_timeliness_write 登录执行）：
--     SELECT count(1) FROM jhemr.ai_mrzk_reminder_projection;   -- 两账号均应成功
--     INSERT INTO jhemr.ai_mrzk_reminder_projection(patient_id, visit_id) VALUES ('SMOKE', 1);
--     -- jhemr 账号应报权限拒绝；mrzk_timeliness_write 应成功，随后回滚该冒烟行：
--     DELETE FROM jhemr.ai_mrzk_reminder_projection WHERE patient_id='SMOKE';  -- 仅 DBA 冒烟清理

-- ───────────────────────────────
-- Part 4 · 完整回滚脚本（审批后仍可整体撤销）
-- ───────────────────────────────
-- 回滚前置：确认 med-audit 侧 jhemr_projection.enabled 已先置 false（停同步），
--           且 FILEVERIFY 规则 20261202AIQC05/06 已 ENABLE=0（见 DML 文件 Part 3）。
-- DROP TABLE IF EXISTS jhemr.ai_mrzk_reminder_projection;
-- （索引随表级联删除；账号与 schema 保留不回收，不影响嘉和任何业务表）

-- =====================================================================================
-- 安全红线备注：
-- 1. 本表是 med-audit 与嘉和之间唯一新增写入通道；任何指向嘉和业务表
--    （jhmr_file_index / pat_visit / jhmr_file_cum_fileverify 之外的表）的写入均违规。
-- 2. 写回器（app/services/jhemr_reminder_projection.py）含标识白名单 + 三重门禁，
--    表名/schema 硬编码校验与本文件 Part 1 的表定义强一致，任一侧改动须同步评审。
-- 3. 本文件与 vastbase_dml_fileverify_ai_reminder_rules_20261202.sql 配套：
--    先建表（本文件）→ 再落规则（DML 文件）→ 最后在 med-audit 侧按灰度节奏开开关。
-- =====================================================================================
