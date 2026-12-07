# PROMPT-QA-WP01 · AI 内涵质控 6 类 V6.1 准确性深度抽查与 5 节点首跑体检（约 1.5 小时）

> **所属总计划**：`docs/ACTIVE/066_FULL_SYSTEM_QA_AND_DATA_ACCURACY_AUDIT_PLAN_20261126.md`  
> **前置必读**：开工前必须先通读 `AGENTS.md` 与 `开发起步包/prompts-066/PROMPT-00_QA通用事实基线_只读与脱敏红线_必读.md`。  
> **推荐启动时间**：**2026-11-26 `12:50` 之后**（待今日 `09:00` 日间 5 类与 `11:44` 出院 6 类首轮 5 节点 Dify V6.1 跑批全部结束后执行；若提前执行，则在 `EXEC_LOG.md` 注明实测时间窗口）。  
> **严格红线**：**只测试与只读抽查，严禁修改任何业务代码/配置/YAML，严禁写生产库，严禁触发生产 Dify 推送，严禁 Git 写操作，严禁输出患者姓名/住院号/6 位以上原始 ID！**  
> **唯一允许写入目录**：`review/066-qa-wp01/`。

---

## 一、本包测试目标与时间分配（合计 ~90 分钟）

| 阶段 | 任务 | 建议耗时 |
| :---: | :--- | :---: |
| **W0** | 建目录、查受保护文件 SHA-256 基线、记录 `git status --short` | 5 分钟 |
| **W1** | 5 节点 Dify V6.1 首跑运行态体检（调度耗时、5 节点负载均衡、`invalid_combo`/180s 超时/`parse_failed`/`app.notifier` 报错对比旧基线、中危检出率恢复核验） | 15 分钟 |
| **W2** | 分层抽取 6 类现役 AI 质控共 **60 例脱敏真实病历**（每类 10 例：高危最多 3 例 + 中危 4 例 + 低危/通过 3 例） | 10 分钟 |
| **W3** | **逐例深度核查全部 60 例**：对照脱敏后的 `MR_TEXT` 病历原文与 AI 输出的维度/证据/结论，逐条打分（证据真实性、临床判定准确性、定级合理性、人话可读性、双栏标签）并归类误报/漏报根因 | 45 分钟 |
| **W4** | 汇总统计指标、产出固定三件套回执、复核受保护文件 SHA-256 与零 PHI 扫描 | 15 分钟 |

---

## 二、分步防呆执行指令（严格按序执行，不要跳步）

### 步骤 W0：现场保护与基线锚定（5 分钟）

1. 在本地创建目录 `review\066-qa-wp01\scripts`（不要在项目根目录或 `scripts/` 下建临时脚本）。
2. 执行下方两条只读命令，并将完整输出粘贴到 `review/066-qa-wp01/EXEC_LOG.md` 的「W0 开工基线」节：
   ```powershell
   git status --short > review\066-qa-wp01\git_status_before.txt
   .venv\Scripts\python.exe -c "import hashlib, pathlib; files=['prompts/一致性核查正式版V6.yml','app/services/qc_audit_catalog.json','app/timeliness/scanner.py','app/services/scheduler_audit_runner.py','app/services/source_field_contract.py','app/services/scheduler_run_modes.py','app/routers/mobile_timeliness.py','prearchive_service/rules/example_rules.json']; [print(f'{f:<52} {hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()[:16]}') for f in files]"
   ```
3. 核对 8 个 SHA-256 与 `PROMPT-00` §二 一致。若不一致，停止并记录差异，严禁自行恢复或修改。

---

### 步骤 W1：5 节点 Dify V6.1 首跑运行态全量体检（15 分钟，纯只读）

1. 将下方完整 Python 只读脚本原样保存为 `review/066-qa-wp01/scripts/w1_v6_health_ro.py`：

