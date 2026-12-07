# PROMPT-00 · `067` 全系统深度测试通用事实基线、只读脱敏红线与回执规范（每包开工必读）

> **适用范围**：本文件为 `开发起步包/prompts-067/PROMPT-TEST-WP01 ~ WP06` 全部 6 个测试执行包的**最高前置约束**。  
> **冲突裁定规则**：`仓库真实代码 > AGENTS.md > 本文件（PROMPT-00）> 具体工作包（PROMPT-TEST-WP0x）`。发现提示词中某行号或路径与真实代码有微小偏移时，以真实代码为准并在 `EXEC_LOG.md` 中如实登记偏差，**严禁猜测编造**。

---

## 一、六条不可触碰的死红线（违反任一条直接判定整包 FAIL）

1. **纯测试取证，严禁修改任何业务源码与既有测试**：
   - 严禁修改 `app/`、`frontend/src/`、`static/`、`prompts/`、`config/`、`prearchive_service/`、`scripts/`、`tests/` 下任何既有文件！
   - 你唯一允许写入的目录只有你的专属回执目录：`review/067-test-wp0X/`（以及运行时的临时脚本用完放在 `review/067-test-wp0X/tmp_scripts/` 并在收尾或说明中保留可复现命令，严禁在仓库根目录、`docs/` 顶层或 `tests/` 遗留未登记散文件）。
   - **禁止抢写协作台账**：不要修改 `开发起步包/01_统一修改记录.md` 与 `02_协作任务板.md`（由主控 AI 统一复核后收口登记）。
2. **生产环境 `10.10.8.84` / `10.10.8.216` / `10.10.8.177` 100% 严格只读**：
   - 严禁执行任何 `INSERT/UPDATE/DELETE/DDL/GRANT`、严禁 `docker restart/stop/exec` 写操作、严禁修改生产 `config.json`、严禁触发真实患者 Dify 批量推送或真实企微外发。
   - 除 `TEST-WP06` 允许对生产做**严格只读查询**外，`TEST-WP01 ~ WP05` 原则上**全部在本地隔离环境（pytest / Demo `18080` + Sidecar `18600` / Playwright）**完成！
3. **零 PHI / 零明文密钥落盘**：
   - 所有落盘 Markdown/JSON/日志中，患者标识统一脱敏为 `P-<sha256[:8]>`；仅可保留数据库自增主键（如 `push_log_id`、`event_id`、`issue_id`）。
   - **严禁出现**：真实患者姓名、住院号、6 位及以上原始患者 ID、11 位手机号、身份证号、任何 `app-...` Dify API Key、数据库口令、`SECRET_KEY`、`Bearer <真实token>`。
   - 交卷前必须对自己的回执目录跑正则自检（见 §五），确认 0 命中。
4. **零 Git 写操作**：严禁运行 `git add`、`git commit`、`git push`、`git reset`、`git clean`、`git checkout --`。只允许 `git status --short`、`git diff --stat`。
5. **严禁引入新依赖**：不要执行 `pip install` / `npm install`。Python 固定使用 `.venv\Scripts\python.exe`（Python 3.11）。
6. **必须清理本地 Demo 进程与临时数据**：凡启动过 `demo_env.py serve` 或 `run_prearchive_demo_sidecar_20260904.py --serve` 的包，收尾必须停止服务、运行 `python scripts/clean_demo_ports_20260906.py`，确认 `18080/18081/18082/18600` 零监听残留、`data/demo`、`config/demo`、`logs/demo` 已清理（注意：`4173` 只报不杀）。

---

## 二、10 个受保护文件 SHA-256 基线（每包开工 W0 与收尾 Wn 必须双检）

开工第一件事和收尾最后一件事，运行下方命令并把**完整输出粘贴进 `EXEC_LOG.md`**，确保全部 10 个文件前 16 位 SHA-256 与基线 100% 一致：

```powershell
.venv\Scripts\python.exe -c "import hashlib; from pathlib import Path; files=['prompts/一致性核查正式版V6.yml','prompts/一致性核查正式版V5.yml','app/services/qc_audit_catalog.json','config/config.json.template','app/timeliness/scanner.py','app/services/orders_payload_builder.py','prearchive_service/rules/example_rules.json','prearchive_service/prearchive/collectors.py','app/services/audit_result_mapper.py','app/services/scheduler_audit_runner.py']; [print(hashlib.sha256(Path(f).read_bytes()).hexdigest()[:16], f) for f in files]"
```

