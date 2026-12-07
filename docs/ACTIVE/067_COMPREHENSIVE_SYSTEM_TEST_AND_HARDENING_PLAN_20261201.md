# 067 · 系统全面架构/界面体检报告与 6 包 2 小时+ 深度功能/接口测试总计划

> **建立日期**：2026-12-01  
> **联合审阅**：Antigravity（主控 + 生产 4 日只读取证）× Codex CLI `0.172.0` / `gpt-6.2-sol`（独立只读代码审计，双 AI 交叉核验）  
> **定位**：继 `066R` / `066R2` 与 Dify `V6.2` 上线稳定运行 4 天（`2026-11-28 ~ 2026-12-01`）后的**全系统深度质量测试、全量 334 接口覆盖验证、前端「黄金三原则」实测、以及第 7 类医嘱质控转正裁决总纲**。  
> **安全与授权边界（铁律）**：
> 1. **纯测试取证、严禁改业务代码**：全部 6 个测试包严禁修改 `app/`、`frontend/src/`、`static/`、`prompts/`、`config/`、`prearchive_service/`、`scripts/` 下任何既有业务/配置/测试文件；发现缺陷（含已定位的 P0/P1）仅记录铁证至固定回执，由主控统一复核后另立修复包处理。
> 2. **生产环境 100% 严格只读**：`10.10.8.84` / `10.10.8.216` / `10.10.8.177` 严禁任何写入、重启、触发真实 Dify 推送或企微外发；全部写接口、并发故障注入、浏览器交互与越权验证**必须在本地隔离 Demo（`18080` + sidecar `18600`）与独立测试夹具中执行**。
> 3. **零 PHI / 零密钥落盘**：所有回执仅允许出现 `P-<sha256[:8]>` 脱敏指纹与表主键 ID（`push_log_id`/`event_id`/`issue_id`），严禁写入真实患者姓名、住院号、6 位及以上原始患者号、手机号、API Key 或口令。
> 4. **零 Git 写操作**：严禁执行 `git add/commit/push/reset/clean/checkout --`。

---

## 一、双 AI（Antigravity × Codex）交叉审计核心结论速览

### 1.1 近 4 天生产质控运行态势（`2026-11-28 ~ 2026-12-01` 只读实证）
- **核心收益全部坐实**：
  - 双容器 `med-audit`（`096ad4382632`）与 `med-prearchive`（`ef4e5f4846c6`）连续 4 天健康无重启，宿主机磁盘剩余 `40G`（使用率 40%）。
  - `discharge_final` 下午超时雪崩由 `11-26` 的 68 例降至 **连续 4 天 `0` 超时**（`discharge_vs_frontpage` 601 例均耗 43.7~48.4s、`surgery_chain` 323 例 `0` 超时、`syssvsscbc` 168 例均耗 15.9s）。
  - `admission_vs_first_progress` 截断回归由 `10.7%~15.4%` 骤降至 **`0.51%`（6 / 1,176）**。
  - `med-prearchive` `066R2` 4 天 683 例中 `R-TIME-FIRST-WARD-ROUND-48H` 产出 `381 pass` + `140 time_limit` + `32` 日间手术豁免（`OUTBOX=0`/`DELIVERY_LOG=0`），彻底扭转此前 100% `doc_not_found`。
  - 第 7 类 `orders_vs_progress_nursing` 4 天 725 例 100% 运行 `6.2.0 / formal_high_gate_v4`，拦截 8 例幻觉、实际落库红高危 = `0`、企微外发 = `0`（仅 2 例已停嘱候补 `275949`/`275902` 经后端降为中危，后续可在 `gate_core.js` 补 1 行 `[已停嘱]` 硬排除）。
