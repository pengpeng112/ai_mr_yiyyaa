---
name: ai-mrzk-triage-and-handoff
description: >-
  AI 病历质控系统（ai_mrzk / 10.10.8.84 med-audit）只读线上排障、他方 AI 交付物走查与防呆执行提示词生成规程。
  当用户要求排查 10.10.8.84 质控不通/报错、审查本地开发记录或前端界面、
  或生成给其他 AI 执行的修复/优化/测试任务书提示词时激活本技能。
---

# AI 病历质控（ai_mrzk）只读排障、交付审查与防呆提示词规程

## 1. 安全与红线前置检查
1. 启动与登机前必读本仓 `AGENTS.md` 与 `docs/ACTIVE/063_PROJECT_HANDOVER_AND_JHEMR_INTEGRATION_MAP_20261119.md`（若本机可访问外部运维仓且需核查堡垒机命令细节，可选参考只读文档 `E:\嘉和\docs\通用-环境与连接\63-服务器只读检查手册与速查卡.md`；无法访问时以本仓 `063` 为准，不得据此阻塞）。
2. 默认**严格只读**：严禁未经用户当次明确授权重启容器、修改服务器文件、执行数据库写操作或 DDL/DCL（如 `GRANT` / `ALTER VIEW`），严禁启动 `app.main` 或 `init_db()` 做只读探查。
3. 凭据仅在内存中按需读取或走环境变量，**严禁在脚本字面量、命令行回显、日志或回复中输出明文口令、`SECRET_KEY`、API Key 或真实患者姓名/住院号（6 位及以上数字号段脱敏为 `<ID>`）**。

## 2. 线上故障 4 步只读取证法（消除猜测，先抓铁证）
当用户反馈「AI 质控不通 / 定时不跑 / 页面报错」时，用单次只读诊断脚本在 `10.10.8.84` `med-audit` 容器内顺序核验：
1. **容器与写闸门状态**：核 `docker ps`、`UI_DEFAULT_ENTRY`、`SECRET_KEY` 是否存在（仅打印布尔与长度），以及时效写闸（`jhemr_write.enabled`、`insert_monitor_enabled`、`notify_mode`、`JHEMR_INTEGRATION_ENABLED`）是否保持安全关闭。
2. **前后端版本撕裂比对（MD5 Diff）**：计算容器 `/app/app/` 核心 `.py` 文件**及非 `.py` 运行期数据资产（如 `app/services/qc_audit_catalog.json`）**与本地 `app/` 的 MD5，识别是否存在「新前端 + 旧后端」局部热更错位；比对时须排除 Windows CRLF 与 Linux 容器 LF 导致的纯换行符假差异，核实未提交集合必须以 `git status` + `git log` 为准（不转抄旧任务板过时描述）。
3. **数据源与视图健康穿透**：
   - 检查 `/app/logs/app.log` 尾部非时效报错（重点识别 `ORA-04063` 视图失效、`ORA-24459` 连接池耗尽、Vastbase 超时）；
   - 若遇 `ORA-04063`（如 `JHEMR.V_QYBR` / `V_CYBR`），只读查 `ALL_OBJECTS`、`ALL_ERRORS`、`ALL_DEPENDENCIES` 定位失效子视图，并用 `SELECT 1 FROM HIS.<基表> WHERE 1=0` 验证会话级角色查询权是否仍为 `SELECT_OK`，并核查 `app/services/oracle_patient_view_compat.py` 降级链路是否生效。
