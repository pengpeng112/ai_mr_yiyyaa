# PROMPT-00 · `066` 全系统测试与数据抽查通用事实基线（所有 QA 包开工必读）

> **所属总计划**：`docs/ACTIVE/066_FULL_SYSTEM_QA_AND_DATA_ACCURACY_AUDIT_PLAN_20261126.md`  
> **适用对象**：承接 `QA-WP01` / `QA-WP02` / `QA-WP03` / `QA-WP04` 的独立测试执行 AI。  
> **生效日期**：2026-11-26（对应生产固化镜像 `med-audit:065-20261126` SHA `1317f6e59cbe` + `med-prearchive` SHA `ab4905310aa3`）。

---

## 一、六条绝对不可逾越的红线（违背任一条即本次回执作废）

1. **只测试不改代码（最高红线）**：你是**独立 QA 验收官**，不是开发修复者！**严禁修改** `app/`、`frontend/src/`、`static/`、`prompts/`、`config/`、`prearchive_service/`、`tests/`、`docs/`、`开发起步包/` 下任何已有文件。你的唯一允许写入目录是**自己任务包对应的 `review/066-qa-wpNN/` 目录**！发现任何 Bug，只详细记录复现步骤与证据写入回执，**绝不要“顺手修复”**。
2. **生产环境 100% 严格只读**：对 `10.10.8.84`（`ssh med-audit-prod`）、`10.10.8.216`（Oracle）、`10.10.8.177`（Vastbase）**只允许 `SELECT` / `GET` / `docker logs` / `docker ps`**；严禁执行任何 `INSERT/UPDATE/DELETE/DDL`、严禁修改生产 `config.json`、严禁重启容器、严禁触发生产 Dify 批量推送、严禁在生产页面点击任何写按钮（反馈/豁免/解锁/保存配置）、严禁调用 `app.main` 或 `init_db()`。
3. **写功能测试严格隔离在本地 Demo**：所有涉及登录修改、提交反馈、审批豁免、规则保存、端口启停的测试，**只能在本地 `127.0.0.1:18080` 隔离 Demo（`scripts/demo_env.py`）与本地 pytest/Vitest/Playwright 中执行**，测完必须停服销毁隔离目录。
4. **患者隐私（PHI）与密钥零落盘**：
   - 严禁在任何 Markdown 回执、JSON 样例表、日志或回复中出现：**真实患者姓名、真实住院号、6 位及以上原始患者 ID、身份证号、手机号、任何 API Key / `SECRET_KEY` / 数据库口令**；
   - 样例唯一标识统一写：`P-<sha256(patient_id:visit_number)[:8]>` + 应用库数字主键（如 `push_log_id=256801`、`event_id=18902`、`issue_id=xxx`）；
   - 摘录病历/医嘱临床原文片段作对照依据时，**必须先运行脱敏正则**将 `患者姓名/姓名/住院号/6位以上数字/手机号` 替换为 `<姓名>`/`<ID>`/`<号码>`，严禁贴整段未脱敏病历。
5. **零 Git 写操作**：严禁运行 `git add`、`git commit`、`git push`、`git reset`、`git clean`、`git checkout --`。仅允许 `git status --short`（只读）确认工作区未被你污染。
6. **严禁伪造数据或敷衍“全部通过”**：每一条抽查样例必须对应真实查询出的记录 ID 与真实文本对比；每一条命令必须粘贴真实退出码；如遇环境阻塞连续 3 次同类失败无新进展，**立即触发 3-Strike 熔断停止**并在 `EXEC_LOG.md` 如实记录阻塞原因，严禁脑补结果。

---

## 二、受保护文件 SHA-256 基线（开工 W0 与收尾 W4 必核两次）

每包开工前与收尾前，必须执行下方 PowerShell 命令验证 8 个核心文件的 SHA-256 与下表 **100% 完全一致**（证明本轮测试未污染任何源码或规则文件），并将两次核验输出粘贴进 `review/066-qa-wpNN/EXEC_LOG.md`：

```powershell
.venv\Scripts\python.exe -c "import hashlib, pathlib; files=['prompts/一致性核查正式版V6.yml','app/services/qc_audit_catalog.json','app/timeliness/scanner.py','app/services/scheduler_audit_runner.py','app/services/source_field_contract.py','app/services/scheduler_run_modes.py','app/routers/mobile_timeliness.py','prearchive_service/rules/example_rules.json']; [print(f'{f:<52} {hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()[:16]}') for f in files]"
```

