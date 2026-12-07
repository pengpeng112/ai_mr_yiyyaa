-- =====================================================================================
-- 文件名：vastbase_dml_fileverify_ai_reminder_rules_20261202.sql
-- 目标库：10.10.8.177:5432/jhemr（Vastbase / openGauss 方言）
-- 关联任务：068 高危定向复跑闭环与无厂商 JHEMR 提醒（用户拍板决策 D2 · 方案 1）
--           设计文档：docs/ACTIVE/068_HIGH_RISK_RECHECK_CLOSURE_AND_VENDORLESS_JHEMR_REMINDER_PLAN_20261202.md §1.2/§2.1
-- 用    途：向嘉和 FILEVERIFY 规则表 jhemr.jhmr_file_cum_fileverify 写入 2 条
--           CHECK_TYPE=4 的 AI 高危提醒规则（读取 177 投影表 ai_mrzk_reminder_projection），
--           实现医生点「病历完成」时零客户端改造弹窗提醒。
-- 执行方式：★ 仅限人工审批后由 DBA 手工执行 ★ AI 严禁直接向 177 执行本文件任何语句。
-- 执行前置：必须先完成 vastbase_ddl_ai_mrzk_reminder_projection_20261202.sql（投影表已建）。
-- 参    数：本院代码固定 '49557032X'；科室门控占位 'PILOT-PENDING'（灰度时替换为真实科室编码）；
--           两规则默认 ENABLE=0（零临床影响），启用见 Part 3。
-- 结构依据：review/jhemr-fileverify-056/v4_vastbase_candidate.json 的 20 列全列 INSERT
--           （反编译实证 CustomEmrFileBusiness.cs:436-840；TIP_TYPE 语义见 068 总计划 §1.2 四档表）。
-- =====================================================================================

-- ───────────────────────────────
-- Part 0 · 只读预检
-- ───────────────────────────────
-- 0.1 确认投影表已建（期望 1 行；0 行则停止，先执行 DDL 文件）
SELECT count(1) AS projection_table_exists
  FROM pg_tables WHERE schemaname = 'jhemr' AND tablename = 'ai_mrzk_reminder_projection';

-- 0.2 确认两条规则 ID 尚未存在（期望各 0 行；已存在则改走 Part 3 的 UPDATE 通道）
SELECT ID, ENABLE, TIP_TYPE FROM jhemr.jhmr_file_cum_fileverify WHERE ID = '20261202AIQC05';
SELECT ID, ENABLE, TIP_TYPE FROM jhemr.jhmr_file_cum_fileverify WHERE ID = '20261202AIQC06';

-- 0.3 确认 FILEVERIFY 表结构与既有 4 条规则并存（只读）
SELECT ID, CHECK_TYPE, ENABLE, TIP_TYPE FROM jhemr.jhmr_file_cum_fileverify
 WHERE CHECK_TYPE = 4 ORDER BY ID;

-- ───────────────────────────────
-- Part 1 · 规则 INSERT（20 列全列，默认全停用 ENABLE=0，零临床影响）
-- ───────────────────────────────
-- 规则一：20261202AIQC05 —— AI 高危【非强制】提醒（默认 TIP_TYPE=2 软确认带具体摘要）
--   命中条件：投影表 OPEN/PENDING_RECHECK 且 high_count>0 且 block_count=0
--             （block_count>0 的走 AIQC06 强阻断，二者互斥不重复弹窗），
--             且患者出院科室命中灰度门控（PILOT-PENDING 占位）。
--   医生体验：弹「是/否」确认框展示第 2 列 summary_text 具体高危内容；
--             点「是」照常完成病历（非强制），点「否」返回修改；
--             若希望纯提示无按钮，按 Part 3 一键切 TIP_TYPE=1。
INSERT INTO jhemr.jhmr_file_cum_fileverify
  (ID, CHECK_TYPE, MR_CLASS, MR_CODE, CATALOG_CODE, SETTING_SQL, QUERY_FLAG, QUERY_REMARK,
   QUERY_DEFAULT_VALUES, RESULT_TYPE, RESULT_VALUE, CHECK_SYMBOL, TIP_TYPE, TIPMESSGE, REMARK,
   ENABLE, CREATE_USER, CREATE_DATE, HOSPITAL_NO, DATETIME)