| 基线 SHA-256（前 16 位） | 受保护文件路径 |
| :--- | :--- |
| `87e4fed40c581cf0` | `prompts/一致性核查正式版V6.yml` |
| `cf2ac0de384c49ca` | `prompts/一致性核查正式版V5.yml` |
| `41a1612503821405` | `app/services/qc_audit_catalog.json` |
| `5ba735cab49825a1` | `config/config.json.template` |
| `40331842b9c83892` | `app/timeliness/scanner.py` |
| `2cd2d3712cdc6635` | `app/services/orders_payload_builder.py` |
| `8469ebce3d273cf6` | `prearchive_service/rules/example_rules.json` |
| `c2976e4307b2b002` | `prearchive_service/prearchive/collectors.py` |
| `c9c098a977647517` | `app/services/audit_result_mapper.py` |
| `567c47bf84adb362` | `app/services/scheduler_audit_runner.py` |

---

## 三、Windows PowerShell 与隔离 Demo 环境标准操作模板（防踩坑）

### 3.1 Windows PowerShell 5.1 铁律
- 多条命令用 `;` 连接，**禁止用 `&&`**。
- `pytest` 必须写完整文件路径（PowerShell 不自动展开 `tests/test_*.py` 通配符）。
- 复杂 Python 测试脚本统一先写入 `review/067-test-wp0X/tmp_scripts/<name>.py`，再用 `.venv\Scripts\python.exe <脚本路径>` 执行，禁止内联多层嵌套引号与 `<` 重定向。
- 远端只读命令（仅 `TEST-WP06`）统一使用：
  ```powershell
  Get-Content "review\067-test-wp06\tmp_scripts\check.py" -Raw -Encoding UTF8 | ssh med-audit-prod "sed '1s/^\xef\xbb\xbf//' | tr -d '\r' | docker exec -i -e PYTHONPATH=/app -w /app med-audit python -"
  ```
- Oracle 11g 铁律：禁 `FETCH FIRST`（改用 `SELECT * FROM (...) WHERE ROWNUM <= N`）；禁对中文大 CLOB 用 `DBMS_LOB.SUBSTR(col, 4000, 1)`（直接 `SELECT` 小样本后在 Python 调 `.read()`）；`MED_TL_ACTION_LOG."mode"` 须双引号小写；`MED_TL_EVENT_HISTORY.REASON` 为 CLOB；`MED_PREARCHIVE_RUN` 无 `PATIENT_NAME` 列，有 `RUN_REVISION`。

### 3.2 本地隔离 Demo（12 科室合成数据）标准启停命令
> 启动前先确保无旧残留：`.venv\Scripts\python.exe scripts/clean_demo_ports_20260906.py`
- **创建隔离 Demo 数据**：
  ```powershell
  .venv\Scripts\python.exe scripts/demo_env.py create
  ```
- **后台启动主服务 Demo（端口 `18080`，合成管理员 `demo_admin` / `Demo-12Dept!2026`）**：
  ```powershell
  Start-Process -FilePath ".venv\Scripts\python.exe" -ArgumentList "scripts/demo_env.py","serve" -WindowStyle Hidden
  ```
  等待探活（每 2 秒轮询至 `http://127.0.0.1:18080/api/health` 返回 200）。
- **如需预检 Sidecar（端口 `18600`，`TEST-WP05` 专用）**：
  ```powershell
  Start-Process -FilePath ".venv\Scripts\python.exe" -ArgumentList "scripts/run_prearchive_demo_sidecar_20260904.py","--serve","--import-rules" -WindowStyle Hidden
  ```
  等待 `http://127.0.0.1:18600/healthz` 返回 200。
- **收尾必做清理**：
  ```powershell
  .venv\Scripts\python.exe scripts/demo_env.py stop
  .venv\Scripts\python.exe scripts/clean_demo_ports_20260906.py
  ```

### 3.3 关键代码事实锚点（禁止凭记忆写路径）
- 菜单 `dashboard` → 路由 `workbench` → `frontend/src/features/workbench/WorkbenchPage.vue`（质控总览）。
- 菜单 `workbench` → 路由 `governance-workbench` → `frontend/src/features/governance/WorkbenchPage.vue`（归档前形式核查）。
- PC 端 Hash 路由前缀为 `./#/`（例如 `http://127.0.0.1:18080/ui-next/#/quality/patients`），所有写请求必须带 `X-Requested-With: XMLHttpRequest`（当用 Cookie 认证时）。
- `MED_PUSH_LOG` 有效结果集须按 `SUPERSEDED_BY IS NULL`（应用层经 `apply_current_result_filter()`）。

---

## 四、3-Strike 阻塞熔断器与禁止敷衍守则

