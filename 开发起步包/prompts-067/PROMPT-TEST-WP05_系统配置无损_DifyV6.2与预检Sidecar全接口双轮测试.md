# PROMPT-TEST-WP05 · 系统配置无损、Dify V6.2 编译闭环与预检 Sidecar 双轮全接口测试（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md` 与 `开发起步包/prompts-067/PROMPT-00_通用测试红线_环境基线与回执规范_必读.md`。严守**纯测试、零改源码、零生产写入、零 PHI、零 Git 写**六大红线！  
> **固定回执落位（必须精确匹配）**：
> - `review/067-test-wp05/RECEIPT.md`
> - `review/067-test-wp05/TEST_MATRIX_RESULTS.md`
> - `review/067-test-wp05/EXEC_LOG.md`

---

## 一、本包测试范围（96 条主路由 + 49 条预检 Sidecar 路由 = 145 条接口 + 4 页 + Dify V6.2 三层验证）

- **主应用路由（96 条，须逐条实测登记）**：
  1. `app/routers/config.py`（`/api/config`，40 条）：系统总配置、Oracle/Vastbase/Dify/调度/通知/360 全息/超时/备份历史/回滚/连通测试等；
  2. `app/routers/audit_types.py`（`/api/audit-types`，10 条）：审计类型列表/详情/新增/更新/删除/启停/Dify 快捷测试/模板校验；
  3. `app/routers/prearchive_admin.py`（`/api/prearchive`，39 条）：BFF 白名单反向代理规则 CRUD、版本发布/回滚、试运行、核查工作台任务/缺陷/闭环、Outbox/投递审计、导入导出；
  4. `app/routers/jhemr_integration.py`（`/api/integrations/jhemr`，7 条）：危急值 Webhook 接收、HMAC 签名校验、AI 提交前提醒拉取（`ai-reminders`）、健康检查等。
- **预检 Sidecar 独立服务路由（49 条，物理隔离验证，须逐条实测登记）**：
  5. `prearchive_service/prearchive/admin_api.py`（21 条）；
  6. `prearchive_service/prearchive/closed_loop_api.py`（20 条）；
  7. `prearchive_service/prearchive/integration_api.py`（6 条）；
  8. `prearchive_service/prearchive/api.py`（2 条）。
- **覆盖前端页面（4 页）**：`ConfigPage.vue`、`AuditTypesPage.vue`（含 `AuditTypeWizardDrawer.vue`）、`PrearchiveRulesPage.vue`、`governance/WorkbenchPage.vue`（归档前形式核查工作台）。

---

## 二、分阶段防呆执行步骤（W0 → W5，严格按序执行）

### W0 · 基线冻结、145 条路由提取与物理隔离/Dify V6.2 三层验证（25 分钟）
1. 创建目录 `review/067-test-wp05/tmp_scripts/` 与 `review/067-test-wp05/screenshots/`。
2. 运行 `PROMPT-00` §二 10 文件 SHA-256 核验 + `git status --short`，贴入 `EXEC_LOG.md`。
3. 编写脚本 `review/067-test-wp05/tmp_scripts/extract_wp05_routes.py` 扫描主应用 4 个 router（96 条）+ 预检 Sidecar 4 个 router（49 条），自动生成 145 行初始表格写入 `TEST_MATRIX_RESULTS.md`。
4. **物理隔离 + 命名规范 + 预检全量单测 + Dify V6.2 三层离线闭环验证**：
   ```powershell
   .venv\Scripts\python.exe prearchive_service/check_isolation.py
   .venv\Scripts\python.exe scripts/check_naming_convention.py
   .venv\Scripts\python.exe scripts/dify/verify_consistency_workflow.py
   .venv\Scripts\python.exe -m pytest tests/test_dify_consistency_workflow.py -q
   .venv\Scripts\python.exe -m pytest prearchive_service/tests -q
   ```
   完整记录退出码、节点/边/JS/契约用例数与测试通过总数（特别核对 `prearchive_service/tests` ≥ 476 passed、`verify_consistency_workflow` 51 节点 / 62 边 / 25 JS / 19 契约全绿）。

### W1 · 重点后端竞态、安全与边界专项复现（独立临时目录隔离，35 分钟）
> **严格禁止修改真实 `config/config.json` 或任何源码！** 所有配置写入测试均在 `tmp_path` 临时副本上注入测试。

编写并运行 `review/067-test-wp05/tmp_scripts/wp05_backend_edge_audit.py`，逐项实证以下 **6 大高危场景**：