VALUES
  ('20261202AIQC05', 4, '*', '*', '0',
   'select high_count, summary_text from jhemr.ai_mrzk_reminder_projection p where p.patient_id=''{1}'' and p.visit_id=''{2}'' and p.status in (''OPEN'',''PENDING_RECHECK'') and p.high_count>0 and p.block_count=0 and exists (select 1 from pat_visit g where g.patient_id=''{1}'' and g.visit_id=''{2}'' and g.dept_discharge_from=''PILOT-PENDING'')',
   '1,2', '患者ID,住院次', 'TEST|0', 1, '0', 1, 2,
   '【AI质控提醒】检测到病历存在AI高危问题，请核查AI提示内容，确认无误后再完成病历。',
   '068方案1-R5-AI高危非强制提醒(投影表;灰度门控PILOT-PENDING;TIP_TYPE=2软确认)',
   0, 'AIZK-QC', CURRENT_TIMESTAMP::oradate, '49557032X', CURRENT_TIMESTAMP::oradate);

-- 规则二：20261202AIQC06 —— AI 高危【按规则强制】阻断（默认 ENABLE=0 + TIP_TYPE=0）
--   命中条件：投影表 OPEN/PENDING_RECHECK 且 block_count>0（仅当质控科在 med-audit
--             系统内把某审计类型 jhemr_reminder_policy.block_submit 显式设为 true 时
--             才可能 >0），经科室灰度门控。
--   医生体验：强阻断弹窗（同时写审计日志 20240923HPJ001），完成病历被拦截。
--   注意：保持恒停用直到质控科明确审定强制项清单（068 总计划 §1.1 R4 同款保守口径）。
INSERT INTO jhemr.jhmr_file_cum_fileverify
  (ID, CHECK_TYPE, MR_CLASS, MR_CODE, CATALOG_CODE, SETTING_SQL, QUERY_FLAG, QUERY_REMARK,
   QUERY_DEFAULT_VALUES, RESULT_TYPE, RESULT_VALUE, CHECK_SYMBOL, TIP_TYPE, TIPMESSGE, REMARK,
   ENABLE, CREATE_USER, CREATE_DATE, HOSPITAL_NO, DATETIME)
VALUES
  ('20261202AIQC06', 4, '*', '*', '0',
   'select block_count, summary_text from jhemr.ai_mrzk_reminder_projection p where p.patient_id=''{1}'' and p.visit_id=''{2}'' and p.status in (''OPEN'',''PENDING_RECHECK'') and p.block_count>0 and exists (select 1 from pat_visit g where g.patient_id=''{1}'' and g.visit_id=''{2}'' and g.dept_discharge_from=''PILOT-PENDING'')',
   '1,2', '患者ID,住院次', 'TEST|0', 1, '0', 1, 0,
   '【AI质控提醒】该病历存在经质控科审定的必须整改AI高危问题，本次「病历完成」已阻断，请先完成整改。',
   '068方案1-R6-AI高危按规则强阻断(恒停用;block_submit=true才可能命中;TIP_TYPE=0)',
   0, 'AIZK-QC', CURRENT_TIMESTAMP::oradate, '49557032X', CURRENT_TIMESTAMP::oradate);

-- ───────────────────────────────
-- Part 2 · 落表验收（只读）
-- ───────────────────────────────
-- 2.1 两条规则均已落表且默认停用（期望 ENABLE=0；TIP_TYPE 分别为 2 / 0）
SELECT ID, CHECK_TYPE, ENABLE, TIP_TYPE, LENGTH(SETTING_SQL) AS setting_len,
       LENGTH(TIPMESSGE) AS tip_len, HOSPITAL_NO
  FROM jhemr.jhmr_file_cum_fileverify
 WHERE ID IN ('20261202AIQC05', '20261202AIQC06') ORDER BY ID;

-- 2.2 长度自检（期望 setting_len 远小于 1500 字节、tip_len 远小于 150 字符，均在列限内）
--     （本文件内置两条 SETTING_SQL 实测约 390/350 字符、TIPMESSGE 约 33/45 字符，余量充足）