| 受保护文件 | 基线 SHA-256（前 16 位） |
| :--- | :--- |
| `prompts/一致性核查正式版V6.yml` | `ee4cdccd75f87fa3` |
| `app/services/qc_audit_catalog.json` | `10e7767f46e08866` |
| `app/timeliness/scanner.py` | `40331842b9c83892` |
| `app/services/scheduler_audit_runner.py` | `10598a30be6e1597` |
| `app/services/source_field_contract.py` | `f9f0dff6b4ade7d3` |
| `app/services/scheduler_run_modes.py` | `e249b3177bb57e3e` |
| `app/routers/mobile_timeliness.py` | `bc4ba96332f96023` |
| `prearchive_service/rules/example_rules.json` | `5634512d8f985ffc` |

---

## 三、Windows PowerShell 与生产只读查询防踩坑铁律（必抄模板）

1. **本地 Python 固定路径**：始终使用 `.venv\Scripts\python.exe`（Python 3.11），不要用系统全局 `python`。
2. **PowerShell 5.1 语法**：不要在命令行拼接 `&&`（旧版 PowerShell 会报解析错）；每条命令单独一行，或使用 `;`。运行 `pytest` 时写**完整文件路径**（PowerShell 不展开 `*.py` 通配符）。
3. **向生产 `10.10.8.84` 容器运行只读 Python 脚本的唯一标准写法（防引号/BOM/CRLF 报错）**：
   - **禁止**写复杂的 `ssh med-audit-prod "docker exec ... python -c '...'"`（Windows 下引号、中文、`<` 和 `\r\n` 极易报错）；
   - **唯一推荐方式**：先将只读脚本保存为本地 UTF-8 文件（如 `review/066-qa-wp01/scripts/check_xxx.py`），再用下面两行标准命令通过管道执行（**绝不在生产服务器落盘任何临时文件**）：
     ```powershell
     Get-Content "review\066-qa-wp01\scripts\check_xxx.py" -Raw -Encoding UTF8 | ssh med-audit-prod "sed '1s/^\xef\xbb\xbf//' | tr -d '\r' | docker exec -i -e PYTHONPATH=/app -w /app med-audit python -"
     ```
4. **Oracle CLOB 防 `ORA-06502` 铁律**：
   - 切勿对含大量中文的 CLOB 列调用 `DBMS_LOB.SUBSTR(clob_col, 4000, 1)`（Oracle UTF-8 4000 字符会超过 VARCHAR2 的 4000 字节上限而报 `ORA-06502`）！
   - 列表/聚合查询时只查非 CLOB 标量列；抽样详情读取单批 ≤ 60 行时直接 `SELECT MR_TEXT, AI_RESULT` 并在 Python 中 `val.read() if hasattr(val, "read") else (val or "")`！
5. **Oracle 布尔与空串方言**：禁 `FETCH FIRST`（用 `SELECT * FROM (...) WHERE ROWNUM <= N`）；禁 `col != ''`（Oracle 视 `''` 为 `NULL`，用 `col IS NOT NULL`）。

---

## 四、生产 Oracle 与 Vastbase 真实表名/列名速查（禁止凭记忆瞎猜列名）

### 1. 应用库 Oracle（`10.10.8.216`，容器内直接 `from app.database import engine` 只读查询）