1. **P1 专项复现 1 · `app/config.py:550-608` 配置非原子写与双管理员并发更新丢失竞态**：
   - 在临时副本上开启 2 个并发线程，线程 A 调用 `update_section("dify", ...)`、线程 B 同时调用 `update_section("scheduler_daily", ...)`，重复 20 轮；
   - 核验因 `update_section` 先 `load_config()` 释放锁、再 `save_config()` 重新加锁（非单次事务锁）及直接 `open(..., "w")` 非临时文件原子替换，是否出现 **一方更新被另一方静默覆盖（Lost Update）** 或短暂空文件风险！
   - 同测 `load_config()` 在读取时是否产生隐式文件回写副作用（read-mutating）；验证读取/保存后已加密密文 `password_enc`/`api_key_enc` 100% 不丢失、不以明文返回前端。
2. **P1 专项复现 2 · `prearchive_service/prearchive/trigger.py:431-486` 同秒大批量出院翻页游标死循环/丢漏与单条失败推进水位**：
   - 场景 A（同秒 > 100 条）：Mock 出院源在**同一时间戳秒**返回 150 条患者记录，驱动 poller 翻页逻辑，核验因仅回退 `-1s` 而无 `(time, patient_id, visit_id)` 复合游标，是否触发同一批次反复重扫至 50 页上限并漏掉第 101~150 条记录！
   - 场景 B（单条失败推进水位）：Mock 同批 5 条记录中第 2 条抛异常、第 5 条成功，验证全局水位是否越过第 2 条导致其永久漏检！
3. **P1 专项复现 3 · `app/routers/jhemr_integration.py:116, 134` 鉴权 HMAC、防重放与 `async def` 阻塞检查**：
   - 验证缺签名、错签名、篡改 body、过期 timestamp（重放攻击）全部严格拒绝（401/403）；
   - 验证 `ai-reminders` 正确应用 `defer()` 4 大 CLOB 且排除已闭环记录；
   - 静态 + 运行时检查该路由是否声明为 `async def` 却直接同步执行数据库查询（阻塞单 worker 事件循环风险，按架构意见登记）。
4. **Dify V6.2 第 7 类 `[已停嘱]` 门控边界实证**：
   - 用 Node.js 离线调用 `prompts/dify/consistency/code/gate_core.js`（只读加载，零改动），构造一条真实脱敏边界样本：`evidence_a` 含 `[已停嘱] 15%氯化钾`、`evidence_b` 写 `停用补钾`，`summary` 判为漏执行高危；
   - 实证记录 `formal_high_gate_v4` 当前是否将其放行为 `high`（再依赖后端 `high_risk_semantic_shadow` 降为 `medium`），为后续 V6.2.1 1 行规则微调提供精确输入输出证据。
5. **Prearchive 规则引擎 48h 查房词表与日间手术豁免边界复核**：
   - 用独立只读脚本调用 `prearchive_service` 引擎，分别测试：`上级医生查房记录`（应 pass）、`查房记录`（应 pass）、`护理查房记录`/`药师查房记录`（应排除不误命中）、`日间手术` 诊断/手术标签（应自动 `not_applicable` / excluded）。
6. **`AuditTypeRegistry` 校验与 `rawExtras` 后端无损往返**：
   - 测试非法 `code`、重复 `code`、缺失必填契约、Dify `base_url` 误带 `/workflows/run` 时的自动规范化 `normalize_dify_base_url()`。

### W2 · 启动双栈隔离环境（Demo `18080` + Sidecar `18600`）并完成 145 条接口正向 + 降级双轮全量实测（45 分钟）
> 严格遵循 `med-audit-demo-stack` 规程，先清端口再双栈启停！

#### 第 1 轮 · 正向全通轮（主服务 `18080` + Sidecar `18600` 均运行）
1. 清理端口 → `demo_env.py create` → 启动主服务 `18080` → 启动预检 Sidecar `18600`（`run_prearchive_demo_sidecar_20260904.py --serve --import-rules`），确认 `18080/api/health` 与 `18600/healthz` 均返 200。
2. 编写脚本 `review/067-test-wp05/tmp_scripts/wp05_api_positive_145.py`，实测：
   - **主应用 96 条接口**：`config`(40) + `audit_types`(10) + `prearchive_admin`(39) + `jhemr_integration`(7)——全量覆盖匿名 401、普通/只读用户 403（特别是配置读写、规则发布/回滚、Outbox 重试必须严拦非管理员！）、管理员正向 200 及非法参数 400/422；
   - **预检 Sidecar 49 条接口**：直连 `18600` 逐条验证 `admin_api`(21) + `closed_loop_api`(20) + `integration_api`(6) + `api`(2)，重点实测：规则创建→校验→发布→回滚版本链、试运行（dry-run）、核查结果与缺陷闭环、并发发布同一规则版本冲突处理、Outbox 查询与重试（验证 `require_manual_confirm` 闸门默认关闭）；
   - **BFF 透传一致性**：核验经 `18080/api/prearchive/*` 代理转发至 `18600` 时，用户身份头、科室数据范围与白名单拦截均正确生效，非白名单路径严禁穿透！