```python
import json
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from sqlalchemy import text
from app.database import engine

def sanitize(s: str, limit: int = 140) -> str:
    s = str(s or "").replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\d{6,}", "<ID>", s)
    s = re.sub(r"(患者姓名|姓名)[：:\s]*[\u4e00-\u9fa5]{2,4}", r"\1:<姓名>", s)
    return s[:limit]

def main():
    now = datetime.now()
    since_24h = now - timedelta(hours=24)
    print("CHECK_TIME:", now.isoformat(timespec="seconds"))

    with engine.connect() as conn:
        print("\n=== 1. RECENT SCHEDULER RUNS (LAST 20) ===")
        rows = conn.execute(text("""
            SELECT * FROM (
                SELECT TO_CHAR(RUN_TIME, 'YYYY-MM-DD HH24:MI'), AUDIT_RUN_MODE, AUDIT_TYPE_CODE,
                       STATUS, TOTAL_RECORDS, SUCCESS_COUNT, FAILED_COUNT, DURATION_SECONDS, ERROR_CODE
                FROM MED_SCHEDULER_HISTORY
                ORDER BY RUN_TIME DESC
            ) WHERE ROWNUM <= 20
        """)).fetchall()
        for r in rows:
            print(f"  {r[0]} mode={r[1]:<15} type={r[2]:<28} st={r[3]:<9} tot={r[4]:<4} ok={r[5]:<4} fail={r[6]:<3} dur={r[7]}s err={r[8]}")

        print("\n=== 2. LAST 24H MED_PUSH_LOG BY TYPE / STATUS / CONTRACT_VALID / LATENCY ===")
        rows = conn.execute(text("""
            SELECT NVL(AUDIT_TYPE_CODE,'<NULL>'), NVL(STATUS,'<NULL>'), NVL(PARSE_STATUS,'<NULL>'),
                   NVL(TO_CHAR(CONTRACT_VALID),'NULL'), COUNT(*),
                   ROUND(AVG(NVL(ELAPSED_MS,0)),0), MAX(NVL(ELAPSED_MS,0))
            FROM MED_PUSH_LOG
            WHERE PUSH_TIME >= :since
            GROUP BY AUDIT_TYPE_CODE, STATUS, PARSE_STATUS, CONTRACT_VALID
            ORDER BY 1, 2, 3, 4
        """), {"since": since_24h}).fetchall()
        for r in rows:
            print(f"  type={r[0]:<28} st={r[1]:<12} ps={r[2]:<9} cv={r[3]:<4} cnt={r[4]:<4} avg_ms={r[5]} max_ms={r[6]}")

        print("\n=== 3. LAST 24H CURRENT VALID SEVERITY / ALERT_LEVEL DISTRIBUTION ===")
        rows = conn.execute(text("""
            SELECT NVL(AUDIT_TYPE_CODE,'<NULL>'), NVL(SEVERITY,'<EMPTY>'), NVL(ALERT_LEVEL,'<EMPTY>'), COUNT(*)
            FROM MED_PUSH_LOG
            WHERE PUSH_TIME >= :since AND STATUS='success' AND SUPERSEDED_BY IS NULL
              AND (CONTRACT_VALID IS NULL OR CONTRACT_VALID=1)
            GROUP BY AUDIT_TYPE_CODE, SEVERITY, ALERT_LEVEL
            ORDER BY 1, 2, 3
        """), {"since": since_24h}).fetchall()
        for r in rows:
            print(f"  type={r[0]:<28} sev={r[1]:<8} alert={r[2]:<8} cnt={r[3]}")

        print("\n=== 4. LAST 24H SKIP REASONS & FAILED/PARSE_FAILED ERRORS ===")
        skips = conn.execute(text("""
            SELECT NVL(AUDIT_TYPE_CODE,'<NULL>'), NVL(SKIP_REASON,'<EMPTY>'), COUNT(*)
            FROM MED_PUSH_LOG WHERE PUSH_TIME >= :since AND STATUS='skipped'
            GROUP BY AUDIT_TYPE_CODE, SKIP_REASON ORDER BY COUNT(*) DESC
        """), {"since": since_24h}).fetchall()
        for r in skips:
            print(f"  SKIP type={r[0]:<28} reason={r[1]:<32} cnt={r[2]}")

        errs = conn.execute(text("""
            SELECT AUDIT_TYPE_CODE, STATUS, PARSE_STATUS, CONTRACT_VALID,
                   DBMS_LOB.SUBSTR(ERROR_MSG, 150, 1), DBMS_LOB.SUBSTR(CONTRACT_ERRORS, 150, 1)
            FROM MED_PUSH_LOG
            WHERE PUSH_TIME >= :since AND (STATUS IN ('failed','parse_failed') OR CONTRACT_VALID=0)
        """), {"since": since_24h}).fetchall()
        ec = Counter(f"type={r[0]} st={r[1]} ps={r[2]} cv={r[3]} msg={sanitize(r[4] or r[5], 90)}" for r in errs)
        print(f"  NON_OK_24H_TOTAL={len(errs)}")
        for k, v in ec.most_common(15):
            print(f"  [{v}] {k}")

        print("\n=== 5. V6.1 METADATA CHECK ON LATEST 30 SUCCESS ROWS PER TYPE (24H) ===")
        for code in ("progress_vs_nursing","jyjc_vs_bcnursing","syssvsscbc","admission_vs_first_progress","surgery_chain","discharge_vs_frontpage"):
            rs = conn.execute(text("""
                SELECT * FROM (
                    SELECT ID, RESPONSE_JSON FROM MED_PUSH_LOG
                    WHERE AUDIT_TYPE_CODE=:c AND STATUS='success' AND PUSH_TIME>=:since
                    ORDER BY PUSH_TIME DESC
                ) WHERE ROWNUM <= 20
            """), {"c": code, "since": since_24h}).fetchall()
            v3_cnt = sl_cnt = dual_cnt = 0
            for r in rs:
                txt = r[1].read() if hasattr(r[1], "read") else (r[1] or "")
                if "formal_high_gate_v3" in txt:
                    v3_cnt += 1
                if "source_labels" in txt:
                    sl_cnt += 1
                if '"hcjg"' in txt and '"aa"' in txt:
                    dual_cnt += 1
            print(f"  [{code:<28}] sampled={len(rs):<2} has_v3={v3_cnt:<2} has_source_labels={sl_cnt:<2} has_dual_key={dual_cnt:<2}")

    print("\n=== 6. APP.LOG 5-NODE DISTRIBUTION & ERROR COUNTS (SINCE 2026-11-26 06:50) ===")
    log_path = Path("/app/logs/app.log")
    if log_path.exists():
        lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        recent = [ln for ln in lines if ln >= "2026-11-26 06:50"]
        print("  log_lines_since_cutover:", len(recent))
        node_hits = Counter()
        invalid_combo = notifier_err = timeout_180 = patient_missing = ora_err = 0
        for ln in recent:
            m = re.search(r"target=(v6-node-\d+)", ln)
            if m:
                node_hits[m.group(1)] += 1
            if "invalid_combo" in ln:
                invalid_combo += 1
            if "app.notifier" in ln and "通知发送失败" in ln:
                notifier_err += 1
            if "请求超时" in ln or "Read timed out" in ln:
                timeout_180 += 1
            if "patient_summary 关键字段为空" in ln:
                patient_missing += 1
            if "ORA-" in ln:
                ora_err += 1
        print("  5_node_distribution:", dict(sorted(node_hits.items())))
        print("  counters:", {
            "invalid_combo": invalid_combo,
            "notifier_err": notifier_err,
            "timeout_180": timeout_180,
            "patient_summary_missing_warn": patient_missing,
            "ora_err": ora_err,
        })

if __name__ == "__main__":
    main()
```

