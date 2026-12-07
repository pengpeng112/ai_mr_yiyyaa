# PROMPT-TEST-WP03 · 手动推送、历史重跑、双模式调度韧性与通知前置机全链路测试（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md` 与 `开发起步包/prompts-067/PROMPT-00_通用测试红线_环境基线与回执规范_必读.md`。严守**纯测试、零改源码、零生产写入、零 PHI、零 Git 写**六大红线！  
> **固定回执落位（必须精确匹配）**：
> - `review/067-test-wp03/RECEIPT.md`
> - `review/067-test-wp03/TEST_MATRIX_RESULTS.md`
> - `review/067-test-wp03/EXEC_LOG.md`

---

## 一、本包测试范围（37 条主应用接口 + 7 个前端页面 + 核心并发与韧性逻辑）

- **全量覆盖路由（37 条，须在 `TEST_MATRIX_RESULTS.md` 逐条实测登记）**：
  1. `app/routers/push.py`（`/api/push`，9 条）：手动触发推送、单条/批量推送、任务进度查询、取消任务、推送预览/筛选、覆盖历史推送等；
  2. `app/routers/historical_rerun.py`（`/api/historical-rerun`，8 条）：创建批次、启动、暂停、恢复、取消、批次列表、详情、对账/项查询；
  3. `app/routers/scheduler.py`（`/api/scheduler`，7 条）：调度器状态与诊断（含 `discharge_effectiveness_warnings` / `diagnostics`）、启停、立即触发、执行历史、锁状态；
  4. `app/routers/health.py`（`/api/health` / `/health/live` / `/health/ready` 等，6 条）：存活探针、就绪探针、依赖健康与运行摘要；
  5. `app/routers/metrics.py`（1 条）：Prometheus/运行指标暴露；
  6. `app/routers/notify.py`（1 条）：通知测试/发送接口；
  7. `app/routers/relay_config.py`（`/api/config/relay-alert`，5 条）：企微告警中继配置读取、局部保存（`exclude_unset=True`）、连通性测试、发送测试、状态查询。
- **覆盖前端页面（7 页）**：
  - `ManualPushPage.vue`、`PushProgressPage.vue`、`SchedulerPage.vue`、`RelayConfigPage.vue`、`HealthPage.vue`、`RuntimeSummaryPage.vue`、`DebugPage.vue`。

---

## 二、分阶段防呆执行步骤（W0 → W5，严格按序执行）

### W0 · 基线冻结、路由提取与既有单测摸底（15 分钟）
1. 创建目录 `review/067-test-wp03/tmp_scripts/` 与 `review/067-test-wp03/screenshots/`。
2. 运行 `PROMPT-00` §二 10 文件 SHA-256 核验命令 + `git status --short`，完整贴入 `EXEC_LOG.md` 的「W0 开工基线」。
3. 编写小脚本 `review/067-test-wp03/tmp_scripts/extract_wp03_routes.py`，静态/FastAPI 扫描上述 7 个 router 文件并把全部 37 条 `METHOD + path + endpoint_func` 写入 `review/067-test-wp03/TEST_MATRIX_RESULTS.md` 初始表格（保证 37/37 零漏测）。
4. 先列出 `tests/` 中与 `push`、`rerun`、`scheduler`、`relay`、`health`、`idempotency`、`notifier`、`bulk_push`、`066r` 相关的测试文件，并全部执行一遍记录基线（写完整文件名，勿用通配符）：
   ```powershell
   Get-ChildItem tests | Where-Object { $_.Name -match 'push|rerun|sched|relay|health|idemp|notif|bulk|066r' } | Select-Object -ExpandProperty Name
   ```
   按查出的完整文件名运行 `.venv\Scripts\python.exe -m pytest <文件1> <文件2> ... -q`，结果贴入 `EXEC_LOG.md`。

### W1 · 重点 P0/P1 后端并发与韧性专项验证（独立内存/SQLite 隔离测试脚本，45 分钟）
> **严格禁止修改 `app/` 与 `tests/`！** 所有专项脚本统一放在 `review/067-test-wp03/tmp_scripts/`，通过临时 SQLite + Mock HTTP 复现并取证。

编写并运行 `review/067-test-wp03/tmp_scripts/wp03_backend_resilience_audit.py`，逐项实测以下 **7 大硬核场景**：

