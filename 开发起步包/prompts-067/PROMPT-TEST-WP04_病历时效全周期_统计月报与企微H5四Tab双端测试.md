# PROMPT-TEST-WP04 · 病历时效全周期、统计月报与企微 H5 四 Tab 双端测试（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md` 与 `开发起步包/prompts-067/PROMPT-00_通用测试红线_环境基线与回执规范_必读.md`。严守**纯测试、零改源码、零生产写入、零 PHI、零 Git 写**六大红线！  
> **固定回执落位（必须精确匹配）**：
> - `review/067-test-wp04/RECEIPT.md`
> - `review/067-test-wp04/TEST_MATRIX_RESULTS.md`
> - `review/067-test-wp04/EXEC_LOG.md`

---

## 一、本包测试范围（54 条主应用接口 + 7 个 PC 页面 + 企微 H5 四 Tab 全流程）

- **全量覆盖路由（54 条，须在 `TEST_MATRIX_RESULTS.md` 逐条实测登记）**：
  1. `app/routers/timeliness.py`（`/api/timeliness`，17 条）：规则列表/编辑/D8 禁锁拦截、在院台账、事件详情、豁免、解锁审批中心与审批台账、JHEMR 审批同步、月度考核统计与 Excel 导出、时效分析统计 `/stats/analytics`、工作台聚合总览 `/workbench-overview`；
  2. `app/routers/stats.py`（`/api/stats`，9 条）：严重度分布、趋势、科室统计、审计类型汇总、首页指标等；
  3. `app/routers/mobile_timeliness.py`（`/api/mobile/timeliness`，24 条）：企微 OAuth/Token 鉴权、概览、在院/历史时效事件列表（含 `scope`/`sort` 兼容 `overdue` 别名）、单事件详情、科室选项、解锁审批列表、AI 质控 4 接口（列表/详情/反馈提交/科室筛选）、通知/同步等；
  4. `app/routers/mobile_qc.py`（`/api/mobile/qc`，4 条）：历史移动质控详情/反馈接口及与 `mobile_timeliness` 的路由优先级不冲突验证（确保不被 `/{alert_id:int}` 误截获）。
- **覆盖前端页面（7 PC 页 + 1 H5 四 Tab 应用）**：
  - PC 端：`workbench/WorkbenchPage.vue`（质控总览）、`EventLedgerPage.vue`、`ApprovalCenterPage.vue`、`ApprovalLedgerPage.vue`、`MonthlyReportPage.vue`、`RuleListPage.vue`、`TimelinessStatsPage.vue`；
  - 企微 H5：`static/templates/mobile/timeliness_h5.html` + `static/styles/mobile/timeliness_h5.css` + `static/scripts/mobile/timeliness_h5.js`（Tab1 概览、Tab2 时效台账、Tab3 解锁审批、Tab4 AI 质控 + 个人中心 Sheet）。

---

## 二、分阶段防呆执行步骤（W0 → W5，严格按序执行）

