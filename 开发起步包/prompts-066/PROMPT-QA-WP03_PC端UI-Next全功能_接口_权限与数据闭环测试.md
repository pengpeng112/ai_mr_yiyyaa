# PROMPT-QA-WP03 · PC 端 UI-Next 全功能、接口、权限与数据闭环测试（约 1.5 小时）

> **所属总计划**：`docs/ACTIVE/066_FULL_SYSTEM_QA_AND_DATA_ACCURACY_AUDIT_PLAN_20261126.md`  
> **前置必读**：开工前必须先通读 `AGENTS.md`、`开发起步包/prompts-066/PROMPT-00_QA通用事实基线_只读与脱敏红线_必读.md` 与 `.agents/skills/med-audit-demo-stack/SKILL.md`。  
> **推荐启动时间**：**随时可立即启动**（无需等待生产定时跑批）。  
> **严格红线**：**只测试不改代码！所有写操作测试（登录/反馈/豁免/规则保存/手动推送）只能在本地隔离 Demo `127.0.0.1:18080` 与 pytest/Playwright 中运行，严禁在生产 `10.10.8.84` 点任何写按钮或发 POST/PUT/DELETE！严禁 Git 写操作！**  
> **唯一允许写入目录**：`review/066-qa-wp03/`（外加 `demo_env.py` 自管的临时 demo 目录，测完必须销毁）。

---

## 一、本包测试目标与时间分配（合计 ~90 分钟）

| 阶段 | 任务 | 建议耗时 |
| :---: | :--- | :---: |
| **W0** | 建目录、受保护文件 SHA-256 基线、查 18080/18600 端口是否干净 | 5 分钟 |
| **W1** | 起本地 12 科室隔离 Demo（`18080`）+ 规则中心 Sidecar（`18600`），跑全套 UI-Next Playwright E2E（含 `synthetic-demo-real.spec.ts` 真后端闭环）与规则中心正向/降级双轮 E2E | 25 分钟 |
| **W2** | **PC 端 5 组 22 页面全覆盖浏览器 + 接口巡测**：逐页检查渲染、零 console/pageerror、零英文枚举/NULL/BFF 泄露、临床行动卡定位（WP-05R P1-5）、动态双栏标签、患者 360 抽屉、无损 `rawExtras` 往返、D8 禁锁 400、Relay 局部保存、CSRF 拦截、RBAC 跨科 403 与导出审计落库 | 35 分钟 |
| **W3** | **生产 `10.10.8.84` 纯只读接口与边界巡检**（仅 `GET`）：`:8000`/`:3000` 入口、`/docs` 404 封闭、`/api/integrations/jhemr/*` 503 封闭、未认证接口 401/403、生产核心统计只读耗时实测 | 15 分钟 |
| **W4** | 停服销毁 Demo、清理端口、产出固定三件套回执、复核受保护文件 SHA-256 | 10 分钟 |

---

## 二、分步防呆执行指令（严格按序执行）

### 步骤 W0：现场保护与端口预检（5 分钟）

```powershell
New-Item -ItemType Directory -Force -Path "review\066-qa-wp03\scripts" | Out-Null
git status --short > review\066-qa-wp03\git_status_before.txt
.venv\Scripts\python.exe -c "import hashlib, pathlib; files=['prompts/一致性核查正式版V6.yml','app/services/qc_audit_catalog.json','app/timeliness/scanner.py','app/services/scheduler_audit_runner.py','app/services/source_field_contract.py','app/services/scheduler_run_modes.py','app/routers/mobile_timeliness.py','prearchive_service/rules/example_rules.json']; [print(f'{f:<52} {hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()[:16]}') for f in files]"
.venv\Scripts\python.exe scripts\clean_demo_ports_20260906.py
```
> 注意：`clean_demo_ports_20260906.py` 默认为 dry-run 只打印；端口 `4173` 遵循「只报不杀」原则。

---

### 步骤 W1：本地隔离 Demo + Playwright 全量 E2E 实测（25 分钟）

1. 创建并启动独立隔离 Demo（run-id 固定 `qa066wp03`）：
   ```powershell
   .venv\Scripts\python.exe scripts\demo_env.py create --run-id qa066wp03
   ```
   在后台进程或新终端启动 Demo 主服务（`127.0.0.1:18080`）：
   ```powershell
   Start-Process -FilePath ".venv\Scripts\python.exe" -ArgumentList "scripts\demo_env.py","serve","--run-id","qa066wp03" -RedirectStandardOutput "review\066-qa-wp03\demo_serve.out.log" -RedirectStandardError "review\066-qa-wp03\demo_serve.err.log"
   Start-Sleep -Seconds 6
   Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:18080/api/health/live" | Select-Object StatusCode, Content
   ```