1. **P0 专项复现 1 · 手工覆盖重跑 `replace_current` + `suppress` 漏发通用通知通道（对照 `app/routers/push.py:74-85` 与 `app/services/bulk_push_executor.py:504`）**：
   - 构造 `_build_manual_push_config`（传入 `replace_current=True`，不显式传 `notify_enabled=False`，且配置中存在启用的通用 `notify_channels`）；
   - 检查返回的 `cfg` 中 `alert_policy` 是否为 `"suppress"` 的同时 `notify_enabled` 是否仍为 `True`！
   - 使用 Mock `notifier.send_notification` 驱动 `BulkPushExecutor`（单条高危 mock Dify 返回），实证核验：**企微专通道被 `suppress` 拦住时，通用通知通道 `send_notification()` 是否依然被触发调用！**
   - 若实证调用次数 > 0，必须在 `RECEIPT.md` 登记为 **`FAIL (CONFIRMED_P0_DEFECT)`**，记录调用栈、参数与影响面（历史补推静默模式下意外向微信/钉钉/邮件外发告警）。
2. **P1 专项复现 2 · 幂等租期接管与晚到尝试覆盖状态（对照 `app/services/push_idempotency.py:114, 149`）**：
   - 模拟执行尝试 A 调用 `claim_execution(...)` 获得租期，随后模拟租期过期、执行尝试 B 接管并重新 `claim_execution(...)` 成为新持有者；
   - 此时让已过期的旧尝试 A 调用 `finish_execution(..., status="failed")`；
   - 实证记录 `finish_execution` 是否缺少 lease owner token / attempt_id 校验，导致旧尝试 A 覆盖了新尝试 B 的运行状态！
3. **P1 专项复现 3 · 手推取消语义与后台线程落库竞态（对照 `app/services/task_manager.py:52` 与 `app/routers/push.py` 取消端点）**：
   - 模拟一个 6 条记录、每条 Dify mock 耗时 0.8s 的批量手动推送任务，在执行到第 1~2 条时调用 `POST /api/push/tasks/{task_id}/cancel`；
   - 实证核验：① 取消接口立即返回时的状态字段；② 返回后已在途（in-flight）的 worker 线程是否仍在后台继续写入 `PushLog`；③ 任务进度仅存进程内存（模拟重建 `TaskManager` 后旧 `task_id` 查不到历史进度）。
4. **P1 专项复现 4 · Dify 多节点池全部熔断冷却后的回退风暴（对照 `app/services/bulk_push_executor.py:750, 775`）**：
   - 构造 3 个 Dify 节点全部连续失败进入熔断冷却（cooldown）状态；
   - 触发下一条请求选择目标节点，验证 `_select_target` 在全部节点均在冷却期时是否退化为把全部冷却节点重新放回候选集并继续轰炸！记录真实行为与风险评估。
5. **P1 专项复现 5 · `discharge_final` 并发下限与超时护栏回归验证（验证 `066R` 修复）**：
   - 验证 `resolve_effective_bulk_workers` 与 `resolve_effective_dify_timeout` 对 `discharge_final` 及 `orders_vs_progress_nursing` 强制生效：`discharge_final` 并发不超过 2、Dify 超时下限 ≥ 240s；
   - 验证双模式调度（`scheduler_daily.enabled=True` 且 `scheduler_discharge.enabled=True`）使用独立 DB 锁 `daily_push` 与 `discharge_push` 互不阻塞、忽略旧 `scheduler` 配置，且遇瞬时 Oracle 错误（如模拟 `ORA-12609`）重试前确实调用 `app.oracle_client.reset_oracle_pool()`！
6. **P1 专项复现 6 · `historical_rerun` 状态机完整性与对账一致性**：
   - 在临时 SQLite 中走通完整状态机：`创建批次 → 启动 → 暂停 → 恢复 → 再次暂停 → 取消`，并验证非法状态跳转（如已取消批次再恢复、已完成批次再暂停、重复启动同一批次）是否全部返回 400/409 明确报错且无孤儿锁。
7. **P1 专项复现 7 · Relay 局部保存无损契约（`POST /api/config/relay-alert`）**：
   - 先写入含完整非空 `base_url` 与已加密 `secret_key_enc` 的 Relay 配置；
   - 随后发送**仅修改 1 个开关字段**（不传 `base_url` 与 `secret_key`）的局部 JSON；
   - 实证核验：保存后原有 `base_url` 与 `secret_key_enc` 100% 原样保留（未被清空或覆盖成占位星号 `******`）；再测试显式传空 `base_url=""` 是否被拦截或防护。

### W2 · 启动隔离 Demo 并完成 37 条 API 全量实测（35 分钟）
1. 清理端口 → `demo_env.py create` → 启动 `18080` Demo。
2. 编写脚本 `review/067-test-wp03/tmp_scripts/wp03_api_matrix_test.py`，针对 7 个 router 全部 **37 条路由** 逐条发起真实 HTTP 请求：
   - 覆盖 4 类身份：**匿名（预期 401，除 `/health/live` 等明确免鉴权探针）**、**普通医生/科室用户（管理接口预期 403）**、**只读查看员 `timeliness_reader`（写/触发接口预期 403）**、**管理员 `demo_admin`（合法参数 200/202 + 非法参数 400/422）**；
   - 特别检查 `/api/health`、`/health/live`、`/health/ready`、`/metrics` 的访问权限、响应结构与依赖异常语义（核验是否存在把业务异常混入存活探针导致容器误重启，或 `/metrics` 是否无鉴权暴露内部信息）；
   - 特别检查 `GET /api/scheduler/status` 响应中 `discharge_effectiveness_warnings` 与 `diagnostics` 字段结构完整且不含未脱敏口令；
   - 特别检查 `POST /api/notify/test` 与 `POST /api/config/relay-alert/test` 在目标不可达时的错误码与友好提示（绝不返 500 堆栈）。