- **需重点纳入测试与后续治理的现网隐患**：
  1. **时效扫描 `reconcile_stale_active_events` 队头阻塞（LIVE P1）**：近 4 天 1,071 轮扫描虽 0 失败，但均耗高达 `84.5s`（峰值 `124s`），每轮均出现 `reconcile: {candidates: 200, reconciled_completed: 0, reconciled_frozen: 0}`——源码 [scanner.py:1166-1214](../../app/timeliness/scanner.py) 每次按最早 `deadline` 取前 200 条孤儿记录（`discharge_date_time IS NULL`），`continue` 未做冷却标记导致每 5 分钟死循环空查并饿死后方新出院记录（`OVERDUE` 4 天增长至 `4,376`）。
  2. **Oracle `JHEMR` 表空间中期容量**：虽已开 `AUTOEXTENSIBLE=YES`，但 `JHEMR` 已用 `21.49 / 30 GB`（71.6%），须关注 `MED_PUSH_LOG` 4 大 CLOB 留存清理策略与上限扩容。

### 1.2 双 AI 源码交叉核验确认的高危缺陷（须在本轮 6 包测试中复现取证）
1. **P0 · 手工覆盖重跑 `suppress` 漏掉通用通知通道**：[push.py:74-85](../../app/routers/push.py) 默认置 `alert_policy="suppress"` 却同时置 `notify_enabled=True`，[bulk_push_executor.py:504](../../app/services/bulk_push_executor.py) 仍按 `notify_enabled` 发通用通知。
2. **P0 · 跨入口权限口径分裂**：[logs.py:921-936](../../app/routers/logs.py) `GET /api/logs/{log_id}/marker` 仅鉴登录无 `view_reports`/科室范围校验；[patient_qc.py:1154-1215](../../app/routers/patient_qc.py) `POST /api/patient-qc/feedback/quick-action` 缺少显式反馈写权限检查（只读角色若同科室可写整改并置 `suppress_ai_push=True`）。
3. **P1 · `/report/{log_id}` 打印/返回按钮被 CSP 阻断**：[report.py:316-317](../../app/routers/report.py) 使用内联 `onclick`，被 [security_middleware.py:22](../../app/security_middleware.py) CSP 拦截失效。
4. **P1 · 日志列表 vs CSV 导出筛选漂移 & 预检同秒翻页游标风险 & 配置非原子写竞态**：[logs.py:359/655](../../app/routers/logs.py)、[trigger.py:431-486](../../prearchive_service/prearchive/trigger.py)、[config.py:550-608](../../app/config.py)。
5. **P1 · 前端「黄金三原则」典型违例**：全站 37 个 Vue 文件零离开未保存确认；`ManualPushPage.vue` 取消确认前清空上次结果且缺 `empty_key_orders` 映射、科室靠手输逗号文本；`AccessPage.vue` 批量部分失败无单点重试、角色详情缺防错序回包；`EventLedgerPage.vue`/`PatientQcPage.vue` 缺请求序号防错序覆盖；`governance/WorkbenchPage.vue` 规则分类筛选未入参；`PatientQcDetailView.vue` 单条重推忽略 HTTP 200 `success=false`；PC/H5 维度卡按钮实际按整条 `push_log_id` 闭环且备注策略不一致。

---

## 二、六个 2~2.5 小时深度防呆测试包全景（334/334 接口 + 29 页 + H5 + 生产数据 100% 覆盖）

> **设计原则**：每个工作包均按 **2 小时 ~ 2.5 小时**饱满工作量设计，面向执行能力较弱的 AI 写死每一步命令、前置检查、测试数据、预期断言与**3-Strike 阻塞熔断器**；6 个包互不修改业务代码，可按组安全并行（本地 Demo `18080`/`18600` 端口为独占资源，使用 Demo 的包顺序执行，纯 pytest / 只读生产包可并行）。