4. **Dify 连通性只读验证**：复用 `ConfigParser.parse_dify_config` 解密内存态 Key（不打印），请求 `GET {base_url}/parameters` 验证是否返回 `HTTP 200`，区分「上游取数断」与「下游 Dify 断」。
5. **Windows PowerShell 只读脚本规范与原字节归档**：复杂只读探查严禁拼含 `<`、多行 SQL 或嵌套引号的内联 `python -c "..."`（极易触发 PowerShell 解析报错）；统一先将只读脚本写入会话临时 `scratch/*.py` 文件，再执行 `python "<脚本路径>"`。文件原字节归档/搬移（尤其 `.yml`/`.md`）统一用 `write_bytes(read_bytes())` / `shutil.copy2` 并校验 SHA-256，禁 `write_text()` 改写 `\r\n`；PowerShell `Get-ChildItem -Filter` 不接受数组，多模式检索改用 `Where-Object Name -match "..."`。
6. **慢查询与空转快速定位锚点**：
   - 查 `MED_TL_SCAN_RUN` 最近 10 轮耗时与 `events_updated`（若每 5 分钟耗时 >30s 且 `events_updated` 达数千，优先查 `scanner.py` 是否对未变/终态行无条件刷 `last_scan_at`）；
   - 查 `MED_PUSH_LOG` 列表/统计接口是否未 `defer()` 4 个 CLOB、是否重复跑 `_stats_metadata` 全表扫或 `dbms_lob.instr`；
   - 查 `med-prearchive` 0 数据先看容器 `prearchive.prod.json` 的 `service.anchor_mode`（非顶层；`177` 上 `finished_date_time` 全 NULL）与 `sources.*.enabled`；
   - `177` Vastbase（`jhemr` 库）实证锚点：6 个业务 Schema 为 `jhemr`/`jhnis`/`jhcdr`/`jhfile`/`report`/`public`；模板主表为 `jhemr.jhmr_templet_index`（非 `mr_templet_index`）；原生锁定开关表 `jhemr.goal_setting_table` 键列为 `settingid`/`settingvalue`（非 `goal_item`/`goal_value`）；`jhemr.pats_in_hospital` 残留已出院行（须联 `pat_visit` 加 `discharge_date_time IS NULL`），且 `MED_TL_EVENT` 患者出院超 7 天滚出扫描窗后 `OVERDUE` 会僵死并持续刷写 `overdue_minutes`；
   - `216` Oracle `HIS.ORDERS` 实证锚：89 列、自带索引 `PK_ORDERS(PATIENT_ID,VISIT_ID,ORDER_NO,ORDER_SUB_NO)` 与 `IND_1_ORDERS(START_DATE_TIME)`；有效状态 `ORDER_STATUS IN ('2','3','6')`（排除 `4/5/8`）；`ORDER_CLASS` 实证 `A` 西药（前 4 名为氯化钠溶媒需滤）、`AA` 备血/嘱托、`X` 输血、`H` 护理、`I` 膳食、`F` 手术抢救、`E`/`Z` 须白名单、`C`/`D` 剔除；
   - `84` 线上巡检锚：单 worker 下测 `/api/stats/*` 耗时须避开 `timeliness_scan` 并发窗口；`docker commit` 后未重启的在跑容器 `docker inspect .Image` 显示启动前旧 SHA 属正常。

## 3. 审查他方交付物的 9 项必查清单
1. **无损编辑契约**：表单抽屉保存时是否会洗丢未接管的 JSON 字段（`rawExtras`）？是否有真实种子 `diff === []` 往返单测？
2. **查询与锁安全**：是否存在大视图 `OR` 双列批查慢 SQL？CLI / 后台任务被杀后是否会残留调度锁？异常分支是否 100% 归还数据库连接？
3. **部署完整性**：部署脚本推送文件清单是否漏拷依赖的后端路由/服务文件**及非 `.py` 运行期数据资产（如 `app/services/qc_audit_catalog.json`）**？是否清理了 `__pycache__` 并 `docker commit` 固化镜像？
4. **认证与安全头**：写请求是否兼容 `security_middleware.py` 的 `X-Requested-With` CSRF 校验？H5 是否严格零内联 `<script>` 且状态使用 `Vue.reactive(state)`？权限未加载时是否 fail-closed？
5. **医务端界面体验**：所有输入框是否有固定中文标签（而非仅靠 `placeholder`）？是否消除了英文状态码/`high-medium-low`/`NULL`/`BFF`/裸 `JSON.stringify`？操作列按钮是否过多挤压？
6. **生产 SQL 实表与分组契约实证**：新增 Oracle SQL 质控源凡使用 `{dept_filter}` 或参与双模式调度注入，主表别名 `a` 必须为 `jhemr.v_qybr a`（否则展开 `a."所在科室编码"`/`a."出院日期"` 必报 `ORA-00904`），且 SELECT 列必须输出 `normalize_source_record` 强校验的 `patient_id` + `visit_number`（防 100% 静默丢包）。
7. **对账与状态流转权威匹配校验**：时效历史对账/补跑逻辑转终态时，必须按事件对应 `TLRuleVersion.target_json` 调用 `app.timeliness.engine.matchers.find_completion()` 精确匹配目标文书，严禁以“该住院次存在任意已签文书”宽口径结案（防把《入院记录》误判为已完成《出院记录》/查房）。
8. **业务有效集与角色写权限双查**：新增查询 `MED_PUSH_LOG` 的接口除 `defer(4 CLOB)` 外，必须核查是否套用 `apply_current_result_filter()`（剔除 `superseded_by` 与 `contract_valid=0`）并兼容 `discharge_dept`；新增闭环/写端点严禁仅拦截 `his_virtual` 而放行 `timeliness_reader` 等只读角色，须查显式写权限集合。
9. **跨端契约字面量与嵌套配置键对照**：端到端核对前端传参/DOM ID 与后端/模板字面量（如 H5 排序枚举 `oldest` vs `overdue`、PC 卡片锚点 `issue-card-${key}`、配置嵌套键 `channel["config"]["url"]` 而非顶层 `url`），避免各端独立 mock 全绿却真实联动 400/失效。

