# PROMPT-TEST-WP02 · 内涵质控工作台、闭环权限、导出一致与报告打印全链路测试（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md` 与 `开发起步包/prompts-067/PROMPT-00_通用测试红线_环境基线与回执规范_必读.md`。严守**纯测试、零改源码、零生产写入、零 PHI、零 Git 写**六大红线！  
> **固定回执落位（必须精确匹配）**：
> - `review/067-test-wp02/RECEIPT.md`
> - `review/067-test-wp02/TEST_MATRIX_RESULTS.md`
> - `review/067-test-wp02/EXEC_LOG.md`

---

## 一、本包测试范围（53 条主应用接口 + 6 个前端页面 + 打印 HTML 页）

- **全量覆盖路由（53 条，须在 `TEST_MATRIX_RESULTS.md` 逐条实测登记）**：
  1. `app/routers/patient_qc.py`（`/api/patient-qc`，10 条）：患者聚合列表、患者质控详情、选项列表、医生快捷整改 `feedback/quick-action`、企微告警重发、质控汇总导出与病历导出；
  2. `app/routers/qc_feedback.py`（`/api/qc/feedback`，23 条）：反馈列表/详情/创建/更新/删除、分配、`cases/{log_id}/confirm`、历史记录、统计、告警日志查询、导出；
  3. `app/routers/logs.py`（`/api/logs`，11 条）：流水列表、详情、统计、CSV 导出、单条重推 `/{log_id}/retry`、`GET/POST /{log_id}/marker`、删除/选项；
  4. `app/routers/audit.py`（`/api/audit`，2 条）：导出审计日志列表与查询；
  5. `app/routers/report.py`（3 条）：`/report/{log_id}` HTML 打印报告、报告 JSON、票据校验；
  6. `app/routers/patients.py`（`/api/patients`，4 条）：患者基础检索与列表接口。
- **覆盖前端页面（6 页 + 打印页）**：`PatientQcPage.vue`、`PatientQcDetailView.vue`（842 行）、`AuditRecordListPanel.vue`（887 行）、`AuditRecordsPage.vue`、`PatientDetailStandalonePage.vue`、`FeedbackPage.vue`、`AlertLogsPage.vue`、以及服务端渲染打印页 `/report/{log_id}`。

---

## 二、分阶段防呆执行步骤（W0 → W5，严格按序执行）