2. 运行上述只读脚本并将结果落盘到 `review/066-qa-wp01/w1_health_output.txt`：
   ```powershell
   Get-Content "review\066-qa-wp01\scripts\w1_v6_health_ro.py" -Raw -Encoding UTF8 | ssh med-audit-prod "sed '1s/^\xef\xbb\xbf//' | tr -d '\r' | docker exec -i -e PYTHONPATH=/app -w /app med-audit python -" | Tee-Object -FilePath "review\066-qa-wp01\w1_health_output.txt"
   ```
3. **W1 必查对照项**（填入 `RECEIPT.md`）：
   - `5_node_distribution` 中 `v6-node-1 ~ v6-node-5` 是否全部有流量且大体均衡？
   - `invalid_combo` 是否由旧版 120 次/日降至 **0**？
   - `notifier_err` 是否由旧版 392 次/3 日降至 **0**？
   - `timeout_180` 是否由旧版 32 次/3 日显著收敛？
   - `progress_vs_nursing` 与 `syssvsscbc` 的 `medium/yellow` 检出是否恢复（对照旧 V5 的 `0.24%` 与 `0%`）？

---

### 步骤 W2：分层抽取 6 类 × 10 例 = 60 例脱敏真实病历（10 分钟，纯只读）

1. 将下方完整脱敏抽样脚本保存为 `review/066-qa-wp01/scripts/w2_extract_60_samples_ro.py`：

