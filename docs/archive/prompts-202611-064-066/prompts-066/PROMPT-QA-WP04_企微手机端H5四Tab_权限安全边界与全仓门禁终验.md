# PROMPT-QA-WP04 · 企微手机端 H5 四 Tab、权限安全边界与全仓门禁终验（约 1.5 小时）

> **所属总计划**：`docs/ACTIVE/066_FULL_SYSTEM_QA_AND_DATA_ACCURACY_AUDIT_PLAN_20261126.md`  
> **前置必读**：开工前必须先通读 `AGENTS.md`、`开发起步包/prompts-066/PROMPT-00_QA通用事实基线_只读与脱敏红线_必读.md` 与 `.agents/skills/med-audit-gates/SKILL.md`。  
> **推荐启动时间**：**随时可立即启动**（无需等待生产定时跑批）。  
> **严格红线**：**只测试不改代码！生产 `10.10.8.84` 严禁任何写操作或重启；全部 H5 交互与权限写负例测试仅在本地隔离 Demo 与 pytest/Vitest/Playwright 中执行；严禁 Git 写操作！**  
> **唯一允许写入目录**：`review/066-qa-wp04/`。

---

## 一、本包测试目标与时间分配（合计 ~90 分钟）

| 阶段 | 任务 | 建议耗时 |
| :---: | :--- | :---: |
| **W0** | 建目录、受保护文件 SHA-256 基线、`git status --short` 快照 | 5 分钟 |
| **W1** | **企微手机端 H5 四 Tab 真视口深度测试（320px / 375px / 430px）**：零折行像素级校验、严格 CSP（零内联 `<script>`/零 `on*=`/`Vue.reactive` 锚点）、Tab1~Tab4 全交互、排序 `oldest`/`overdue` 兼容、AI 质控科室搜索框与胶囊已选名回显、生产 `:3000` 只读响应头校验 | 30 分钟 |
| **W2** | **权限与安全红线专项矩阵验证**：WP-05R P1-3（`superseded_by` / `contract_valid=0` 过滤 + `discharge_dept` 兼容）、WP-05R P1-4（2,380 名 `timeliness_reader` 只读角色 `can_feedback=false` & 提交 403、`his_virtual` 403、有权限本科 200 / 跨科 403）、`MOBILE_TIMELINESS_EMPNO_LOGIN` 生产关闭核验、Dify 三层一致性离线守护 | 20 分钟 |
| **W3** | **全仓 L3 正式门禁回归终验**：执行 `scripts/run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json`（含后端全量 pytest + 预检全量 pytest + 前端 typecheck/unit/build/e2e + 锚值比对） | 25 分钟 |
| **W4** | 清理临时 Demo、产出固定三件套回执、复核受保护文件 SHA-256 与零源码污染 | 10 分钟 |

---

## 二、分步防呆执行指令（严格按序执行）

### 步骤 W0：现场保护与基线锚定（5 分钟）

```powershell
New-Item -ItemType Directory -Force -Path "review\066-qa-wp04\scripts" | Out-Null
git status --short > review\066-qa-wp04\git_status_before.txt
.venv\Scripts\python.exe -c "import hashlib, pathlib; files=['prompts/一致性核查正式版V6.yml','app/services/qc_audit_catalog.json','app/timeliness/scanner.py','app/services/scheduler_audit_runner.py','app/services/source_field_contract.py','app/services/scheduler_run_modes.py','app/routers/mobile_timeliness.py','prearchive_service/rules/example_rules.json']; [print(f'{f:<52} {hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()[:16]}') for f in files]"
```

---

### 步骤 W1：企微手机端 H5 四 Tab 真视口（320 / 375 / 430px）与 CSP 深度验收（30 分钟）

1. **静态 CSP 与结构铁律自检**（对 `static/templates/mobile/timeliness_h5.html`、`static/styles/mobile/timeliness_h5.css`、`static/scripts/mobile/timeliness_h5.js` 执行只读脚本并记入 `EXEC_LOG.md`）：
   ```powershell
   .venv\Scripts\python.exe -c "import pathlib, re; h=pathlib.Path('static/templates/mobile/timeliness_h5.html').read_text(encoding='utf-8'); j=pathlib.Path('static/scripts/mobile/timeliness_h5.js').read_text(encoding='utf-8'); print('inline_script_count=', len(re.findall(r'<script(?![^>]*\bsrc=)[^>]*>', h, re.I))); print('inline_event_attr_count=', len(re.findall(r'\son[a-z]+\s*=', h, re.I))); print('has_vue_reactive_before_mount=', ('Vue.reactive' in j and j.find('Vue.reactive') < j.find('.mount('))); print('cache_versions=', re.findall(r'timeliness_h5\.(?:js|css)\?v=[0-9a-zA-Z]+', h)); print('overdue_btn_legacy_count=', h.count(\"setEvtSort('overdue')\"))"
   ```
   - 必须全部满足：`inline_script_count == 0`、`inline_event_attr_count == 0`、`has_vue_reactive_before_mount == True`、`overdue_btn_legacy_count == 0`！
