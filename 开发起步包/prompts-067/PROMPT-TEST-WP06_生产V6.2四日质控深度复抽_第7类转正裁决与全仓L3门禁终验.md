# PROMPT-TEST-WP06 · 生产 V6.2 四日质控深度复抽（110 例）、第 7 类转正裁决与全仓 L3 门禁终验（预计 2~2.5 小时）

> **开工前置**：先完整阅读 `AGENTS.md` 与 `开发起步包/prompts-067/PROMPT-00_通用测试红线_环境基线与回执规范_必读.md`。  
> **最高生产安全红线（违反任一条立即作废）**：
> 1. **100% 严格只读**：对 `10.10.8.84`（`ssh med-audit-prod`）、`10.10.8.216`（Oracle）、`10.10.8.177`（Vastbase）**只允许 `SELECT` / `docker ps` / `docker logs`**；严禁任何写操作、重启、修改 `config.json`、触发推送、调用 `app.main` 或 `init_db()`！
> 2. **绝不在生产服务器落盘脚本**：全部只读 Python 脚本放本地 `review/067-test-wp06/tmp_scripts/`，通过 `PROMPT-00` §3.1 管道送入 `med-audit` 容器标准输入执行。
> 3. **零 PHI / 零密钥落盘**：所有 110 例样本表、摘要与原文对照摘录必须经过内置脱敏函数 `pid_fp()` + `scrub_phi()`，严禁出现真实患者姓名、住院号、6 位及以上原始患者 ID、手机号、证件号、API Key 或口令！
> 4. **零改业务源码、零 Git 写操作**。
>
> **固定回执落位（必须精确匹配）**：
> - `review/067-test-wp06/RECEIPT.md`（总评 + **第 7 类医嘱质控转正裁决书** + 生产隐患报告 + L3 全绿证据）
> - `review/067-test-wp06/PROD_SAMPLES_110_TABLE.md`（110 例逐例脱敏临床核查明细表）
> - `review/067-test-wp06/EXEC_LOG.md`

---

## 一、本包测试目标与 110 例深度复抽配额（合计 2~2.5 小时）

| 阶段 | 任务内容 | 样本配额 | 建议耗时 |
| :---: | :--- | :---: | :---: |
| **W0** | 基线冻结（10 文件 SHA-256 + `git status`）与生产容器/安全闸门只读初检 | — | 10 分钟 |
| **W1** | **第 7 类医嘱质控（`orders_vs_progress_nursing`）V6.2 深度复抽**（`2026-11-28 ~ 2026-12-01`）：全量/分层核查 `medium/yellow`、被 `formal_high_gate_v4` 拦截的候选高危及随机 `low/blue` 阴性样本，逐例对照脱敏 `MR_TEXT` 医嘱与病程原文评判真阳性/假阳性/漏报，**输出量化精确率与明确转正裁决建议** | **30 例** | 40 分钟 |
| **W2** | **现役 6 类 AI 质控 V6.2 深度复抽**（`2026-11-28 ~ 2026-12-01`）：每类 10 例（优先覆盖 `high` / `medium` / `low` 及全部 6 例 `admission` 回退异常样本），对照脱敏 `MR_TEXT` 核验临床准确性、双栏证据展示完整性、`jyjc` TPPA/传染病召回与低噪率 | **60 例**（6×10） | 45 分钟 |
| **W3** | **预检 `066R2` 20 例跨 `177` Vastbase 原文核验**（`2026-11-27 14:15 ~ 2026-12-01`）：抽查 `R-TIME-FIRST-WARD-ROUND-48H`（`pass` 6 / `time_limit` 6 / `doc_not_found` 4）+ `日间手术` 豁免 4 例，逐例对比 `177` `jhmr_file_index` 真实文书时间与标题 | **20 例** | 20 分钟 |
| **W4** | **生产双隐患只读取证**：① 时效扫描 `reconcile_stale_active_events` 队头 200 条孤儿记录分布画像（按科室/规则/创建时间/177 状态脱敏统计）；② Oracle `JHEMR` 表空间 & `MED_PUSH_LOG` 4 大 CLOB 近 30 日日增速率评估 | 聚合统计 | 15 分钟 |
| **W5** | **本地全仓 L3 正式门禁终验**（`run_gates_20260906.py --full --anchor-file` + Dify 校验 + 文档校验）+ 清理与三件套交卷 | 全仓 | 25 分钟 |

---

## 二、生产只读表结构与脱敏模板（严禁凭记忆猜列名）