```python
import hashlib
import json
import re
from datetime import datetime, timedelta
from sqlalchemy import text
from app.database import engine

def pid_fp(pid: str, vid: str) -> str:
    return "P-" + hashlib.sha256(f"{pid}:{vid}".encode("utf-8")).hexdigest()[:8]

def scrub_phi(s: str, pname: str = "", adm: str = "", pid: str = "") -> str:
    out = str(s or "")
    for val, tag in ((pname, "<姓名>"), (adm, "<住院号>"), (pid, "<患者ID>")):
        v = str(val or "").strip()
        if len(v) >= 2:
            out = out.replace(v, tag)
    out = re.sub(r"(患者姓名|姓名|病人姓名)[：:\s]*[\u4e00-\u9fa5]{2,4}", r"\1:<姓名>", out)
    out = re.sub(r"(住院号|病案号|门诊号|患者ID|ID)[：:\s]*[A-Za-z0-9_-]{4,}", r"\1:<ID>", out)
    out = re.sub(r"1[3-9]\d{9}", "<手机号>", out)
    out = re.sub(r"\b\d{15,18}[0-9Xx]?\b", "<证件号>", out)
    out = re.sub(r"\d{6,}", "<ID>", out)
    return out

def read_lob(v) -> str:
    return v.read() if hasattr(v, "read") else (v or "")

def main():
    # 优先取 2026-11-26 06:50 之后（5 节点 V6.1 切流后）的结果；不足时再回退至近 72h
    cutover = datetime(2026, 11, 26, 6, 50, 0)
    fallback = datetime.now() - timedelta(hours=72)
    types = [
        "progress_vs_nursing",
        "jyjc_vs_bcnursing",
        "syssvsscbc",
        "admission_vs_first_progress",
        "surgery_chain",
        "discharge_vs_frontpage",
    ]
    quotas = [("high", 3), ("medium", 4), ("low", 3)]
    all_samples = []

    with engine.connect() as conn:
        for code in types:
            picked_ids = set()
            type_rows = []
            for sev, need in quotas:
                rows = conn.execute(text("""
                    SELECT * FROM (
                        SELECT ID, TO_CHAR(PUSH_TIME,'YYYY-MM-DD HH24:MI'), AUDIT_RUN_MODE, DEPT,
                               PATIENT_ID, PATIENT_NAME, ADMISSION_NO, VISIT_NUMBER,
                               SEVERITY, ALERT_LEVEL, CONTRACT_VALID, ELAPSED_MS, MR_TEXT, AI_RESULT
                        FROM MED_PUSH_LOG
                        WHERE AUDIT_TYPE_CODE=:c AND STATUS='success' AND SUPERSEDED_BY IS NULL
                          AND SEVERITY=:s AND PUSH_TIME>=:fb
                        ORDER BY CASE WHEN PUSH_TIME >= :cut THEN 0 ELSE 1 END, PUSH_TIME DESC
                    ) WHERE ROWNUM <= :n
                """), {"c": code, "s": sev, "cut": cutover, "fb": fallback, "n": need * 2}).fetchall()
                cnt = 0
                for r in rows:
                    if r[0] in picked_ids:
                        continue
                    picked_ids.add(r[0])
                    type_rows.append(r)
                    cnt += 1
                    if cnt >= need:
                        break
            # 若某档不足（如 high < 3），用 medium/low 补足至 10 例
            if len(type_rows) < 10:
                extra = conn.execute(text("""
                    SELECT * FROM (
                        SELECT ID, TO_CHAR(PUSH_TIME,'YYYY-MM-DD HH24:MI'), AUDIT_RUN_MODE, DEPT,
                               PATIENT_ID, PATIENT_NAME, ADMISSION_NO, VISIT_NUMBER,
                               SEVERITY, ALERT_LEVEL, CONTRACT_VALID, ELAPSED_MS, MR_TEXT, AI_RESULT
                        FROM MED_PUSH_LOG
                        WHERE AUDIT_TYPE_CODE=:c AND STATUS='success' AND SUPERSEDED_BY IS NULL
                          AND PUSH_TIME>=:fb
                        ORDER BY CASE WHEN PUSH_TIME >= :cut THEN 0 ELSE 1 END,
                                 CASE SEVERITY WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                                 PUSH_TIME DESC
                    ) WHERE ROWNUM <= 20
                """), {"c": code, "cut": cutover, "fb": fallback}).fetchall()
                for r in extra:
                    if len(type_rows) >= 10:
                        break
                    if r[0] not in picked_ids:
                        picked_ids.add(r[0])
                        type_rows.append(r)

            for r in type_rows:
                log_id, ptime, rmode, dept, pid, pname, adm, vid, sev, alert, cv, ems, mr_lob, ai_lob = r
                mr_clean = scrub_phi(read_lob(mr_lob), pname, adm, pid)
                ai_raw = read_lob(ai_lob)
                dims = conn.execute(text("""
                    SELECT DIMENSION_CODE, DIMENSION, STATUS, SEVERITY, ALERT_LEVEL, CONFIDENCE,
                           ISSUE_SUMMARY, RECOMMENDATION, MEDICAL_EVIDENCE_JSON, NURSING_EVIDENCE_JSON, EXTRA_JSON
                    FROM MED_AUDIT_DIMENSION_RESULT WHERE PUSH_LOG_ID=:lid ORDER BY ID
                """), {"lid": log_id}).fetchall()
                dim_list = []
                for d in dims:
                    ex = {}
                    try:
                        ex = json.loads(read_lob(d[10]) or "{}")
                    except Exception:
                        pass
                    dim_list.append({
                        "code": d[0],
                        "name": d[1],
                        "status": d[2],
                        "severity": d[3],
                        "alert_level": d[4],
                        "confidence": d[5],
                        "issue_summary": scrub_phi(read_lob(d[6]), pname, adm, pid)[:400],
                        "recommendation": scrub_phi(read_lob(d[7]), pname, adm, pid)[:300],
                        "ev_a": scrub_phi(read_lob(d[8]), pname, adm, pid)[:500],
                        "ev_b": scrub_phi(read_lob(d[9]), pname, adm, pid)[:500],
                        "source_labels": ex.get("source_labels"),
                    })
                ai_meta = {}
                overall_conc = ""
                try:
                    ai_obj = json.loads(ai_raw or "{}")
                    ai_meta = ai_obj.get("_meta") or {}
                    overall_conc = scrub_phi(ai_obj.get("overall_conclusion") or "", pname, adm, pid)[:400]
                except Exception:
                    pass
                all_samples.append({
                    "sample_no": len(all_samples) + 1,
                    "audit_type": code,
                    "push_log_id": int(log_id),
                    "patient_fp": pid_fp(str(pid or ""), str(vid or "")),
                    "push_time": ptime,
                    "run_mode": rmode,
                    "dept": dept,
                    "severity": sev,
                    "alert_level": alert,
                    "contract_valid": cv,
                    "elapsed_ms": ems,
                    "workflow_meta": ai_meta,
                    "overall_conclusion": overall_conc,
                    "problem_dims": [x for x in dim_list if x["status"] in ("warn", "fail", "⚠️", "❌") or x["severity"] in ("high", "medium")],
                    "all_dim_statuses": {x["code"] or x["name"]: f"{x['status']}/{x['severity']}" for x in dim_list},
                    "mr_text_sanitized": mr_clean[:7000],
                    "mr_text_total_len": len(mr_clean),
                })

    print(json.dumps({"captured_at": datetime.now().isoformat(timespec="seconds"), "total": len(all_samples), "samples": all_samples}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
```