2. **前端 H5 渲染单元测试**：
   ```powershell
   Push-Location frontend
   npx vitest run tests/unit/mobile-h5-render.test.ts
   Pop-Location
   ```
3. **三档真实手机视口（`320×568`、`375×812`、`430×932`）Playwright 零折行像素实测**：
   - 启动本地隔离 Demo（`run-id qa066wp04`，端口 `18080`；如 W1 与 QA-WP03 并行执行请先查 18080 是否空闲，或等 18080 空闲后启动！）：
     ```powershell
     .venv\Scripts\python.exe scripts\demo_env.py create --run-id qa066wp04
     Start-Process -FilePath ".venv\Scripts\python.exe" -ArgumentList "scripts\demo_env.py","serve","--run-id","qa066wp04" -RedirectStandardOutput "review\066-qa-wp04\demo_serve.out.log" -RedirectStandardError "review\066-qa-wp04\demo_serve.err.log"
     Start-Sleep -Seconds 6
     Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:18080/api/health/live" | Select-Object StatusCode
     ```
   - 编写并运行 Playwright 视口检测脚本 `review/066-qa-wp04/scripts/w1_h5_viewport_check.mjs`（通过 `cd frontend && node ../review/066-qa-wp04/scripts/w1_h5_viewport_check.mjs` 运行，复用 `frontend/node_modules/playwright`）：
     - 在 `320×568`、`375×812`、`430×932` 三个视口下访问 `http://127.0.0.1:18080/mobile/qc/timeliness`，用 `demo_admin` / `Demo-12Dept!2026` 登录；
     - 实测检查项：
       1. 顶栏零横向溢出（`document.documentElement.scrollWidth <= window.innerWidth + 1`）、标题/按钮元素高度均单行（不折两行）；
       2. 点击个人中心打开 Bottom Sheet 显示角色/密码/退出；
       3. 依次点击 **Tab 1（超时解锁）、Tab 2（在院预警）、Tab 3（统计通报）、Tab 4（🤖 AI质控）**，确认零 `console.error`、零 `pageerror`、零 `HTTP 400/500`；
       4. 在 Tab 2 切换范围（当前在院 / 已出院未闭环 / 全部）与排序（最新发生 / 超时最久），确认网络请求 `sort=oldest` 返回 `200`；
       5. 在 Tab 4 打开科室筛选抽屉 `aiDeptSheet`，验证搜索框可过滤科室且选中后胶囊回显已选科室名，验证 7 类筛选中包含「医嘱与病程及护理质控」；
       6. 保存 3 个视口关键页面截图到 `review/066-qa-wp04/screenshots/`（仅本地脱敏 Demo 数据，严禁截生产 PHI 图！）。
   - 测完后立即停服销毁 Demo（若打算让 W3 `run_gates --full` 自动跑完后再销毁亦可，但**W4 收尾前必须停服销毁**！）。
4. **生产 `:3000` 手机端入口纯只读核查**：
   ```powershell
   ssh med-audit-prod "curl -sSI http://127.0.0.1:3000/mobile/qc/timeliness | grep -iE 'HTTP/|cache-control|content-security-policy'; curl -sS -o /dev/null -w 'unauth_overview=%{http_code}\n' http://127.0.0.1:3000/api/mobile/timeliness/overview; curl -sS -o /dev/null -w 'unauth_aiqc=%{http_code}\n' http://127.0.0.1:3000/api/mobile/timeliness/ai-qc/summary; echo -n 'EMPNO_LOGIN='; docker exec med-audit printenv MOBILE_TIMELINESS_EMPNO_LOGIN || echo UNSET"
   ```
   - 必须满足：`200 OK`、`Cache-Control: no-store`、`unauth_overview=401`、`unauth_aiqc=401`、`EMPNO_LOGIN=None`（或 `false`）。

---

### 步骤 W2：权限与安全红线矩阵 + Dify 三层一致性验证（20 分钟）

运行以下全套定向安全与契约测试，将完整通过数与退出码记入 `EXEC_LOG.md` 与 `MOBILE_AND_SECURITY_MATRIX.md`：