### W0 · 基线冻结、路由提取与既有单测摸底（15 分钟）
1. 创建目录 `review/067-test-wp04/tmp_scripts/` 与 `review/067-test-wp04/screenshots/`。
2. 运行 `PROMPT-00` §二 10 文件 SHA-256 核验 + `git status --short`，完整贴入 `EXEC_LOG.md`。
3. 编写脚本提取 4 个 router 文件全部 **54 条路由** 写入 `review/067-test-wp04/TEST_MATRIX_RESULTS.md` 初始表。
4. 跑完既有病历时效后端全量单测 + 手机 H5/总览/时效前端单测，记录精准通过数与退出码：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/timeliness -q
   ```
   以及前端（在 `frontend/` 下运行相关 vitest，含 `mobile-h5-render.test.ts`、`timeliness-event-exempt.test.ts`、`workbench`、`timeliness` 等）。

### W1 · 重点 LIVE P1 与业务红线后端专项复现（独立内存/SQLite 隔离测试脚本，40 分钟）
编写并运行 `review/067-test-wp04/tmp_scripts/wp04_timeliness_engine_audit.py`，逐项实证以下 **6 大核心场景**：

1. **LIVE P1 专项复现 1 · `reconcile_stale_active_events` 200 队头孤儿阻塞饿死新出院事件（对照 `app/timeliness/scanner.py:1166-1214`）**：
   - 在临时 SQLite 中构造 **220 条** 处于 `OVERDUE` 状态且未出现在本轮在院列表中的 `TLEvent`：
     - 最早 `deadline` 的 **200 条**（队头）：Mock `jhemr_reader.list_visit_discharges` 返回 `discharge_date_time = None`（模拟真实生产中 `pat_visit` 无出院时间或失联的陈旧孤儿记录）；
     - 较晚 `deadline` 的 **20 条**（队尾）：Mock `list_visit_discharges` 返回 **10 天前已出院** 且已签目标文书（理应立即对账结案或冻结）！
   - 连续运行 **3 轮** `reconcile_stale_active_events`；
   - **实证取证**：
     - 核验 3 轮返回的统计是否均为 `candidates=200, reconciled_completed=0, reconciled_frozen=0`；
     - 核验队尾 20 条真实已出院记录是否**永远无法被扫描到（0/20 收口，100% 饿死）**！
     - 实证复现后必须在 `RECEIPT.md` 登记为 **`FAIL (CONFIRMED_P1_LIVE_DEFECT)`**，对应生产实测每 5 分钟均耗 84.5s、4 天 `OVERDUE` 从 3,664 涨至 4,376 的根因！
2. **安全红线复现 2 · D8 禁锁红线 `CHIEF_FIRST_ROUND`（`JH04.02.008`）双层拦截**：
   - 调用规则修改接口尝试为 `CHIEF_FIRST_ROUND` 开启 `LOCK_EMR`（或 `auto_lock_enabled=True`）；
   - 断言返回 **HTTP 400**，且检查错误消息长度 `< 240` 字符、未被统一异常处理掩码吞掉（明文指出 D8 禁锁原因）。
   - 同时检查 `jhemr_writer.py` 源码/单测：默认 `timeliness.jhemr_write.enabled=False`、`insert_monitor_enabled=False`、`notify_mode="LOG_ONLY"`，且写账号配置独立于只读账号 `aizk_user`。
3. **口径核验 3 · 对账精确匹配目标文书（防宽口径误结案）**：
   - 构造已出院超 7 天的 `OVERDUE` 事件（目标规则要求“首次病程记录”或“48h 上级查房”），而 Mock `177` 文书列表**仅有“入院记录”**；
   - 运行 `reconcile_stale_active_events`，验证结果必须是**冻结（`patient_discharged=true`、保持 `OVERDUE` 冻结 `overdue_minutes`）**，**绝不能误结案为 `COMPLETED`**！
4. **脏写节流核验 4 · 无变化记录零 `UPDATE` 刷写**：
   - 对未发生状态/业务字段变化的 `TLEvent` 与终态（`COMPLETED`/`EXEMPTED`/`CANCELLED`）记录再跑一轮扫描，断言 `last_scan_at`/`updated_at` 保持不变（零脏写）。
5. **幂等与跨期边界核验 5 · 豁免/审批重复提交 & 月末跨天统计**：
   - 对同一事件并发/连续 2 次提交豁免、对同一解锁申请重复审批，验证第二次优雅幂等或返明确 409/400 且不双计扣款/不双插动作日志；
   - 测试月度考核 `/api/timeliness/stats/monthly` 跨月边界（如 `2026-11-30 ~ 2026-12-01`、闰月、非法倒置日期 `start > end` 应返 400）及 Excel 导出生成真实 `.xlsx` 可被 `openpyxl` 正常解析且写入 `ExportAuditLog`。
6. **路由注册顺序与 `mobile_qc` 隔离核验 6**：
   - 验证 `/api/mobile/timeliness/*` 与 `/api/mobile/qc/{alert_id}` 均正常分发，无 Path 冲突拦截；
   - 验证 `mobile_timeliness` 四个 AI 质控接口全部应用 `apply_current_result_filter()`（不展示 `superseded_by IS NOT NULL` 的过期旧结果）且 `defer()` 4 大 CLOB。

### W2 · 启动隔离 Demo 并完成 54 条 API 全量矩阵实测（35 分钟）
1. 清理端口 → `demo_env.py create` → 启动 `18080` Demo。
2. 编写脚本 `review/067-test-wp04/tmp_scripts/wp04_api_matrix_test.py`，逐条实测全部 **54 条接口**：
   - 覆盖 5 类角色：匿名（401）、管理员 `demo_admin`、科室医生（本院/本科隔离）、多科主任（指定多科范围）、只读查看员 `timeliness_reader`；
   - **重点写权限拦截验证**：使用 `timeliness_reader` 调用 `POST /api/mobile/timeliness/ai-qc/feedback`（及 PC 端豁免、审批、规则编辑接口），必须全部严格返回 **403**！
   - **重点口径一致性核验**：对比 `GET /api/timeliness/workbench-overview`、`GET /api/timeliness/events`、`GET /api/timeliness/stats/analytics`、`GET /api/stats/severity` 与 `GET /api/mobile/timeliness/overview` 的在院超时计数与 AI 高危待处理计数，核查口径是否一致或存在已出院历史滞留混入。
   - **重点排序别名核验**：测试 `/api/mobile/timeliness/events?sort=overdue` 与 `sort=oldest` 均返回 200 且排序一致。
3. 54 条路由完整结果登记至 `review/067-test-wp04/TEST_MATRIX_RESULTS.md`。

### W3 · 真浏览器 Playwright 双端深度实测（PC 7 页 + 企微 H5 三档视口）与黄金三原则审计（45 分钟）
编写两份 Playwright 脚本（`wp04_pc_browser_test.mjs` 与 `wp04_h5_browser_test.mjs`），截图留存于 `review/067-test-wp04/screenshots/`：

#### Part A · PC 端 7 页面交互与黄金三原则实测
1. **`workbench/WorkbenchPage.vue`（质控总览）**：
   - 拦截慢速 `/api/timeliness/workbench-overview` 响应，检查加载完成前顶部范围标签是否默认先闪现「全院」（对照 `workbench/WorkbenchPage.vue:51`），导致本科室角色短暂误判；
   - 核验首屏请求数（应收敛为聚合请求而非十余次瀑布请求）、四态势卡点击钻取、360 按钮、图表渲染零报错。
2. **`EventLedgerPage.vue`（在院台账）**：
   - **错序回包竞态复现（对照 `EventLedgerPage.vue:396`）**：用 `page.route` 让第 1 次筛选延迟 1500ms、第 2 次筛选立即返回，实证核验表格是否被晚到的第 1 次结果覆盖！
   - 测试临床字段展示、剩余时长胶囊、解锁徽标、医生筛选、豁免弹窗取消与提交。
3. **`ApprovalCenterPage.vue`、`ApprovalLedgerPage.vue`、`MonthlyReportPage.vue`、`TimelinessStatsPage.vue`**：
   - 审批台账状态汇总卡、日期区间、超时红字、「立即同步 JHEMR 审批」反馈；
   - 月度考核任意日期区间查询、翻页、Excel 导出下载验证；
   - 时效统计专页三档排名切换、点击科室钻取联动。
4. **`RuleListPage.vue`（时效规则）**：
   - 核验 D8 `CHIEF_FIRST_ROUND` 锁定开关在前端呈**禁用态**且带中文禁用原因提示；
   - **无障碍与键盘导航检查（对照 `RuleListPage.vue:18`）**：测试 Tab 键聚焦与 Enter 激活可点击元素，检查是否存在不可键盘操作的纯 `<span>`/`<div>` 伪按钮；检查修改规则未保存离开是否有二次确认。

#### Part B · 企微手机端 H5（`timeliness_h5.html`）三档宽度实测（`320×568`、`375×812`、`430×932`）
1. **CSP 零违例实测**：监听 `console` / `securitypolicyviolation`，确认零内联 `<script>`、零 `on*=` 报错、所有外置 JS 正常加载。
2. **窄屏零折行与缩放审计**：
   - 在 `320px`、`375px`、`430px` 三档视口下遍历 **Tab1（总览）/ Tab2（时效台账）/ Tab3（解锁审批）/ Tab4（AI 质控）+ 个人中心 Sheet + 科室搜索 Sheet**；
   - 用 JS 计算所有顶栏元素、Tab 标签、胶囊徽标（含 `99+`）、筛选按钮的 `getBoundingClientRect().height` 与 `scrollWidth > clientWidth`，确认零意外折行、零水平溢出；
   - 检查 `<meta name="viewport">`（对照 `timeliness_h5.html:5`）：实证是否设置 `user-scalable=no` 禁止老年/移动端医生双指放大（黄金三原则① 用户控制权与无障碍违例，登记为 P2）。
3. **慢网与接口失败错态审计（对照 `timeliness_h5.js:279`）**：
   - 用 `page.route` 模拟 Tab2 时效接口返回 500 或超时失败，实证核验页面是否清空原列表并显示误导性的「没有在院时效事件」（把故障伪装成“无超时风险”，临床高风险误导！）；
   - 模拟 Tab2 快速切筛选制造错序回包，检查结果一致性。
4. **PC vs H5 闭环一致性核验（Tab4 AI 质控）**：
   - 在 H5 Tab4 点击单条多维度记录的整改/反馈按钮，抓包对比 PC `PatientQcDetailView.vue` 的闭环请求：核验 H5 是否也在单个维度卡下提交整条 `push_log_id`、是否跳过备注输入框直接发空备注、以及 `timeliness_reader` 登录 H5 Tab4 时是否隐藏/禁用写按钮且后端严格返 403。

### W4 · 汇总数据与前端单测复核（10 分钟）
- 运行 `cd frontend; npm run typecheck` 及本包涉及的前端 Vitest 单测文件，记录输出至 `EXEC_LOG.md`。

### W5 · 清理、防篡改复核与三件套交卷（15 分钟）
1. 停止 Demo 并执行 `clean_demo_ports_20260906.py`，核查 `18080` 零残留。
2. 复查 10 文件 SHA-256（10/10 一致）、`git status --short`（零源码改动）、PHI/密钥正则扫描（0 命中）。
3. 补齐并核对 `review/067-test-wp04/{RECEIPT.md, TEST_MATRIX_RESULTS.md, EXEC_LOG.md}`。