2. 运行抽样脚本将脱敏 JSON 存到本地 `review/066-qa-wp01/samples_60_sanitized.json`：
   ```powershell
   Get-Content "review\066-qa-wp01\scripts\w2_extract_60_samples_ro.py" -Raw -Encoding UTF8 | ssh med-audit-prod "sed '1s/^\xef\xbb\xbf//' | tr -d '\r' | docker exec -i -e PYTHONPATH=/app -w /app med-audit python -" | Set-Content -Path "review\066-qa-wp01\samples_60_sanitized.json" -Encoding UTF8
   ```
3. 快速核对抽样数（应为 60 例，按 6 类均匀分布）：
   ```powershell
   .venv\Scripts\python.exe -c "import json, collections; d=json.load(open('review/066-qa-wp01/samples_60_sanitized.json', encoding='utf-8')); print('total=', d['total'], 'by_type=', dict(collections.Counter(x['audit_type'] for x in d['samples'])), 'by_sev=', dict(collections.Counter((x['audit_type'], x['severity']) for x in d['samples'])))"
   ```

---

### 步骤 W3：逐例深度临床准确性核查（45 分钟，核心产出！）

**严禁写脚本走过场自动给所有 60 例填“准确”！** 你必须**分段读取 `review/066-qa-wp01/samples_60_sanitized.json`（每次读 6~10 例）**，逐例亲自比对 `mr_text_sanitized` 与 `problem_dims` / `overall_conclusion`，并回答 5 个必答问题：
1. **证据真实性**：AI 引用的 `ev_a` 和 `ev_b` 是否真的出现在 `mr_text_sanitized` 原文中？有没有时间/数值/左右侧别/药名张冠李戴或无中生有？
2. **临床判定准确性**：
   - 若 AI 判为 `high` / `medium`：双方记录是否真的存在实质临床矛盾（`准确命中`），还是只是表述简略/合理病情演变/不同时间点正常变化（`误报(FP)`）？
   - 若 AI 判为 `low` / 全 `pass`：快速浏览 `mr_text_sanitized`，是否存在明显肉眼可见的矛盾（如诊断前后相反、过敏史冲突、关键异常检查只字未提、明显拷贝粘贴错误）却被漏过（`疑似漏报(FN)`）？