1. **3-Strike 熔断**：同一命令或同一失败用例在无新诊断证据时**连续失败 3 次立即停止重试**，把完整命令、报错堆栈、已排除原因记录到 `EXEC_LOG.md` 的「阻塞项」，标记该用例为 `BLOCKED` 后继续执行后续独立任务，绝不死循环空转。
2. **禁止敷衍标 PASS**：
   - 每个归属端点/页面/用例必须写明「**实际执行方式（pytest / HTTP 实测 / 真浏览器 Playwright / 生产只读）+ 实际返回状态码或关键数值 + 断言结论（PASS / FAIL / DEFECT_CONFIRMED / BLOCKED）**」。
   - **发现代码缺陷是本轮测试的核心价值！** 若用例按预期复现出了真实 Bug（例如 `/logs/{id}/marker` 跨科返回 200 而非 403），状态必须标为 **`FAIL (CONFIRMED_DEFECT)`** 并登记进 `RECEIPT.md` 缺陷表，绝不得为了“看起来全绿”而篡改断言或标 PASS！

---

## 五、标准化三件套回执格式与交卷自检

每包必须在固定目录 `review/067-test-wp0X/` 下交付 **3 份 Markdown 文件**（加可选脱敏 JSON/截图证据）：

1. **`RECEIPT.md`**（主控首看总评）：
   - 头部元信息：执行工具/真实模型、起止时间（精确到分钟，实际耗时）、Git HEAD、受保护文件 SHA-256 核对结论（`10/10 MATCH`）。
   - 执行总表：总用例数 / PASS / FAIL（实锤缺陷）/ BLOCKED / 覆盖端点数 / 覆盖页面数。
   - **缺陷总账表（按 P0 → P1 → P2 → P3 排序）**：编号、级别、模块/接口/页面、精准文件与行号、复现步骤、实际现象 vs 预期行为、临床或安全影响、最小修复建议。
   - **前端「黄金三原则」专项打分表**（对本包涉及页面的三原则逐项实测打分与违例截图/证据）。
2. **`TEST_MATRIX_RESULTS.md`**（`WP06` 为 `PROD_SAMPLES_110_TABLE.md`）：
   - 逐端点 / 逐页面 / 逐异常场景的完整实测明细表（每行含：编号、`METHOD + 路径` 或 页面/样本 ID、测试角色/场景、预期结果、实际返回状态与关键指标、判定）。
3. **`EXEC_LOG.md`**（全程可审计执行日志）：
   - W0 开工基线（`git status --short` + 10 文件 SHA-256 原始输出 + 本包自拟分阶段执行清单）；
   - 每个阶段（W1~Wn）实际运行的命令、退出码、通过/失败计数与耗时；
   - Wn 收尾复检（10 文件 SHA-256 原始输出 + `git status --short` + Demo 清理输出 + PHI/密钥扫描输出）。

### 交卷前必跑脱敏与防篡改自检命令（输出贴入 `EXEC_LOG.md`）
```powershell
.venv\Scripts\python.exe -c "import re; from pathlib import Path; d=Path('review/067-test-wp0X'); hits=[]; [hits.append((p.name, k, m)) for p in sorted(d.glob('*.md')) for k, pat in [('api_key', r'app-[A-Za-z0-9]{16,}'), ('phone', r'(?<!\d)1[3-9]\d{9}(?!\d)'), ('bearer', r'Bearer\s+[A-Za-z0-9._-]{20,}'), ('long_digits', r'(?<![A-Za-z0-9_-])\d{7,}(?![A-Za-z0-9_-])')] for m in re.findall(pat, p.read_text(encoding='utf-8', errors='ignore'))]; print('PHI_SECRET_HITS=', len(hits), hits[:10])"
```
（将 `wp0X` 替换为本包编号；`api_key`/`phone`/`bearer` 必须严格为 `0`，`long_digits` 如为端口/时间戳/SHA 须逐条说明确非患者号。）

### 缺陷分级统一标准
- **P0（阻断）**：越权读取/写入 PHI、抑制告警后仍真实外发、核心页面白屏/500、数据静默丢失/损坏、高危幻觉穿透门控。
- **P1（高优必修）**：功能失效（如 CSP 阻断打印按钮）、列表与导出结果不一致、竞态覆盖/状态错乱、重推失败误报成功、严重黄金三原则违例（误删/丢失表单/错序覆盖）。
- **P2（中优改进）**：交互提示缺失、映射兜底文案粗糙、键盘/窄屏轻度体验缺陷、性能偏慢。
- **P3（低优建议）**：文案微调、样式对齐、日志噪音优化。