| 表名 | 真实核心列名（已实证，零 `ORA-00904`） | 注意事项 |
| :--- | :--- | :--- |
| **`MED_PUSH_LOG`** | `ID`, `PUSH_TIME`, `TRIGGER_TYPE`, `QUERY_DATE`, `PATIENT_ID`, `PATIENT_NAME`, `ADMISSION_NO`, `VISIT_NUMBER`, `AUDIT_TYPE_CODE`, `DEPT`, `DISCHARGE_DEPT`, `STATUS`, `AUDIT_RUN_MODE`, `SUPERSEDED_BY`, `SKIP_REASON`, `INCONSISTENCY`, `SEVERITY`, `ALERT_LEVEL`, `ELAPSED_MS`, `PARSE_STATUS`, `CONTRACT_VALID`, `AI_VERSION`, `ERROR_MSG`, `PARSE_ERROR`, `CONTRACT_ERRORS`, `MR_TEXT`, `AI_RESULT`, `RESPONSE_JSON` | 有效业务结果必须加 `SUPERSEDED_BY IS NULL AND (CONTRACT_VALID IS NULL OR CONTRACT_VALID = 1)`；大查询严禁读 4 个 CLOB；**无 `CREATED_AT` 列（用 `PUSH_TIME`）**、**无 `RISK_LEVEL` 列（用 `SEVERITY`）** |
| **`MED_AUDIT_DIMENSION_RESULT`** | `ID`, `PUSH_LOG_ID`, `DIMENSION_CODE`, `DIMENSION`, `STATUS`, `SEVERITY`, `CONFIDENCE`, `ALERT_LEVEL`, `CLOSURE_HOURS`, `PUSH_STRATEGY`, `OUTCOME_BUCKET`, `MEDICAL_CONTENT`, `NURSING_CONTENT`, `EXPLANATION`, `ISSUE_SUMMARY`, `RECOMMENDATION`, `MEDICAL_EVIDENCE_JSON`, `NURSING_EVIDENCE_JSON`, `EXTRA_JSON` | 通过 `PUSH_LOG_ID = MED_PUSH_LOG.ID` 关联 |
| **`MED_AUDIT_CONCLUSION`** | `ID`, `PUSH_LOG_ID`, `HAS_INCONSISTENCY`, `SEVERITY`, `RISK_SCORE`, `ALERT_LEVEL`, `OVERALL_CONCLUSION`, `OVERALL_QC_SUMMARY`, `FOCUS_ITEMS`, `EXTRA_JSON` | 每条 `PushLog` 至多 1 行 |
| **`MED_SCHEDULER_HISTORY`** | `ID`, `RUN_TIME`, `TRIGGER_TYPE`, `QUERY_DATE`, `AUDIT_TYPE_CODE`, `AUDIT_RUN_MODE`, `STATUS`, `TOTAL_RECORDS`, `SUCCESS_COUNT`, `FAILED_COUNT`, `DURATION_SECONDS`, `ERROR_CODE`, `ERROR_MSG` | **无 `SUMMARY` 列** |
| **`MED_QC_RECORD_ALERT_LOG`** | 查 `USER_TAB_COLUMNS` 或 `from app.models import QCRecordAlertLog` | 核查第 7 类企微外发必须为 `0` |
| **`MED_NOTIFY_LOG`** | `ID`, `NOTIFY_TIME`, `CHANNEL_TYPE`, `TARGET`, `PATIENT_ID`, `STATUS`, `CONTENT_SUMMARY`, `ERROR_MSG` | — |
| **`MED_TL_EVENT`** | `ID`, `EVENT_UID`, `RULE_CODE`, `RULE_VERSION_ID`, `PATIENT_ID`, `VISIT_ID`, `DEPT_CODE`, `RESPONSIBLE_DOCTOR_ID`, `T0`, `DEADLINE`, `STATUS`, `MATCHED_FILE_UNIQUE_ID`, `COMPLETED_AT`, `OVERDUE_MINUTES`, `LAST_SCAN_AT`, `UPDATED_AT`, `SOURCE_REF_JSON` | **无 `LOCK_STATUS` 列**；冻结标志在 `SOURCE_REF_JSON` 的 `patient_discharged=true` |
| **`MED_TL_EVENT_HISTORY`** | `ID`, `EVENT_ID`, `FROM_STATUS`, `TO_STATUS`, `SCAN_RUN_ID`, `CREATED_AT`, `REASON` | S3-A 收口原因固定为 `reconciled_after_discharge_window` |
| **`MED_TL_SCAN_RUN`** | `ID`, `STARTED_AT`, `FINISHED_AT`, `STATUS`, `PATIENTS_SCANNED`, `EVENTS_CREATED`, `EVENTS_UPDATED`, `ERROR_TEXT` | 耗时按 `(FINISHED_AT - STARTED_AT) * 86400` 秒计算 |
| **`MED_TL_APPROVAL`** | `ID`, `PATIENT_ID`, `VISIT_ID`, `MONITOR_CODE`, `DEPT_CODE`, `FLAG`, `PENALTY_AMOUNT`, `EXEMPTED` 等（通过 ORM `TLApproval` 读取最稳） | 锁定/解锁记录唯一权威表 |
| **`MED_TL_ACTION_LOG`** | `ID`, `EVENT_ID`, `ACTION_TYPE`, `"MODE"`, `TARGET`, `OPERATOR`, `CREATED_AT` | Oracle `MODE` 为保留字须加双引号 |
| **`MED_PREARCHIVE_RUN`** | `ID`, `RUN_REVISION`, `PATIENT_ID`, `VISIT_NUMBER`, `DEPT_CODE`, `DEPT_NAME`, `STATUS`, `STARTED_AT`, `FINISHED_AT`, `RESULT_ID` | S3-B 清理后 `STATUS='running'` 应为 `0` |
| **`MED_PREARCHIVE_ISSUE`** | `ID`, `ISSUE_KEY`, `PATIENT_ID`, `VISIT_NUMBER`, `DEPT_CODE`, `FID`, `RULE_ID`, `SEVERITY`, `STATUS`, `FIRST_SEEN_AT`, `LAST_SEEN_AT`, `MESSAGE`, `DOCUMENT_REFS_JSON` | — |
| **`MED_PREARCHIVE_RULE_EVAL`** | `ID`, `RUN_ID`, `RULE_ID`, `STATUS`, `EXCLUSION_REASON`, `REASON_CODE`, `OBSERVED_AT`, `EVIDENCE_JSON` | 五态：`pass`/`fail`/`unknown`/`not_applicable`/`pending` |
| **`MED_PREARCHIVE_OUTBOX`** / **`MED_PREARCHIVE_DELIVERY_LOG`** | `COUNT(*)` | 零外发红线：两表均应保持 `0` |