3. 在双栈运行下运行既有规则中心正向上下文 E2E（记录完整输出）：
   ```powershell
   cd frontend; npx playwright test tests/e2e/rule-center.spec.ts
   ```
   （先确认 `frontend/tests/e2e/` 下准确文件名；注意不要污染业务源码。）

#### 第 2 轮 · Sidecar 降级容错轮（保持 `18080` 运行，故意停止 `18600` Sidecar）
1. 停止 `18600` 进程（仅留 `18080`），编写脚本 `wp05_api_degraded_test.py` 调用主应用 `/api/prearchive/*` 核心列表、工作台、规则页、写入接口；
2. 实证核验：
   - 主应用 **绝不崩溃、绝不阻塞其他质控模块**（同时请求 `/api/health`、`/api/patient-qc/patients` 仍 < 500ms 正常 200）；
   - BFF 返回规范的降级状态码（502/503）与友好中文提示，而非裸露 Python `ConnectionRefusedError` 堆栈；
   - 重新拉起 `18600` 后，无需重启 `18080`，BFF 立即自动恢复正常！

### W3 · 真浏览器 Playwright 4 页面交互测试 + 黄金三原则专项审计（35 分钟）
编写脚本 `review/067-test-wp05/tmp_scripts/wp05_browser_test.mjs`（双栈 `18080`+`18600` 在线），截图留存至 `review/067-test-wp05/screenshots/`：

1. **`ConfigPage.vue` 黄金三原则逐项审计（对照 `ConfigPage.vue:81-82, 255`）**：
   - 遍历左侧 6 个配置页签（含 360 全息页签与 URL 预览工具）；
   - **原则② 减轻记忆负担**：检查所有输入框是否都有持久可见中文标签——重点实证 Dify 多节点池每行内部的超时/权重/开关控件及 `queryParams` JSON 框是否缺可见标签、以及是否出现两个重复含义的 `queryLimit` 控件！
   - **原则① 用户控制权**：测试删除通知渠道/池节点按钮是否缺少二次确认弹窗；修改配置项不点保存直接切路由，实证是否无未保存离开确认！
   - 检查原始 JSON 折叠区默认折叠，保存时敏感密钥掩码不会回写破坏原密文。
2. **`AuditTypesPage.vue` 与 `AuditTypeWizardDrawer.vue` 实测（对照 `AuditTypesPage.vue:130`）**：
   - 打开 3 步式新建/编辑向导，验证 7 类含第 7 类中文 builder 徽标与 JHEMR 提醒策略配置；
   - **P1/P2 复现 · Dify 快捷测试忽略失败状态（对照 `AuditTypesPage.vue:130`）**：用 `page.route` 拦截快捷测试响应返回 `{status: "failed", parse_status: "parse_failed", error: "invalid json"}`，观察前端是否依然弹出「测试完成」而不标红失败！
   - 跑一次前端无损往返单测 `audit-type-roundtrip` 验证真实模板 `diff === []`。
3. **`PrearchiveRulesPage.vue` 规则中心独立第三轨实测**：
   - 验证青色（cyan）第三轨横幅、16 条正式规则展示、引擎模式展示、编辑草稿、发布/回滚按钮确认弹窗、以及 Sidecar 离线时的页面降级横幅提示。
4. **`governance/WorkbenchPage.vue`（归档前形式核查工作台）黄金三原则复现（对照 `governance/WorkbenchPage.vue:100, 496`）**：
   - **P1 复现 · “规则分类”假筛选**：在页面选择某个「规则分类」筛选项并点击查询，**抓包检查发出的 HTTP 请求 Query 参数**，实证该筛选值是否根本未送入后端 API！
   - **P2 复现 · 科室下拉仅取第 1 页**：检查科室筛选下拉选项来源，核验当总页数 > 1 时是否仅含当前第 1 页数据出现的科室导致漏科；
   - 验证模式横幅（影子/阻断提示）、五张统计卡、缺陷卡行内闭环操作与 360 按钮。

### W4 · 前端类型与定向单测核验（10 分钟）
- 运行 `cd frontend; npm run typecheck` 及本包相关前端单测（`audit-type-roundtrip`、`prearchive-workbench`、`config` 等），记录输出与通过数至 `EXEC_LOG.md`。

### W5 · 双栈清理、防篡改复核与三件套交卷（15 分钟）
1. 停止 `18600` Sidecar + 停止 `18080` Demo + 运行 `clean_demo_ports_20260906.py`，确认 `18080/18081/18082/18600` 全部零监听残留、`data/demo`/`config/demo`/`logs/demo` 已清空。
2. 复查 10 文件 SHA-256（10/10 一致）、`git status --short`（零源码改动）、PHI/密钥正则扫描（0 命中）。
3. 补齐并核对 `review/067-test-wp05/{RECEIPT.md, TEST_MATRIX_RESULTS.md, EXEC_LOG.md}`（确认 145/145 路由无一遗漏）。