3. **风险定级合理性**：是否把一般文书不规范抬成了 `high/red`（`偏高`），或把明显危及患者安全的冲突压成了 `low`（`偏低`）？
4. **人话可读性**：`overall_conclusion`、`issue_summary`、`recommendation` 是否 3 秒能看懂？是否残留 `high_eligible`、`status=warn`、`safety_category`、`alert_level`、`push_strategy` 等英文机器词？
5. **双栏来源标签**：`source_labels` 是否与该类型目录定义一致（例如首页手术=`病案首页手术信息`/`术后首次病程记录`，而不是错写成`病程记录`/`护理记录`）？

将全部 60 例的核查结果**逐行**写入 `review/066-qa-wp01/SAMPLES_60_TABLE.md`，必须使用如下固定列结构：

```markdown
| # | 类型 | push_log_id | 患者指纹 | 科室 | 推送时间 | 级别 | 证据真实性 | 判定准确性 | 定级合理性 | 人话可读 | 双栏标签 | 一句话核查依据（脱敏） |
| :-: | :--- | :-: | :--- | :--- | :--- | :-: | :-: | :-: | :-: | :-: | :-: | :--- |
```

---

### 步骤 W4：汇总回执、防泄密自检与 SHA-256 复核（15 分钟）

1. 生成 **`review/066-qa-wp01/RECEIPT.md`**，必须包含以下 6 节：
   - **§1 执行元数据**：工具/模型、起止时间、总耗时、样本时间范围（标注 2026-11-26 06:50 后 V6.1 占比）。
   - **§2 总结论**：`PASS` / `PASS WITH MINOR ISSUES` / `FAIL`（附 3 句以内直给判断）。
   - **§3 5 节点 V6.1 首跑体检对比表**：对照旧基线（`invalid_combo` 120/d、`notifier` 392/3d、`180s` 超时 32/3d、5 节点分布、`progress_vs_nursing`/`syssvsscbc` 中危率）。
   - **§4 6 类 × 10 例（60 例）准确性统计表**：按类型汇总 `样本数 / 证据真实率 / 高危精确率 / 中危精确率 / 误报(FP)数 / 疑似漏报(FN)数 / 人话零泄露率 / 双栏标签正确率`。
   - **§5 缺陷与误报模式台账**：按 `P0/P1/P2/P3` 列出所有发现（含 `push_log_id`、现象、根因分析、提示词/门控优化建议，**不改代码**）。
   - **§6 建议登记 `01_统一修改记录.md` 摘要行**（供主控复核后统一合并，本包**不直接修改 `01` 与 `02`**）。