### W0 · 基线冻结与既有测试摸底（15 分钟）
1. 创建 `review/067-test-wp02/tmp_scripts/`，记录 `EXEC_LOG.md` 的 W0 10 文件 SHA-256 与 `git status --short`。
2. 脚本自动提取 6 个 router 文件全部 53 条路由清单写入 `TEST_MATRIX_RESULTS.md` 模板。
3. 跑相关既有单测基线（记录退出码与用例数）：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_066r_remediation_20261127.py tests/test_logs_export_scope_20261004.py tests/test_patient_qc.py tests/test_qc_feedback.py -q
   ```
   （先用 `Get-ChildItem tests` 确认实际文件名，涵盖 `logs`/`patient_qc`/`feedback`/`report`/`export` 相关测试文件全部跑一遍。）

### W1 · 启动隔离 Demo 并构造多类型多科室合成质控数据（20 分钟）
1. 清理端口 → `demo_env.py create` → 启动 `18080` Demo。
2. 准备测试账号：管理员 `demo_admin`、A 科医生（仅看 A 科）、B 科只读查看员 `timeliness_reader`（绑定 B 科）、A 科只读查看员 `timeliness_reader`（绑定 A 科）、匿名请求。
3. 在 Demo 中触发 1 次合成推送（或复用 Demo 预置的 12 科合成 `PushLog` 数据），确认 Demo 库内存在：
   - 至少 2 个不同科室的患者；
   - 包含 `progress_vs_nursing` 与至少 1 个非 legacy 类型（如 `orders_vs_progress_nursing` / `discharge_vs_frontpage`，且其 `medical_evidence_json="[]"`、`extra_json` 含 `medical_evidence_legacy`）；
   - 包含已被 `superseded_by` 替代的历史旧记录（验证列表中绝不把已替代旧结果算入有效集）。

### W2 · 重点 P0/P1 安全与数据一致性专项接口深测（45 分钟）
编写脚本 `review/067-test-wp02/tmp_scripts/wp02_api_deep_audit.py`，逐项实测并保存原始脱敏证据：
1. **P0 专项复现 1 · `GET /api/logs/{log_id}/marker` 跨科越权核验（对照 `app/routers/logs.py:921-936`）**：
   - 用仅绑定 A 科的普通用户 / `timeliness_reader`，请求 B 科患者的 `GET /api/logs/{B_log_id}/marker`；
   - 对比同一用户请求 `GET /api/logs/{B_log_id}`（应返回 403）；
   - 实证记录 `GET /marker` 是否返回 200 且泄露了 B 科 `patient_id`、`visit_number`、`reviewed_by`！若复现则标 `FAIL (CONFIRMED_P0_DEFECT)`！
   - 同测 `POST /api/logs/{log_id}/marker` 是否严格要求 admin（非 admin 必 403）。
2. **P0 专项复现 2 · `POST /api/patient-qc/feedback/quick-action` 写权限核验（对照 `app/routers/patient_qc.py:1154-1215`）**：
   - 场景 A（首次尚无 `QCFeedback` 行）：用 **A 科 `timeliness_reader`（纯只读角色）** 对 A 科患者发送 `POST /api/patient-qc/feedback/quick-action`（`action="rectified"`）——实证是否 200 写入成功并置 `suppress_ai_push=True`！
   - 场景 B（跨科室）：用 A 科医生对 B 科患者调用 `quick-action` 与 `cases/{log_id}/confirm`——验证是否严格拦截 403！
   - 场景 C（已有反馈记录）：用 B 科角色操作 A 科已有反馈——验证 `_check_feedback_permission` 与多科室 `data_scope` 口径是否一致（参考 `qc_feedback.py:49`）。
3. **P1 专项复现 3 · 日志列表 vs CSV 导出逐 ID 一致性比对（对照 `app/routers/logs.py:359` vs `655`）**：
   - 分别用以下筛选条件调用 `GET /api/logs` 与 `GET /api/logs/export`（CSV）：
     - ① 按科室名称子串（例如某科室名包含另一科室前缀，验证列表精确匹配 vs CSV 模糊匹配是否行数不同！）；
     - ② 按推送时间区间 `push_time_from` / `push_time_to`（验证 CSV 端点是否缺少这两参数导致导出全量不匹配！）；
     - ③ 按 `audit_type_code`、`severity`、以及用有科室限制的非管理员账号导出；
   - 逐行比对列表 ID 集合 vs CSV 导出 ID 集合，记录差异率；同时校验每次导出后 `GET /api/audit/exports`（`ExportAuditLog`）是否准确新增 1 条审计记录！
4. **P1 专项复现 4 · 6 类非 legacy 详情证据恢复核验（验证 `066R` 修复在 4 处路由全部生效）**：
   - 对非 legacy 记录（`medical_evidence_json="[]"` 但 `extra_json` 有证据），同时调用 `GET /api/patient-qc/patient-detail`、`GET /api/logs/{id}`、`GET /api/qc/feedback/{id}`，核验三处返回的 `medical_evidence` / `nursing_evidence` 均非空！
5. **P1 专项复现 5 · 单条日志重推 `POST /api/logs/{id}/retry` 边界测试**：
   - 测试已达最大重试次数、Dify 返回解析失败（保留旧结果）、非管理员/跨科用户触发、已替代旧记录重推，记录 HTTP 状态码与 `success` 字段值（验证是否返回 HTTP 200 + `success: false`）。
6. **全量 53 条路由补齐测试**：对其余全部路由（含 `patients.py`、`qc_feedback.py` 分配/状态流转/历史/删除、`patient_qc.py` 两种导出）完成正向 + 匿名 401 + 越权 403 + 非法 ID 404/400 测试。

### W3 · 真浏览器 Playwright 深度交互测试 + 黄金三原则审计（40 分钟）
编写脚本 `review/067-test-wp02/tmp_scripts/wp02_browser_test.mjs` 对隔离 Demo `18080` 真浏览器实测（截图留存至 `review/067-test-wp02/screenshots/`）：
1. **P1 专项复现 6 · `/report/{log_id}` 打印与返回按钮 CSP 实测（对照 `app/routers/report.py:316-317`）**：
   - 浏览器打开真实带响应头的 `/report/{log_id}`，监听 `console` 和 `securitypolicyviolation` 事件；
   - 点击「打印报告」与「返回」按钮，核验是否触发 CSP 报错（`Refused to execute inline event handler`）导致按钮完全无响应！截屏并记录真实 CSP 报错原文。
2. **`PatientQcPage.vue` 双视角 + 黄金三原则实测**：
   - 切「按患者汇总」与「按核查流水」双视角；点击顶部 4 张快捷筛选卡；
   - **一致性检查（对照 `PatientQcPage.vue:351/387`）**：核对「高危患者」卡片数值 vs 「全部患者」数值的统计口径（当页记录累计 vs 跨页去重患者总数），记录是否误导；
   - **错序回包测试**：用 `page.route` 让第 1 次筛选请求延迟 1500ms、第 2 次筛选立即返回，检查列表是否被旧请求覆盖！
   - **刷新保持检查（减轻记忆负担）**：设置科室+风险筛选后按 F5 刷新页面，记录筛选条件是否丢失。
3. **`PatientQcDetailView.vue` 四区块交互实测**：
   - 临床行动卡速览点击锚点定位 + 高亮；双栏证据标题动态匹配审计类型；长证据折叠展开；360 全息按钮跳转 URL 构造；
   - **单条重推误报复现（对照 `PatientQcDetailView.vue:591`）**：拦截 `POST /api/logs/{id}/retry` 返回 HTTP 200 `{success: false, message: "已达最大重试次数"}`，观察前端是否仍弹出绿色成功提示「重推已提交」！
   - **闭环对象一致性检查（对照 `PatientQcDetailView.vue:94/550`）**：对含多个缺陷维度的记录点击单个维度卡上的闭环按钮，抓包确认实际提交的 payload 是整条 `push_log_id` 还是单维度，检查弹窗是否明确告知“将闭环整条核查记录”。
4. **`FeedbackPage.vue` 与 `AlertLogsPage.vue` 全功能实测**：
   - 筛选、详情抽屉、状态流转（待处理→已整改→已关闭）、告警日志状态筛选与重试、360 按钮、导出、空态/错态/加载态检查。

### W4 · 导出大数据与并发读压力检查（15 分钟）
1. 在 Demo 下并发执行 `GET /api/patient-qc/patients` + `GET /api/logs` + `GET /api/logs/export`（5 并发），确认无 500、无连接池耗尽、记录耗时与导出文件可正常用 `csv`/openpyxl 解析且不含未脱敏错误堆栈。

### W5 · 清理、防篡改复核与三件套交卷（15 分钟）
1. 停止 Demo 并清理端口 `clean_demo_ports_20260906.py`。
2. 复查 10 文件 SHA-256、`git status --short`、PHI/密钥正则扫描（0 命中）。
3. 补齐 `review/067-test-wp02/{RECEIPT.md, TEST_MATRIX_RESULTS.md, EXEC_LOG.md}`。