- **标准远端只读执行管道（PowerShell 5.1 唯一推荐命令）**：
  ```powershell
  Get-Content "review\067-test-wp06\tmp_scripts\<script>.py" -Raw -Encoding UTF8 | ssh med-audit-prod "sed '1s/^\xef\xbb\xbf//' | tr -d '\r' | docker exec -i -e PYTHONPATH=/app -w /app med-audit python -"
  ```
- **核心表与列名锚点**（均已实证，零 `ORA-00904`）：
  - `MED_PUSH_LOG`：有效结果过滤必须加 `SUPERSEDED_BY IS NULL AND (CONTRACT_VALID IS NULL OR CONTRACT_VALID = 1)`；列名含 `ID, PUSH_TIME, AUDIT_TYPE_CODE, DEPT, DISCHARGE_DEPT, STATUS, SEVERITY, ALERT_LEVEL, ELAPSED_MS, PARSE_STATUS, CONTRACT_VALID, SKIP_REASON, MR_TEXT, AI_RESULT, RESPONSE_JSON`（**无 `CREATED_AT`、无 `RISK_LEVEL`**）。
  - `MED_AUDIT_DIMENSION_RESULT`：`PUSH_LOG_ID, DIMENSION_CODE, DIMENSION, STATUS, SEVERITY, ALERT_LEVEL, ISSUE_SUMMARY, EXPLANATION, MEDICAL_CONTENT, NURSING_CONTENT, MEDICAL_EVIDENCE_JSON, NURSING_EVIDENCE_JSON, EXTRA_JSON`。
  - `MED_TL_EVENT`：`ID, RULE_CODE, PATIENT_ID, VISIT_ID, DEPT_CODE, T0, DEADLINE, STATUS, OVERDUE_MINUTES, SOURCE_REF_JSON`（**无 `LOCK_STATUS`**）。
  - `MED_TL_SCAN_RUN`：`ID, STARTED_AT, FINISHED_AT, STATUS, PATIENTS_SCANNED, EVENTS_CREATED, EVENTS_UPDATED, ERROR_TEXT`。
  - `MED_PREARCHIVE_RUN` / `MED_PREARCHIVE_RULE_EVAL`：`RUN_ID, RULE_ID, STATUS, EXCLUSION_REASON, REASON_CODE, EVIDENCE_JSON`；`MED_PREARCHIVE_OUTBOX` / `MED_PREARCHIVE_DELIVERY_LOG` 核查必须为 `0`。
  - **177 Vastbase 只读复核**：容器内直接复用 `from app.timeliness import jhemr_reader`（`list_visit_discharges(pairs)`、`list_files(pairs)`），**严禁自己手拼密码**。