2. 执行收尾复核命令并全部贴入 **`review/066-qa-wp01/EXEC_LOG.md`**：
   ```powershell
   .venv\Scripts\python.exe -c "import hashlib, pathlib; files=['prompts/一致性核查正式版V6.yml','app/services/qc_audit_catalog.json','app/timeliness/scanner.py','app/services/scheduler_audit_runner.py','app/services/source_field_contract.py','app/services/scheduler_run_modes.py','app/routers/mobile_timeliness.py','prearchive_service/rules/example_rules.json']; [print(f'{f:<52} {hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()[:16]}') for f in files]"
   .venv\Scripts\python.exe -c "import pathlib, re; [print(p, 'LONG_DIGITS:', re.findall(r'\d{7,}', p.read_text(encoding='utf-8'))[:10]) for p in [pathlib.Path('review/066-qa-wp01/RECEIPT.md'), pathlib.Path('review/066-qa-wp01/SAMPLES_60_TABLE.md')]]"
   git status --short > review\066-qa-wp01\git_status_after.txt
   Compare-Object (Get-Content review\066-qa-wp01\git_status_before.txt) (Get-Content review\066-qa-wp01\git_status_after.txt)
   ```
   - 确认 8 个受保护文件 SHA-256 与 W0 完全一致；
   - 确认 `RECEIPT.md` 与 `SAMPLES_60_TABLE.md` 中**无任何 7 位以上患者号/手机号/真实姓名**（6 位 `push_log_id` 除外）；
   - 确认 `Compare-Object` 差异中**零业务源码文件改动**！