### 2. EMR 库 Vastbase（`10.10.8.177`，容器内直接复用 `from app.timeliness import jhemr_reader`）
- `jhemr_reader.list_visit_discharges(pairs)` → 查 `jhemr.pat_visit` 出院时间（已自动 `readonly=True` + 小写列名）；
- `jhemr_reader.list_files(pairs)` → 查 `jhemr.jhmr_file_index` 全部文书（`file_unique_id`, `mr_class`, `topic`, `file_flag`, `first_mr_sign_date_time`, `last_modify_date_time`）。
- **切勿自己手拼密码连 177**，直接复用容器内已配置好的只读模块 `jhemr_reader` 与 `app.oracle_client`！

---

## 五、统一缺陷分级标准与脱敏函数模板

### 缺陷严重等级定义（全 4 包统一口径）
- **`P0（阻断级）`**：系统崩溃/白屏/500、写闸门失守/影子模式真实外发、权限严重越权（只读角色写入成功/跨科泄漏）、大面积数据丢包或跨文书误结案、严重 AI 无中生有高危幻觉。
- **`P1（严重级）`**：核心业务口径偏差、单类 AI 质控精确率 < 80% 或中危仍被系统性吞掉、高频误报模式（如溶媒/停嘱/日间手术未豁免导致误报占比 > 15%）、核心交互失效（按钮无响应/锚点不跳转/导出报错）。
- **`P2（一般级）`**：局部 UI 轻微折行/英文残留/空态文案不友好、偶发超时或非关键边界异常。
- **`P3（建议级）`**：提示词微调、体验优化或下阶段新质控类型建议。

### 通用脱敏函数（所有抽样脚本必须内置，严禁绕过）
```python
import hashlib, re

def pid_fp(patient_id: str, visit_number: str = "") -> str:
    return "P-" + hashlib.sha256(f"{patient_id}:{visit_number}".encode("utf-8")).hexdigest()[:8]

def scrub_phi(text: str, patient_name: str = "", admission_no: str = "", patient_id: str = "") -> str:
    s = str(text or "")
    for val, tag in ((patient_name, "<姓名>"), (admission_no, "<住院号>"), (patient_id, "<患者ID>")):
        v = str(val or "").strip()
        if len(v) >= 2:
            s = s.replace(v, tag)
    s = re.sub(r"(患者姓名|姓名|病人姓名)[：:\s]*[\u4e00-\u9fa5]{2,4}", r"\1:<姓名>", s)
    s = re.sub(r"(住院号|病案号|门诊号|患者ID|ID)[：:\s]*[A-Za-z0-9_-]{4,}", r"\1:<ID>", s)
    s = re.sub(r"1[3-9]\d{9}", "<手机号>", s)
    s = re.sub(r"\b\d{15,18}[0-9Xx]?\b", "<证件号>", s)
    s = re.sub(r"\d{6,}", "<ID>", s)
    return s
```

---

## 六、统一回执格式要求（主控 AI 机械验收依据）

每个工作包完成后，必须在 `review/066-qa-wpNN/` 产出 **3 个固定文件**：
1. **`RECEIPT.md`**（总回执，必须包含：① 元数据表：执行 AI 工具/模型/开始与结束时间/实际耗时；② 放行结论：`PASS` / `PASS WITH MINOR ISSUES` / `FAIL`；③ 核心 KPI 实测表；④ 缺陷分级台账表 `缺陷ID | 等级 | 模块/类型 | 复现ID/步骤 | 现象与依据 | 修复建议`；⑤ 供主控合并进 `01_统一修改记录.md` 的建议摘要 1 行）
2. **专项明细表**（WP01=`SAMPLES_60_TABLE.md`、WP02=`SHADOW_SAMPLES_55_TABLE.md`、WP03=`PC_FEATURE_CHECKLIST_22PAGES.md`、WP04=`MOBILE_AND_SECURITY_MATRIX.md`）
3. **`EXEC_LOG.md`**（含 W0 与 W4 受保护文件 SHA-256 两次比对原文、每步执行命令与退出码、最终 `git status --short` 确认零源码污染、阻塞说明）