| 工作包 | 提示词文件（执行入口） | 建议时长 | 覆盖路由与页面（零遗漏分配） | 核心必测高危与边界场景 | 固定三件套回执路径与文件名 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| **通用必读** | `开发起步包/prompts-067/PROMPT-00_通用测试红线_环境基线与回执规范_必读.md` | 15 分钟 | 全部 6 包开工必读 | 只读/零改代码/脱敏红线、10 文件 SHA-256 基线、Demo/Sidecar 启停与清理、PowerShell 防坑、3-Strike 熔断、回执格式 | — |
| **TEST-WP01** | `开发起步包/prompts-067/PROMPT-TEST-WP01_认证会话_RBAC越权矩阵与系统管理全接口测试.md` | **2~2.5h** | **45 主路由**：`users`(10)、`roles`(13)、`permissions`(5)、`departments`(6)、`menu`(2)、`demo`(9) + 页面入口；`Login`/`Access`/`Forbidden`/`MenuError`/`NotFound`/`ServerError` | 5 角色权限矩阵（admin/本科室/指定多科/只读/匿名）、损坏 `timeliness_access_json` 回退风险、撤权后旧 Token 复验、Cookie-CSRF 403、批量授权第二批失败、角色切换错序回包、黄金三原则未保存离开审查 | `review/067-test-wp01/RECEIPT.md`<br>`review/067-test-wp01/TEST_MATRIX_RESULTS.md`<br>`review/067-test-wp01/EXEC_LOG.md` |
| **TEST-WP02** | `开发起步包/prompts-067/PROMPT-TEST-WP02_内涵质控工作台_闭环权限_导出一致与报告打印测试.md` | **2~2.5h** | **53 主路由**：`patient_qc`(10)、`qc_feedback`(23)、`logs`(11)、`audit`(2)、`report`(3)、`patients`(4)；`PatientQc`/`Detail`/`AuditRecords`/`Standalone`/`Feedback`/`AlertLogs` + `/report/{id}` | `/logs/{id}/marker` 跨科越权复现、`quick-action` 只读角色写越权复现、日志列表 vs CSV 导出逐 ID 比对（科室+推送时间区间）、`/report/{id}` 真浏览器 CSP 阻断打印按钮复现、单条重推 200+`success=false` 误报、导出审计表增量、6 类详情双侧证据展示 | `review/067-test-wp02/RECEIPT.md`<br>`review/067-test-wp02/TEST_MATRIX_RESULTS.md`<br>`review/067-test-wp02/EXEC_LOG.md` |
| **TEST-WP03** | `开发起步包/prompts-067/PROMPT-TEST-WP03_手推历史重跑_调度韧性与通知前置机全链路测试.md` | **2~2.5h** | **37 主路由**：`push`(9)、`historical_rerun`(8)、`scheduler`(7)、`health`(6)、`metrics`(1)、`notify`(1)、`relay_config`(5)；`ManualPush`/`PushProgress`/`Scheduler`/`RelayConfig`/`Health`/`RuntimeSummary`/`Debug` | `replace_current`+`suppress` 漏发通用通知复现、任务取消/租期接管后旧尝试晚到、历史重跑暂停/恢复/取消/对账、双模式并发锁与 `discharge_final` 2 并发+240s 下限验证、节点全冷却回退行为、`ManualPush` 取消清结果 & `empty_key_orders` 映射缺失、Relay 局部保存无损 | `review/067-test-wp03/RECEIPT.md`<br>`review/067-test-wp03/TEST_MATRIX_RESULTS.md`<br>`review/067-test-wp03/EXEC_LOG.md` |
| **TEST-WP04** | `开发起步包/prompts-067/PROMPT-TEST-WP04_病历时效全周期_统计月报与企微H5四Tab双端测试.md` | **2~2.5h** | **54 主路由**：`timeliness`(17)、`stats`(9)、`mobile_timeliness`(24)、`mobile_qc`(4)；`Workbench(总览)`/`EventLedger`/`ApprovalCenter`/`ApprovalLedger`/`MonthlyReport`/`RuleList`/`TimelinessStats` + 企微 H5 四 Tab | D8 禁锁 400 明文校验（<240 字不掩码）、`reconcile_stale_active_events` 200 队头孤儿阻塞复现、月末跨天/豁免/审批重复提交、企微 H5 320/375/430px 零折行 + 键盘/缩放/慢网断网/列表错序回包、PC 与 H5 闭环备注及状态一致性、只读角色 H5 反馈 403 | `review/067-test-wp04/RECEIPT.md`<br>`review/067-test-wp04/TEST_MATRIX_RESULTS.md`<br>`review/067-test-wp04/EXEC_LOG.md` |
| **TEST-WP05** | `开发起步包/prompts-067/PROMPT-TEST-WP05_系统配置无损_DifyV6.2与预检Sidecar全接口双轮测试.md` | **2~2.5h** | **96 主路由 + 49 Sidecar 路由**：`config`(40)、`audit_types`(10)、`prearchive_admin`(39)、`jhemr_integration`(7) + `admin_api`(21)/`closed_loop_api`(20)/`integration_api`(6)/`api`(2)；`Config`/`AuditTypes`/`PrearchiveRules`/`governance/Workbench` | `config.py` 双管理员并发写竞态与密文保留、`AuditTypeWizard` `rawExtras` 零损往返、Dify V6.2 7 类三层离线闭环（含 271386/271415 反幻觉与 `[已停嘱]` 边界）、预检 Sidecar 正向+降级双轮 E2E、同秒出院翻页游标边界、并发发布/回滚/Outbox 重试、`governance/Workbench` 规则分类假筛选复现 | `review/067-test-wp05/RECEIPT.md`<br>`review/067-test-wp05/TEST_MATRIX_RESULTS.md`<br>`review/067-test-wp05/EXEC_LOG.md` |
| **TEST-WP06** | `开发起步包/prompts-067/PROMPT-TEST-WP06_生产V6.2四日质控深度复抽_第7类转正裁决与全仓L3门禁终验.md` | **2~2.5h** | **生产只读全板块复核 + 全仓 L3 门禁**（零写入、零改代码） | `11-28~12-01` 真实数据原文对照：**第 7 类 30 例**（含全部中危/被拦高危，出具转正裁决证据）+ **其余 6 类各 10 例 = 60 例** + **预检 `066R2` 20 例跨 177 库复核** + **时效 200 队头孤儿画像取证** + `run_gates_20260906.py --full --anchor-file` 全仓终验 | `review/067-test-wp06/RECEIPT.md`<br>`review/067-test-wp06/PROD_SAMPLES_110_TABLE.md`<br>`review/067-test-wp06/EXEC_LOG.md` |

