# PROMPT-WP04 · PC 与企微 H5 高危复核状态 UI、全链路测试与 L3 门禁终验（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md`、`开发起步包/prompts-068/PROMPT-00_068通用事实基线_架构约束与交付红线_必读.md` 以及 `review/068-wp01~03/DELIVERY.md`（确认前三包已落地且后端测试全绿）。  
> **本包定位**：打通医生与质控科的完整可视化交互（PC 端内涵质控患者详情 + 整改反馈页 + 系统配置开关无损编辑 + 企微手机端 H5 高危复核状态展示与申诉入口），并完成本地隔离 Demo 闭环实测与全仓 L3 `--full --anchor-file` 门禁终验。  
> **固定回执落位**：`review/068-wp04/{DELIVERY.md,EXEC_LOG.md,TEST_REPORT.md}`。  
> **严格禁止**：禁止生产写入与 Git 写；禁止 `npm install` / `pip install`；禁止修改 `prearchive_service/`、`prompts/`、`qc_audit_catalog.json`、`review/jhemr-fileverify-056/`；禁止修改 `01/02` 台账；收尾必须停清本地 Demo 端口！

---

## 一、本包白名单修改范围

- **允许修改的既有文件**：
  1. `frontend/src/api/` 下相关类型与接口封装（反馈/质控/配置 API，保持 `X-Requested-With: XMLHttpRequest`）
  2. `frontend/src/features/quality/components/PatientQcDetailView.vue`（展示高危复核中文状态徽标、「提交整改并申请 AI 复核」提示、复跑历史折叠区、质控科「人工豁免」按钮）
  3. `frontend/src/features/closure/` 下反馈列表/详情页组件（先用 `Get-ChildItem frontend\src\features\closure` 核对真实文件名！展示高危复核状态筛选/徽标、复核记录与质控科豁免弹窗）
  4. `frontend/src/features/governance/` 下系统配置/规则页组件（仅补充 `high_risk_recheck` 与 `jhemr_projection` 只读状态展示或带 `rawExtras` 无损往返的中文开关面板，**严禁破坏已有无损往返单测**）
  5. `static/templates/mobile/timeliness_h5.html` 与 `static/scripts/mobile/timeliness_h5.js`（企微 H5 AI 质控 Tab 显示高危复核中文徽标，点击「已整改」后准确提示「已进入 AI 定向复核队列」；严格遵守 CSP 零内联脚本并递增 `?v=` 缓存号）
  6. `static/ui-next/`（由 `npm run build` 自动同步生成）
- **允许新建的文件**：
  1. `frontend/tests/unit/high-risk-recheck-ui.test.ts`（前端 Vitest 单测：中文化标签、高危提交流转文案、人工豁免权限显隐、配置无损往返）
  2. `tests/test_068_wp04_e2e_closure_flow.py`（端到端闭环后端集成测试：高危入库 → 提醒命中 → 医生声明整改不放行 → EMR 修改探测 → 哈希无变化跳过 → 实质修改复跑通过自动结案 → 提醒自动消除 → 投影变为 `CLOSED`）

---

## 二、分阶段防呆执行步骤（S0 → S5，严格按序执行）

### S0 · 现场核对与前序测试确认（15 分钟）
1. 创建 `review/068-wp04/`，初始化 `EXEC_LOG.md`，记录 `git rev-parse HEAD`、`git status --short`、`git diff --stat`。
2. 定位前端真实文件（禁止凭猜测写路径）：
   ```powershell
   Get-ChildItem frontend\src\features\closure -Recurse -File | Select-Object FullName
   Get-ChildItem frontend\src\features\governance -Recurse -File | Select-Object FullName
   ```