2. 执行前端类型检查、单元测试与 UI-Next 全量 Playwright E2E（含真后端 `synthetic-demo-real.spec.ts`）：
   ```powershell
   Push-Location frontend
   npm run typecheck
   npm run test:unit
   npx playwright test
   $env:SYNTHETIC_DEMO_E2E="true"; $env:PLAYWRIGHT_BASE_URL="http://127.0.0.1:18080/ui-next/"; npx playwright test tests/e2e/synthetic-demo-real.spec.ts; Remove-Item Env:SYNTHETIC_DEMO_E2E, Env:PLAYWRIGHT_BASE_URL -ErrorAction SilentlyContinue
   Pop-Location
   ```
3. 执行规则中心 Sidecar（`18600`）正向 + 降级双轮 E2E（严格遵循 `.agents/skills/med-audit-demo-stack/SKILL.md` §3）：
   - 先启动 sidecar，跑正向轮 `LEGACY_E2E=true npx playwright test -c playwright.legacy.config.ts tests/e2e-legacy/rule-center.spec.ts`；
   - 再停止刚才启动的 sidecar 进程，跑降级轮 `RULE_CENTER_SIDECAR=0` + `LEGACY_E2E=true`；
   - 记录每条命令的 passed/skipped/failed 数量与退出码到 `EXEC_LOG.md`。

---

### 步骤 W2：PC 端 5 组 22 页面全覆盖 + 15 项核心功能/权限/闭环实测（35 分钟）

在 Demo 主服务 `http://127.0.0.1:18080` 运行状态下，编写并运行真浏览器/API 巡测脚本 `review/066-qa-wp03/scripts/w2_pc_22pages_and_api_qa.py`（先检查 `demo_admin` / `Demo-12Dept!2026` 与 `clinician_d001` / `Demo-12Dept!2026` 两个账号）。

#### 必测 22 页面清单（对照 `frontend/src/router/route-manifest.ts` 逐页实测，严禁漏页）

| # | menuId | 路由路径（`/ui-next/...`） | 中文标题 | 必验关键点 |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `dashboard` | `workbench` | 质控总览 | 1-call `workbench-overview` 200；四态势卡与图表正常；零 console/pageerror |
| 2 | `timeliness-stats` | `timeliness/stats` | 时效统计分析 | 三档排序、科室/医生排名、趋势图正常 |
| 3 | `timeliness-approvals` | `timeliness/approvals` | 解锁审批与豁免 | 状态卡、日期筛选、豁免/审批按钮行为正确 |
| 4 | `patient-qc` | `quality/patients` | 内涵质控工作台 | 高危红条、打开详情抽屉→**临床行动卡速览点击滚动定位（WP-05R P1-5）**、动态双栏标题、长证据折叠展开、360 按钮 |
| 5 | `audit` | `quality/records` | AI 内涵质控记录 | 列表筛选、详情复用正常 |
| 6 | `timeliness-events` | `quality/timeliness-events` | 在院时效台账 | 列表、筛选、剩余胶囊、360 按钮正常 |
| 7 | `timeliness-monthly` | `quality/timeliness-monthly` | 时效月度考核 | 自定义区间查询 + Excel 导出返回 200 且写 `ExportAuditLog` |
| 8 | `relay-alert-logs` | `closure/alerts` | 企微告警记录 | 列表筛选 + 360 按钮正常 |
| 9 | `feedback` | `closure/feedback` | 临床整改反馈 | 列表 + 提交/更新反馈闭环 + 360 按钮正常 |
| 10 | `workbench` | `governance/workbench` | 归档前形式核查 | 五态势卡、核查列表、缺陷卡、360 按钮正常 |
| 11 | `audit-types` | `governance/audit-types` | 内涵与预检规则 | 展示全部 7 类（含第 7 类医嘱中文徽标）、3 步向导抽屉编辑保存不洗丢 `rawExtras` |
| 12 | `prearchive-rules` | `governance/prearchive-rules` | 归档前形式预检规则 | 展示 16 条正式规则、引擎模式标签正常 |
| 13 | `timeliness-rules` | `governance/timeliness-rules` | 时效锁定规则 | 三轨横幅、18 条规则展示、**D8 红线：`CHIEF_FIRST_ROUND` 界面禁用 `LOCK_EMR`** |
| 14 | `push` | `tasks/push` | 手动补推与重查 | 表单标签全中文、查询预览 200 |
| 15 | `push-progress` | `tasks/progress` | 任务执行进度 | 直达路由可正常渲染 |
| 16 | `scheduler` | `tasks/scheduler` | 定时调度管理 | 双调度（日增/出院终末）页签与诊断信息正常 |
| 17 | `config` | `governance/config` | 数据源与系统配置 | 各页签渲染正常、无明文密码/API Key 暴露 |
| 18 | `relay` | `governance/relay` | 企微接收人配置 | 局部保存不洗丢已有 `base_url` 与 `secret_key_enc` |
| 19 | `config-runtime` | `system/runtime` | 运行配置摘要 | 直达路由可正常渲染，无明文密钥 |
| 20 | `health` | `system/health` | 系统健康状态 | 健康检测展示正常 |
| 21 | `access` | `system/access` | 用户与角色权限 | 角色/用户/科室/菜单权限列表正常 |
| 22 | `debug` | `system/debug` | Dify 接口调试 | 页面渲染无报错 |