3. 将 37 条接口的逐条结果完整填入 `review/067-test-wp03/TEST_MATRIX_RESULTS.md`。

### W3 · 真浏览器 Playwright 交互测试 + 前端「黄金三原则」专项审计（40 分钟）
编写脚本 `review/067-test-wp03/tmp_scripts/wp03_browser_test.mjs`，对 `18080` Demo 真浏览器实测 7 个页面（截图存 `review/067-test-wp03/screenshots/`）：

1. **`ManualPushPage.vue` 重点黄金三原则与 Bug 复现（对照 `ManualPushPage.vue:90-98, 149, 273, 334`）**：
   - **原则① 用户控制权（撤销与防呆）**：
     - 先完成一次测试/预览使页面已有上次结果列表；再次点击「开始推送」或切换/重置，核验是否在弹出确认框**之前**就清空了上次执行结果（`ManualPushPage.vue:273`）！
     - 触发异步推送后点击「取消任务」，核验前端是否在取消请求返回瞬间立即停止轮询（`ManualPushPage.vue:334`），而未等待后端在途线程最终落稳真实状态！
   - **原则② 减轻记忆负担**：
     - 检查「科室筛选」输入框：实证是否仍是需要用户手敲英文逗号分隔科室名称的纯文本框（`ManualPushPage.vue:149`），而非带搜索的 `filterable` 下拉多选框！
   - **原则③ 一致性（跳过原因映射缺失）**：
     - Mock `/api/push/tasks/{id}` 或结果列表返回含 `skip_reason: "empty_key_orders"` 及未知 `skip_reason` 的条目，截图核验前端是否因 `ManualPushPage.vue:90-98` 漏配 `empty_key_orders` 而直接裸露英文原键！
2. **`PushProgressPage.vue` 与历史重跑交互**：
   - 打开进度页，核验空态、进行中进度条、失败详情折叠、360 链接及筛选重置；测试页面刷新后能否正确恢复查询中的任务状态。
3. **`SchedulerPage.vue` 三页签实测**：
   - 切换双模式配置、执行历史、诊断卡片三页签；核验 `discharge_effectiveness_warnings` 与双调度锁/下一次执行时间显示清晰中文化、无裸露英文枚举；检查修改调度时间未保存直接点击左侧其他菜单是否弹离开确认（黄金三原则①）。
4. **`RelayConfigPage.vue` 局部保存与预览实测**：
   - 修改单一非敏感字段（如某告警阈值或生效科室多选）→ 抓包确认提交 JSON 仅含变动字段（或局部 diff 提示正确）且**绝不包含未改动的明文/掩码密钥**；
   - 验证未保存修改离开页面是否有二次确认；验证「发送测试」报错提示友好清晰。
5. **`HealthPage.vue`、`RuntimeSummaryPage.vue`、`DebugPage.vue` 巡检**：
   - 逐页访问检查：零控制台 `console.error`、零 `pageerror`、零 404/500 请求；检查 `DebugPage.vue` 非管理员访问是否严格阻断（前端路由守卫 + 后端 API 403 双重拦截）。

### W4 · 轻压与异常恢复检查（15 分钟）
1. 在 Demo 下连续 3 次快速点击/并发请求 `GET /api/scheduler/status`、`GET /api/health`、`GET /api/push/tasks`（10 并发），记录 P50/P95 延迟与 0 报错率。
2. 检查前端 `npm run test:unit` 中与本包页面相关的既有单元测试（如 `scheduler`、`manual-push`、`relay` 相关 spec）结果，记录退出码与用例数。

### W5 · 清理、防篡改复核与三件套交卷（15 分钟）
1. 停止 Demo 服务并清理端口：`demo_env.py stop` → `clean_demo_ports_20260906.py`，确认 `18080` 零监听、`data/demo` 已清理。
2. 复查 10 文件 SHA-256（10/10 一致）、`git status --short`（零源码改动）、运行 `PROMPT-00` §五 PHI/密钥正则扫描（0 命中）。
3. 补齐并核对固定三件套回执：`review/067-test-wp03/{RECEIPT.md, TEST_MATRIX_RESULTS.md, EXEC_LOG.md}`。