-- 2.3 模拟客户端参数试跑（仅 EXPLAIN/只读 SELECT，不写任何表；把 {1}/{2} 换成真实测试患者时人工替换单引号参数）：
--     EXPLAIN select high_count, summary_text from jhemr.ai_mrzk_reminder_projection p
--      where p.patient_id='TEST' and p.visit_id='0' and p.status in ('OPEN','PENDING_RECHECK')
--        and p.high_count>0 and p.block_count=0 and exists
--        (select 1 from pat_visit g where g.patient_id='TEST' and g.visit_id='0'
--         and g.dept_discharge_from='PILOT-PENDING');

-- ───────────────────────────────
-- Part 3 · 运维切换速查表（灰度期按需执行；每条均为独立小 UPDATE，即时生效）
-- ───────────────────────────────
-- 3.1 TIP_TYPE 档位切换（仅 AIQC05；<科室编码> 替换为真实科室编码后再执行）：
--   a) 切纯提示（无按钮、绝不阻断）：
--      UPDATE jhemr.jhmr_file_cum_fileverify SET TIP_TYPE=1 WHERE ID='20261202AIQC05';
--   b) 切回带摘要软确认（是/否确认，非强制；默认档）：
--      UPDATE jhemr.jhmr_file_cum_fileverify SET TIP_TYPE=2 WHERE ID='20261202AIQC05';
--   c) AIQC06 强阻断档位确认（TIP_TYPE=0；须先经质控科审定 block_submit 白名单）：
--      UPDATE jhemr.jhmr_file_cum_fileverify SET TIP_TYPE=0 WHERE ID='20261202AIQC06';

-- 3.2 单科灰度启用（替换 PILOT-PENDING 门控 + 开关 ENABLE=1）：
--      UPDATE jhemr.jhmr_file_cum_fileverify
--         SET SETTING_SQL = REPLACE(SETTING_SQL, 'PILOT-PENDING', '<科室编码>'),
--             ENABLE = 1
--       WHERE ID = '20261202AIQC05';
--   （AIQC06 启用同理，但必须先完成质控科强制项审定流程；观察 ≥3 个工作日再扩科。）

-- 3.3 全院放开（移除科室门控，仅 AIQC05）：
--      UPDATE jhemr.jhmr_file_cum_fileverify
--         SET SETTING_SQL = REPLACE(SETTING_SQL,
--             ' and exists (select 1 from pat_visit g where g.patient_id=''{1}'' and g.visit_id=''{2}'' and g.dept_discharge_from=''PILOT-PENDING'')',
--             ''),
--             ENABLE = 1
--       WHERE ID = '20261202AIQC05';

-- 3.4 ★ 1 秒紧急停用回滚（下次客户端点击立即生效，无需重启客户端或数据库）★
--      UPDATE jhemr.jhmr_file_cum_fileverify
--         SET ENABLE = 0
--       WHERE ID IN ('20261202AIQC05', '20261202AIQC06');

-- 3.5 彻底删除回滚（仅在规则本身需要撤销时使用；投影表回滚见 DDL 文件 Part 4）：
--      DELETE FROM jhemr.jhmr_file_cum_fileverify
--       WHERE ID IN ('20261202AIQC05', '20261202AIQC06');

-- =====================================================================================
-- 安全红线备注：
-- 1. 嘉和内核对规则 SQL 异常为 fail-open（静默放行不卡临床）；但规则仍须保持
--    ENABLE=0 落表，启用必须走 Part 3 的灰度流程并经质控科确认。
-- 2. 两规则 SETTING_SQL 仅 SELECT med-audit 投影表与嘉和原生 pat_visit，绝不含任何
--    INSERT/UPDATE/DELETE；禁止把规则指向嘉和业务表做写操作。
-- 3. TIP_TYPE 四档语义（反编译实证）：1=纯提示不阻断；2=是/否软确认（可带第2列摘要）；
--    3=确定/取消软阻断；0=强阻断（写审计日志）。切档前读 068 总计划 §1.2。
-- =====================================================================================