## 4. 给其他执行 AI 生成「防呆任务书提示词」的标准结构
当用户要求生成提示词交给其他 AI 执行时，提示词必须具体到文件路径、字段名与验收动作，包含以下 5 段：
1. **红线声明**：明确禁写库 IP（`177`/`216`）、保持关闭的写闸开关、禁 `git reset/commit/push`、脱敏要求、部署前打回滚镜像 tag + tar 备份要求。
2. **根因与事实锚点**：把已只读查明的报错原文、失效视图/表名、版本差异文件清单直接喂给执行 AI，禁止执行 AI 盲猜或乱改无关配置。
3. **分阶段精确指令**：指名具体修改文件、函数职责、兼容降级策略（如 `HIS.*` 基表内联降级 + 5 分钟熔断记忆）及前端具体组件改造项。
4. **本地门禁与线上只读冒烟矩阵**：要求 `pytest` + `typecheck` + `vitest` + `npm run build` 全绿，并列出按业务域划分的只读/`dry_run=true` 冒烟清单（严禁触发真实批量计费推送或业务写库）。
5. **交付留痕**：要求产出 `review/` 体检报告并登记 `开发起步包/01_统一修改记录.md` 与 `02_协作任务板.md`。
6. **交付前强制代码事实核验门禁（禁止凭记忆写提示词）**：任何多包整改计划或提示词交付给执行 AI 前，必须用 grep/脚本对照真实源码核对 5 项事实，防止弱执行 AI 按虚构名称写炸代码：
   - **前端路由与菜单 ID**：以 `frontend/src/router/route-manifest.ts` 与 `app/routers/menu.py` 为准（特别警惕：菜单 ID `workbench` 是归档前核查页，质控总览是 `dashboard`）；
   - **后端既有端点与返回契约**：优先在现有端点上做向后兼容扩展，不改列表返回类型（如需分页另开 `/paged`），不改已有参数名（如 `/api/users` 用 `limit` 而非 `page_size`）；
   - **ORM 真实字段与业务口径**：直接核对 `app/models.py` 与 `app/timeliness/models.py`（如 `TLEvent` 为 `t0`/`deadline` 无 `lock_status`、`User` 无 `emp_no` 且全院同步员工 `username` 即工号、「锁定次数/排名」以 `TLApproval` 为准）；
   - **复用既有能力防重造轮子**：先扫描 `prearchive_service/` 与 `app/services/` 已有实现（如 `RuleService.import_files`、`backtest_v2`、`outbox.DeliveryWorker`、`state.TERMINAL_STATUSES`、`jhemr_integration._verify_request`），禁止另造平行模块；
   - **Windows 可直接执行的命令**：`pytest` 必须写完整文件名（PowerShell 不展开 `*.py` 通配符），前端统一用 `npm run typecheck` / `npm run test:unit` / `npm run build` 且单测落 `frontend/tests/unit/`；
   - **既有单测源码/文本硬断言预检**：凡涉及重构既有前端页或手机端 H5（如 `PatientQcDetailView.vue`、`timeliness_h5.*`），写提示词前必须先读对应 `frontend/tests/unit/*.test.ts`，把其中 `toContain(...)` 强断言的文案/类名/默认启动请求显式写入 `PROMPT-00` 护栏（保留为默认回退或懒加载），防止执行 AI 改文案即炸单测。
7. **多包共用 `PROMPT-00` 事实基线**：工作包 ≥3 个时，单独生成 `PROMPT-00_通用事实基线与勘误_必读.md` 固化核验过的路由/端点/字段/命令与「真实代码 > `PROMPT-00` > `PROMPT-WPxx`」冲突裁定规则；每个工作包强制落地 `review/<plan>-wpNN/{git_status_before.txt, exec-log.md, DELIVERY.md}` 支持断点续跑。
8. **面向弱前端 AI 的合理拆包与发布分离**：单包重构复杂前端页（尤其是单行压缩大模板页）不超过 **2～3 页**，开工前强制检索并保留单测/E2E 引用的 `data-testid` 与关键中文文案；本地开发包与生产发布包（MD5 防撕裂预检 → 备份 → 发布 → 只读冒烟 → 低峰 DDL → 分批回填，每步单独审批）必须拆分。