```powershell
.venv\Scripts\python.exe -m pytest tests/timeliness/test_wp04_overdue_cleanup_and_mobile_ai_qc.py tests/timeliness/test_mobile_his_empno_20261117.py tests/test_wp02_orders_qc_pipeline.py tests/test_dify_consistency_workflow.py tests/test_relation_policy.py -q
.venv\Scripts\python.exe scripts\dify\build_consistency_workflow.py --check
.venv\Scripts\python.exe scripts\dify\verify_consistency_workflow.py
.venv\Scripts\python.exe scripts\check_naming_convention.py
.venv\Scripts\python.exe prearchive_service\check_isolation.py
.venv\Scripts\python.exe scripts\check_documentation_20261002.py
```

逐项在 `MOBILE_AND_SECURITY_MATRIX.md` 中勾选并给出测试证据：
- [ ] `superseded_by` 历史版本与 `contract_valid=0` 记录在 `/overview`、`/ai-qc/summary`、`/ai-qc/patients`、`/ai-qc/patients/{id}` 均被排除（P1-3）；
- [ ] `discharge_dept` 回填列与旧 `dept` 列双列兼容（P1-3）；
- [ ] 全院只读 `timeliness_reader` 角色 `can_feedback == False` 且 `POST /ai-qc/feedback` 返 `403`（P1-4）；
- [ ] `his_virtual` 虚拟身份 `can_feedback == False` 且提交返 `403`（P1-4）；
- [ ] 具备 `edit_feedback` 权限的科室角色：本科提交 `200`、跨科提交 `403`（P1-4）；
- [ ] `/events?sort=oldest` 与 `/events?sort=overdue` 均返回 `200` 且排序一致（P2-6）；
- [ ] Dify `一致性核查正式版V6.yml` 与 `qc_audit_catalog.json` / 源码零漂移（`47 节点 / 57 边 / 19 JS / 14 契约样本` 全 PASS）；
- [ ] 预检 `prearchive_service/` 物理隔离零 `import app.*`；命名约定零 `mr_txt` 误用；文档校验 PASS。

---

### 步骤 W3：全仓 L3 正式门禁回归终验（25 分钟）

> **注意**：若 W1 的 Demo 主服务还在运行，请先将其停止销毁再跑 `--full`（避免 18080 端口冲突），或确认 `legacy_rule_center_e2e` 口径符合 `.agents/skills/med-audit-gates/SKILL.md`。

执行全仓唯一正式门禁入口并将完整输出落盘至 `review/066-qa-wp04/gate_full_run.log`：

```powershell
.venv\Scripts\python.exe scripts\demo_env.py stop --run-id qa066wp04
.venv\Scripts\python.exe scripts\demo_env.py destroy --run-id qa066wp04
.venv\Scripts\python.exe scripts\run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json | Tee-Object -FilePath "review\066-qa-wp04\gate_full_run.log"
```

- 核对每一项门禁结果与实测计数（全部必须 `PASS` 且**不低于** `docs/reference/gate_anchors.json` 锚值；`legacy_rule_center_e2e` 无 demo 时 `SKIPPED(no-demo)` 属正常口径，其余任何 `FAIL` 均须如实标红登记为缺陷，**严禁改测试或削弱断言凑绿**！）。

---

### 步骤 W4：产出固定三件套回执与受保护文件复核（10 分钟）

1. 生成 **`review/066-qa-wp04/MOBILE_AND_SECURITY_MATRIX.md`**：含三视口（320/375/430px）像素实测表、CSP 检查表、四 Tab 功能清单、安全与权限 8 项红线实测表、生产 `:3000` 只读核查表。
2. 生成 **`review/066-qa-wp04/RECEIPT.md`**：元数据、总放行结论、手机端体验评估、全仓 `--full --anchor-file` 门禁终表（与锚值逐项对比）、P0~P3 缺陷台账、供主控合并进 `01` 的摘要行。
3. 执行收尾复核并全部粘贴进 **`review/066-qa-wp04/EXEC_LOG.md`**：
   ```powershell
   .venv\Scripts\python.exe -c "import hashlib, pathlib; files=['prompts/一致性核查正式版V6.yml','app/services/qc_audit_catalog.json','app/timeliness/scanner.py','app/services/scheduler_audit_runner.py','app/services/source_field_contract.py','app/services/scheduler_run_modes.py','app/routers/mobile_timeliness.py','prearchive_service/rules/example_rules.json']; [print(f'{f:<52} {hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()[:16]}') for f in files]"
   .venv\Scripts\python.exe scripts\clean_demo_ports_20260906.py
   git status --short > review\066-qa-wp04\git_status_after.txt
   Compare-Object (Get-Content review\066-qa-wp04\git_status_before.txt) (Get-Content review\066-qa-wp04\git_status_after.txt)
   ```
   - 确认 8 个受保护文件 SHA-256 与 W0 100% 一致；确认 `Compare-Object` 零源码污染（仅 `review/` 下新增回执）。