3. 先跑前序三包测试与前端既有单测基线：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_068_wp01_recheck_state_and_detector.py tests/test_068_wp02_recheck_runner_and_scheduler.py tests/test_068_wp03_jhemr_reminders_and_projection.py -q
   cd frontend; npm run typecheck; npm run test:unit; cd ..
   ```

### S1 · PC UI-Next 高危复核体验与黄金三原则实现（45 分钟）
遵循「界面黄金三原则」（清晰可见状态与下一步动作、无英文枚举裸露、最小认知负担）：
1. **统一中文状态徽标与工具函数**（可在前端已有 quality/closure helper 中增加纯函数）：
   - 映射与 `PROMPT-00 §四` 100% 对齐，配合语义色：
     - `recheck_passed` / `manual_waived` → 绿色成功态
     - `recheck_queued` / `recheck_running` / `edit_detected` → 蓝色/青色进行态
     - `recheck_still_high` / `recheck_failed` → 红色/橙色警示态
     - `awaiting_edit` → 琥珀提醒态
   - **严禁在界面任何位置裸露 `recheck_queued`、`recheck_still_high` 等英文键或大块原始 `JSON.stringify`**。
2. **患者质控详情页（`PatientQcDetailView.vue`）与整改反馈页**：
   - 高危问题卡片/反馈项展示清晰中文状态徽标、已检测病历修改时间（有则显示）、最近复核次数；
   - 医生点击「提交整改」后，根据后端返回区分提示：
     - 若 `recheck_queued=true`：明确提示「整改说明已提交，高危问题已进入 AI 定向复核队列（复核通过后自动结案）」；
     - 否则保持「整改已登记」。
   - 提供「申请立即复核」按钮（调 `POST /api/qc-feedback/{id}/recheck-now`，带防连点 loading 态）与可折叠的「AI 复核记录」时间线（调 `GET /api/qc-feedback/{id}/recheck-jobs`）；
   - 仅当当前用户具备 `approve_feedback` 权限或为 `admin` 时显示「质控科人工豁免」按钮，点击弹窗必填中文理由（≥4 字，带持久可见中文标签），调用 `POST /api/qc-feedback/{id}/waive` 并刷新状态。
3. **系统配置页可视化（严格保 `rawExtras` 无损往返）**：
   - 在配置管理页面以清晰中文标签展示 `high_risk_recheck`（高危定向复跑总开关、EMR 修改轮询开关、防抖/冷却分钟数、单日复跑上限）与 `jhemr_projection`（无厂商 177 投影同步开关、试点科室码、摘要字数上限）配置块；
   - **铁律**：保存配置时必须透传全部未编辑字段（`rawExtras`），并确保已有配置无损往返单元测试全部通过！

### S2 · 企微手机端 H5 高危复核状态适配（25 分钟）
1. 核对 `static/templates/mobile/timeliness_h5.html` 与 `static/scripts/mobile/timeliness_h5.js` 的 AI 质控 Tab 代码；
2. 严守企微 H5 红线：
   - **零内联 `<script>`、零 `on*=` 属性**（全部事件用 Vue 模板绑定）；
   - 状态放在 `Vue.reactive(state)`；
   - 新增状态胶囊强制 `white-space: nowrap; flex-shrink: 0`（窄屏防折行）；
   - 医生在 H5 点击「已整改」后，若后端返回 `recheck_queued=true`，Toast 明确提示「已提交整改，高危问题待 AI 复核通过后结案」，卡片立即显示对应中文复核状态徽标；
   - 同步升级 `timeliness_h5.html` 中引用的 `timeliness_h5.js?v=...` 缓存版本号，并确保既有 `mobile-h5-render.test.ts` 全绿！

### S3 · 端到端闭环集成测试与前端单测（30 分钟）
1. 新建 **`tests/test_068_wp04_e2e_closure_flow.py`**，完整串跑一条真实业务闭环（离线 SQLite + mock EMR + mock Dify）：
   - Step 1：插入 1 条高危 `PushLog`（`severity="high"`）及对应配置（`high_risk_recheck.enabled=True`, `emr_poll_enabled=True`, `jhemr_ai_reminder.enabled=True`, 策略 `enabled=True`）；
   - Step 2：调 `GET /api/integrations/jhemr/ai-reminders` → `has_reminders=True, count=1`；调投影 `dry_run` → `high_count=1, status="OPEN"`；
   - Step 3：临床医生调 `POST /api/qc-feedback/{id}/rectify` → 返回非直闭环，`recheck_status="recheck_queued"`；此时再查 `ai-reminders` → **仍然 `has_reminders=True`**（确认“随便点已整改无法绕过提醒”）；
   - Step 4：模拟医生未改病历文字直接触发复跑 → 哈希一致标 `skipped_unchanged`（Dify 调用次数 == 0），提醒仍在；
   - Step 5：模拟 EMR `last_modify_date_time` 更新且病历实质内容修改 → 探测入队 → 定向复跑 mock Dify 返回 `severity="low"` → 自动写入 `superseded_by`、置 `status="rectified"` + `recheck_status="recheck_passed"`；
   - Step 6：再查 `ai-reminders` → **`has_reminders=False, count=0`**；再查投影 `dry_run` → 该病例不再为 `OPEN`（结案清除）；
   - Step 7：并行验证另一条高危病例走「普通医生调 `/waive` → 403；质控科调 `/waive` → 200 `manual_waived` → `ai-reminders` 立即消除」。
2. 新建 **`frontend/tests/unit/high-risk-recheck-ui.test.ts`**：
   - 验证全部 8 个 `recheck_status` 均有准确中文标签、零英文键回退；
   - 验证普通医生无豁免按钮、质控科/管理员可见豁免弹窗且理由 <4 字禁止提交；
   - 验证配置表单加载 `config.json.template` 中新增的 `high_risk_recheck` 与 `jhemr_projection` 后无损往返。

### S4 · 本地前端构建、隔离 Demo 冒烟与全仓 L3 门禁终验（35 分钟）
1. 构建前端并同步 `static/ui-next/`：
   ```powershell
   cd frontend
   npm run typecheck
   npm run test:unit
   npm run build
   cd ..
   ```
2. 跑 068 全系列后端测试：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_068_wp01_recheck_state_and_detector.py tests/test_068_wp02_recheck_runner_and_scheduler.py tests/test_068_wp03_jhemr_reminders_and_projection.py tests/test_068_wp04_e2e_closure_flow.py -q
   ```