- **内置脱敏函数（每个落盘抽样脚本必须原样引入并调用）**：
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
      s = re.sub(r"(?<![A-Za-z0-9_-])\d{6,}(?![A-Za-z0-9_-])", "<ID>", s)
      return s
  ```
- **Oracle CLOB 防 `ORA-06502` 铁律**：抽样时先按主键 ID 筛出 ≤ 30 条 ID，再 `SELECT ID, MR_TEXT, AI_RESULT ... WHERE ID IN (...)` 在 Python 侧调用 `val.read() if hasattr(val, "read") else (val or "")` 后立即 `scrub_phi()`，**严禁在 SQL 里对中文大 CLOB 用 `DBMS_LOB.SUBSTR(..., 4000, 1)`**！

---

## 三、分阶段防呆执行步骤（W0 → W5，严格按序执行）

### W0 · 基线冻结与生产安全闸门只读巡检（10 分钟）
1. 创建目录 `review/067-test-wp06/tmp_scripts/` 与 `review/067-test-wp06/samples/`。
2. 运行 `PROMPT-00` §二 10 文件 SHA-256 核验 + `git status --short`，完整贴入 `EXEC_LOG.md`。
3. 只读检查生产容器与安全闸门：
   - 运行 `ssh med-audit-prod "docker ps --format '{{.Names}}\t{{.Image}}\t{{.Status}}' && df -h /"`；
   - 写只读脚本 `w0_prod_gates_ro.py` 检查：
     - `timeliness.jhemr_write.enabled`、`insert_monitor_enabled`、`notify_mode`、`orders` 的 `alert_policy`；
     - `MED_PREARCHIVE_OUTBOX`、`MED_PREARCHIVE_DELIVERY_LOG` 行数；
     - `MED_QC_RECORD_ALERT_LOG` 中 `orders_vs_progress_nursing` 自 `2026-11-28` 以来条数（必须为 `0`）；
     - 近 4 日（`2026-11-28` 至当前）7 类 `MED_PUSH_LOG` 汇总（总量、成功/失败/超时/`parse_failed`/`contract_valid=0`/均耗/P95/最大耗时/`high`/`medium`/`low` 分布）。

### W1 · 第 7 类医嘱质控（`orders_vs_progress_nursing`）30 例深度复抽与转正裁决（40 分钟）
1. 编写只读抽样脚本 `review/067-test-wp06/tmp_scripts/w1_sample_orders_30.py`，从 `2026-11-28 00:00:00` 至今有效 `orders_vs_progress_nursing` 记录中分层抽取 **30 例脱敏样本** 保存至 `review/067-test-wp06/samples/orders_30_redacted.json`（每例仅保留 `push_log_id`、`pid_fp`、脱敏科室、`severity`、`alert_level`、工作流 `_meta` 与 `high_gate_blocks`、各维度 `dimension/severity/issue_summary/evidence_a/evidence_b`、以及与命中维度相关的脱敏 `MR_TEXT` 医嘱与病程片段 ≤ 1,500 字）：
   - **层 A（18 例）**：`severity='medium'` / `alert_level='yellow'` 样本（优先包含被 `high_risk_semantic_shadow` 降级或含 `[已停嘱]` 的典型案例，如 `275949`/`275902` 及不同科室分层抽样）；
   - **层 B（6 例）**：`formal_high_gate_v4` 在 `_meta` 中触发 `blocked_high` 拦截的样本（核验门控拦截是否为正确反幻觉，有无误杀真正高危）；
   - **层 C（6 例）**：随机 `low/blue`（无缺陷）样本（反向抽查是否存在明显临床漏报，如抗凝/高危电解质/胰岛素真实漏记）。
2. **逐例人工级深度对照裁决（30/30，禁止跳过或笼统汇总）**：
   - 对全部 30 例逐例阅读脱敏 `MR_TEXT` 原文对照 AI 判定，在 `PROD_SAMPLES_110_TABLE.md` 中逐行填写：
     - `样本号`、`push_log_id`、`pid_fp`、科室、分层、系统级别、维度、**原文事实摘要（脱敏）**、**证据真实性（真实/失真/幻觉）**、**临床判定（真阳性 TP / 边界可接受 / 假阳性 FP / 真阴性 TN / 假阴性 FN）**、**定级合理性**、**根因标签**（如 `已停嘱一致误提` / `时间窗先于医嘱` / `证据无中生有` / `溶媒/辅助药噪音` / `精准命中`）。
3. **计算并输出第 7 类转正裁决指标（写入 `RECEIPT.md` 专章）**：
   - 阳性精确率 `TP / (TP + FP)`、`medium` 有效临床价值率、`high` 幻觉穿透率（应为 `0%`）、反幻觉拦截准确率、阴性漏报率；
   - 给出**明确三选一转正建议**及理由：`继续维持影子并先打 V6.2.1 小补丁（如 [已停嘱] 过滤）` / `可进入 1~2 科室试点开启企微告警` / `可直接全院转正`。

### W2 · 其余 6 类成熟 AI 质控 V6.2 60 例深度复抽（45 分钟）
1. 编写只读抽样脚本 `review/067-test-wp06/tmp_scripts/w2_sample_six_types_60.py`，对以下 6 类自 `2026-11-28` 至今的有效结果**每类抽 10 例 = 60 例**，保存脱敏 JSON 至 `review/067-test-wp06/samples/six_types_60_redacted.json`：
   - `admission_vs_first_progress`（10 例：须纳入全部 `parse_status`/截断回退样本最多 4 例 + `high/medium/low` 分层 6 例）；
   - `discharge_vs_frontpage`（10 例：`high` 3 + `medium` 4 + `low` 3，核查 0 超时且跨维度不重复、双栏证据非空）；
   - `surgery_chain`（10 例：`high` 3 + `medium` 4 + `low` 3）；
   - `progress_vs_nursing`（10 例：`high` 3 + `medium` 4 + `low` 3，核查低噪与真实不一致）；
   - `jyjc_vs_bcnursing`（10 例：优先抽含 TPPA/乙肝/丙肝/HIV/危急值/血钾/肌酐异常的高中低危样本，核验关键传染病/危急值漏记召回率与轻度波动噪音率）；
   - `syssvsscbc`（10 例：`high` 3 + `medium` 4 + `low` 3）。
2. **双栏证据非空全量核验**：同时跑一条 SQL 统计近 4 日 6 类有效维度中「`MEDICAL_EVIDENCE_JSON` 虽空但经 `066R` `extra_json` 恢复后可见证据」的覆盖率，核实 6 类 UI 详情不再出现大面积空白证据栏。
3. **逐例 60/60 临床对照打分**：写入 `PROD_SAMPLES_110_TABLE.md`，并按类型汇总每类精确率、证据真实率、高危误报率与典型误报模式。

### W3 · 预检 `066R2` 20 例跨 `177` Vastbase 原文核验（20 分钟）
1. 编写只读脚本 `review/067-test-wp06/tmp_scripts/w3_sample_prearchive_20.py`（通过管道在 `med-audit` 容器内只读查 Oracle `MED_PREARCHIVE_RUN`/`MED_PREARCHIVE_RULE_EVAL` 并调用 `jhemr_reader.list_files` + `list_visit_discharges` 核对 `177` Vastbase）：
   - 时间范围：`2026-11-27 14:15:00` 至今（`066R2` 上线后）；
   - 抽取 **20 例**：
     - `R-TIME-FIRST-WARD-ROUND-48H`：`pass`（`within_limit`）6 例 + `fail`（`time_limit`）6 例 + `doc_not_found` 4 例；
     - `日间手术` 自动豁免（`not_applicable` / `excluded`）：4 例；
   - 对每例打印脱敏 `pid_fp`、`run_id`、预检判定状态、`matched_doc`/`reason_code`，并与 `177` 真实 `jhmr_file_index` 全部文书标题 + 签名时间 + 入出院时间逐一交叉验证！
2. 全部 20 例写入 `PROD_SAMPLES_110_TABLE.md` 第 3 部分，重点回答：48h 查房剩余的 `doc_not_found` 到底是真缺查房文书，还是仍存在漏配的模板变体名称？

### W4 · 生产双隐患只读画像取证（15 分钟）
编写只读脚本 `review/067-test-wp06/tmp_scripts/w4_prod_risks_profile_ro.py`（纯聚合/脱敏，禁落盘 PHI）：
1. **时效扫描 200 条队头孤儿记录画像**：
   - 按 `scanner.py:1166-1214` 相同的排序（最早 `deadline` 前 200 条非在院活跃 `MED_TL_EVENT`）只读查出它们的特征分布：规则编码分布、最早/最晚 `T0`/`DEADLINE` 年月分布、科室分布（Top 10）、在 `177` `pat_visit` 中“完全无记录” vs “`discharge_date_time IS NULL`” vs “已出院”的占比，以及全表排在 200 名之后的真实已出院待收口事件总数！
   - 统计近 4 日 `MED_TL_SCAN_RUN` 平均/P95/最大扫描耗时与 `OVERDUE` 每日净增量。
2. **Oracle `JHEMR` 表空间与 `MED_PUSH_LOG` 容量增长评估**：
   - 查询 `DBA_DATA_FILES` / `USER_SEGMENTS`（若权限允许）中各表空间已用/最大上限、`MED_PUSH_LOG` 及 4 个 CLOB 段占用 GB 数、近 30 天每日新增 `MED_PUSH_LOG` 行数，推算触及 `30 GB` 上限的剩余天数并给出安全留存/扩容建议。

### W5 · 全仓 L3 正式门禁终验与三件套交卷（25 分钟）
1. 确认无 Demo 端口残留：`clean_demo_ports_20260906.py`。
2. 依次运行全仓 L3 正式门禁与合规检查，并将完整摘要贴入 `EXEC_LOG.md`：
   ```powershell
   .venv\Scripts\python.exe scripts/check_documentation_20261002.py
   .venv\Scripts\python.exe scripts/dify/verify_consistency_workflow.py
   .venv\Scripts\python.exe scripts/run_gates_20260906.py --full --anchor-file docs/reference/gate_anchors.json
   ```
   （如任何存量失败项触发，严格按 3-Strike 规则如实记录退出码与失败明细，绝不改动业务或测试代码凑绿！）
3. 复查 10 文件 SHA-256（10/10 一致）、`git status --short`（零源码改动）、对 `review/067-test-wp06/` 全部 `.md` 与 `.json` 运行脱敏/密钥正则自检（**0 命中**，且严禁把未脱敏中间文本留在磁盘）。
4. 补齐并核对固定三件套回执：`review/067-test-wp06/{RECEIPT.md, PROD_SAMPLES_110_TABLE.md, EXEC_LOG.md}`。