> **端口与并发提醒**：`TEST-WP01`、`WP02`、`WP03`、`WP04`、`WP05` 会使用本地隔离 Demo 端口 `18080`（及 `WP05` 使用 `18600`），**同一台机器上建议串行运行或严格确保上一包已执行 `demo_env.py stop` + `clean_demo_ports_20260906.py`**；`TEST-WP06`（除末尾 `--full` 阶段外）可与其他包纯 pytest 阶段并行。

---

## 三、主控 AI（Antigravity）回执复核与修订规程

每当执行 AI 完成任意一包（或全部 6 包），用户只需回复「核查 `review/067-test-wp0X/RECEIPT.md`」，主控将按以下 5 步严格复核：
1. **防篡改与卫生复核**：核验 10 个受保护文件前后 SHA-256 100% 一致、`git status` 零业务代码改动、Demo 数据与端口零残留、回执零 PHI/零密钥泄露。
2. **334 端点覆盖完整性复核**：对照 `TEST_MATRIX_RESULTS.md` 核验归属本包的全部端点均有真实请求方法、HTTP 状态码、权限负例与命令佐证（拦截“只跑既有 pytest 就报全部 PASS”的敷衍交付）。
3. **缺陷真伪与可复现性复核**：对回执报出的每条 P0/P1 缺陷独立复跑验证，剔除测试脚本误判、补充更深根因。
4. **第 7 类转正与架构整改裁定**：汇总 6 包实证缺陷去重定级，给出第 7 类医嘱质控是否转正（试点/全院）及 `067R` 高优先级修复清单（先修 P0 安全/抑制漏洞 + 时效队头阻塞 + 报告打印 CSP + 黄金三原则高痛点）。
5. **台账收口**：统一更新 `开发起步包/01_统一修改记录.md` 与 `02_协作任务板.md`（执行 AI 严禁抢写两本台账）。