3. 执行 **L3 全仓正式门禁终验**（唯一正式入口，不得跳过单项或削弱断言）：
   ```powershell
   .venv\Scripts\python.exe scripts/clean_demo_ports_20260906.py
   .venv\Scripts\python.exe scripts/run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json
   ```
   - 如遇非本包引入的存量失败，按 `AGENTS.md` §4 如实记录并与 `git diff` 核对边界；严禁跳过或削弱任何既有测试！
4. 收尾清理本地 Demo 残留与语法/文档/空白校验：
   ```powershell
   .venv\Scripts\python.exe scripts/demo_env.py stop
   .venv\Scripts\python.exe scripts/clean_demo_ports_20260906.py
   .venv\Scripts\python.exe -m compileall app tests scripts
   .venv\Scripts\python.exe scripts/check_naming_convention.py
   .venv\Scripts\python.exe scripts/check_documentation_20261002.py
   git diff --check
   ```

### S5 · 脱敏扫描与三件套终验回执（15 分钟）
1. 运行脱敏自检命令确认 `PHI_SECRET_HITS=0` 并贴入 `review/068-wp04/EXEC_LOG.md`：
   ```powershell
   .venv\Scripts\python.exe -c "import re; from pathlib import Path; d=Path('review/068-wp04'); hits=[]; [hits.append((p.name, k, m)) for p in sorted(d.glob('*.md')) for k, pat in [('api_key', r'app-[A-Za-z0-9]{16,}'), ('phone', r'(?<!\d)1[3-9]\d{9}(?!\d)'), ('bearer', r'Bearer\s+[A-Za-z0-9._-]{20,}'), ('long_digits', r'(?<![A-Za-z0-9_-])\d{7,}(?![A-Za-z0-9_-])')] for m in re.findall(pat, p.read_text(encoding='utf-8', errors='ignore'))]; print('PHI_SECRET_HITS=', len(hits), hits[:10])"
   ```
2. 按 `PROMPT-00 §五` 输出 `review/068-wp04/{DELIVERY.md,EXEC_LOG.md,TEST_REPORT.md}`（汇总 068 全四包交付清单、L3 门禁最终数据、下一步生产灰度前置审批清单），确认零未授权修改与零端口残留后**停止**。