#### 必测 15 项后端核心接口与安全/边界用例（在本地 Demo `18080` + 定向 pytest 中逐项实测）
1. **CSRF 防护**：带登录 Cookie 调写接口且故意不带 `X-Requested-With: XMLHttpRequest` → 必须返回 **403**；带上后放行。
2. **D8 禁锁硬拦截**：调用 `PUT/POST` 尝试将 `CHIEF_FIRST_ROUND`（`JH04.02.008`）改为 `action_mode="LOCK_EMR"` → 必须返回 **400**。
3. **Relay 局部保存保护**：`POST /api/config/relay-alert` 仅传部分字段（不传 `secret_key`）→ 已有 `secret_key_enc` 与非空 `base_url` 保持无损。
4. **导出审计留痕**：触发至少 2 个导出接口（如时效月度 Excel、患者质控导出）→ 返回 200 且 `export_audit_log` 表新增对应审计记录。
5. **RBAC 菜单与接口越权**：`clinician_d001` 访问 `admin` 专属配置/用户管理接口（如 `GET /api/users`、`POST /api/config/...`）→ 必须返回 **403**；查其他科室患者数据 → 必须拦截或空集。
6. **高危结果契约与前端人话守护**：跑定向 pytest & vitest 验证：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_wp01_dify_v6_contract_alignment.py tests/test_wp01_perf_and_overview.py tests/test_audit_type_template_standalone.py -q
   Push-Location frontend; npx vitest run tests/unit/patient-qc-human-display.test.ts tests/unit/audit-type-roundtrip.test.ts tests/unit/relay-config-partial-save.test.ts; Pop-Location
   ```
7. **页面英文机器词 / `NULL` / `BFF` / 未折叠 `JSON.stringify` 扫描**：遍历 22 页面渲染文本，记录任何直接暴露给临床医护人员的裸英文枚举或 `undefined`/`NaN`/`[object Object]`。

---

### 步骤 W3：生产 `10.10.8.84` 纯只读接口与边界巡检（15 分钟，严禁任何写请求！）

仅允许执行 `GET` 探活与只读状态检查（脚本保存为 `review/066-qa-wp03/scripts/w3_prod_readonly_probe.py`）：
1. 通过 `ssh med-audit-prod` 在宿主机回环只读探测（绝不写库、不改配置）：
   - `GET http://127.0.0.1:8000/api/health/live` → 必须 `200`
   - `GET http://127.0.0.1:8000/` → 必须 `302` 重定向至 `/ui-next/`
   - `GET http://127.0.0.1:8000/ui-next/` → 必须 `200`
   - `GET http://127.0.0.1:8000/docs` → 必须 `404`（生产关闭 API 文档红线）
   - `GET http://127.0.0.1:8000/api/patients`（无 Token）→ 必须 `401`
   - `GET http://127.0.0.1:8000/api/users`（无 Token）→ 必须 `401`
   - `POST http://127.0.0.1:8000/api/integrations/jhemr/submission-checks`（空体无签名，或 `GET`）→ 必须返回 `503`（`JHEMR_INTEGRATION_ENABLED` 关闭红线，或 `401/403/503` 非 200）
   - `GET http://127.0.0.1:3000/mobile/qc/timeliness` → 必须 `200` 且响应头含 `Cache-Control: no-store`
   - `docker ps` 核查 `med-audit` 与 `med-prearchive` 双容器均为 `healthy`、`RestartCount` 无异常增加。

---

### 步骤 W4：彻底清理本地 Demo + 产出三件套回执 + SHA-256 复核（10 分钟）

1. **必须清理临时 Demo（不留残留进程与临时目录）**：
   ```powershell
   .venv\Scripts\python.exe scripts\demo_env.py stop --run-id qa066wp03
   .venv\Scripts\python.exe scripts\demo_env.py destroy --run-id qa066wp03
   .venv\Scripts\python.exe scripts\clean_demo_ports_20260906.py
   ```
   （如仍有本包启动的 18080/18600 残留进程，核对 PID 归属后只终止本包进程，严禁杀 4173。）
2. 生成固定三件套回执：
   - **`review/066-qa-wp03/PC_FEATURE_CHECKLIST_22PAGES.md`**：22 页面逐页表（含路由、HTTP/渲染状态、console/pageerror 数、英文/NULL 扫描结果、核心功能实测结论）+ 15 项接口/安全/权限用例表 + 生产只读探活表。
   - **`review/066-qa-wp03/RECEIPT.md`**：元数据、总放行结论、E2E/Vitest/Pytest 通过汇总、P0~P3 缺陷台账、供主控合并进 `01` 的摘要行。
   - **`review/066-qa-wp03/EXEC_LOG.md`**：W0/W4 受保护文件 SHA-256 两次核验、每条命令退出码、`git status` 前后比对零源码污染证明。
