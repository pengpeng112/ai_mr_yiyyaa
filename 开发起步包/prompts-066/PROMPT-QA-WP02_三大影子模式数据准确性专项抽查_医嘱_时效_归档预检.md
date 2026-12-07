# PROMPT-QA-WP02 · 三大影子模式数据准确性专项抽查：医嘱 × 时效 × 归档前预检（约 1.5 小时）

> **所属总计划**：`docs/ACTIVE/066_FULL_SYSTEM_QA_AND_DATA_ACCURACY_AUDIT_PLAN_20261126.md`  
> **前置必读**：开工前必须先通读 `AGENTS.md` 与 `开发起步包/prompts-066/PROMPT-00_QA通用事实基线_只读与脱敏红线_必读.md`。  
> **推荐启动时间**：**2026-11-26 `10:30` 之后**（待今日 `09:00` 第 7 类医嘱 `orders_vs_progress_nursing` 首次进入每日定时影子跑完后执行）。  
> **严格红线**：**只测试与跨库只读核验，严禁修改任何业务代码/配置，严禁写 `10.10.8.216` 或 `10.10.8.177`，严禁 Git 写操作，严禁输出患者姓名/住院号/6 位以上原始 ID！**  
> **唯一允许写入目录**：`review/066-qa-wp02/`。

---

## 一、本包测试目标与时间分配（合计 ~90 分钟）

| 阶段 | 任务 | 抽样量 | 建议耗时 |
| :---: | :--- | :---: | :---: |
| **W0** | 建目录、查受保护文件 SHA-256 基线、记录 `git status --short` | — | 5 分钟 |
| **W1** | **影子轨道 A · 第 7 类医嘱质控（`orders_vs_progress_nursing`）**：核验零企微外发红线 + 首跑漏斗 + 20 例原文×原始 `HIS.ORDERS` 对照深查（专抓停嘱/皮试/溶媒误报） | **20 例** + 5 例跳过合理性 | 30 分钟 |
| **W2** | **影子轨道 B · 病历时效质控 + S3-A 收口复核**：核验四写闸全关 + 扫描耗时稳定性 + 20 例跨库核验 `177` Vastbase 文书（专抓跨文书误结案、已出院漏网、日间模板误报） | **20 例** | 25 分钟 |
| **W3** | **影子轨道 C · 归档前形式预检（`med-prearchive`）**：核验零外发（`OUTBOX=0`/`DELIVERY_LOG=0`）+ 15 例跨库核验 `177` Vastbase 文书（核查 48h 查房/8h 首程/24h 入院 fail 真实性） | **15 例** | 20 分钟 |
| **W4** | 汇总产出固定三件套回执、防泄密自检与 SHA-256 复核 | 合计 **55 例** | 10 分钟 |

---

## 二、分步防呆执行指令（严格按序执行）

### 步骤 W0：现场保护与基线锚定（5 分钟）

1. 本地建目录 `review\066-qa-wp02\scripts`。
2. 执行基线快照并粘贴进 `review/066-qa-wp02/EXEC_LOG.md`：
   ```powershell
   git status --short > review\066-qa-wp02\git_status_before.txt
   .venv\Scripts\python.exe -c "import hashlib, pathlib; files=['prompts/一致性核查正式版V6.yml','app/services/qc_audit_catalog.json','app/timeliness/scanner.py','app/services/scheduler_audit_runner.py','app/services/source_field_contract.py','app/services/scheduler_run_modes.py','app/routers/mobile_timeliness.py','prearchive_service/rules/example_rules.json']; [print(f'{f:<52} {hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()[:16]}') for f in files]"
   ```

---

### 步骤 W1：影子轨道 A — 第 7 类医嘱质控（`orders_vs_progress_nursing`）20 例深度核验（30 分钟）

1. 将下方只读抽样与安全核验脚本保存为 `review/066-qa-wp02/scripts/w1_orders_shadow_ro.py`：

```python
import hashlib
import json
import re
from datetime import datetime, timedelta
from sqlalchemy import text
from app.database import engine
from app.models import QCRecordAlertLog, PushLog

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
    out = re.sub(r"\d{6,}", "<ID>", out)
    return out

def read_lob(v) -> str:
    return v.read() if hasattr(v, "read") else (v or "")

def main():
    since = datetime.now() - timedelta(hours=48)
    result = {"captured_at": datetime.now().isoformat(timespec="seconds")}

    with engine.connect() as conn:
        # 1. 硬安全红线：第 7 类绝不允许产生企微外发或通知日志
        relay_cnt = conn.execute(text("""
            SELECT COUNT(*) FROM MED_QC_RECORD_ALERT_LOG a
            JOIN MED_PUSH_LOG p ON p.ID = a.PUSH_LOG_ID
            WHERE p.AUDIT_TYPE_CODE = 'orders_vs_progress_nursing'
        """)).scalar()
        sched_rows = conn.execute(text("""
            SELECT * FROM (
                SELECT TO_CHAR(RUN_TIME,'YYYY-MM-DD HH24:MI'), AUDIT_RUN_MODE, STATUS,
                       TOTAL_RECORDS, SUCCESS_COUNT, FAILED_COUNT, DURATION_SECONDS, ERROR_CODE
                FROM MED_SCHEDULER_HISTORY
                WHERE AUDIT_TYPE_CODE = 'orders_vs_progress_nursing'
                ORDER BY RUN_TIME DESC
            ) WHERE ROWNUM <= 5
        """)).fetchall()
        funnel = conn.execute(text("""
            SELECT NVL(STATUS,'<NULL>'), NVL(SEVERITY,'<EMPTY>'), NVL(TO_CHAR(CONTRACT_VALID),'NULL'),
                   NVL(SKIP_REASON,'<NONE>'), COUNT(*), ROUND(AVG(NVL(ELAPSED_MS,0)),0)
            FROM MED_PUSH_LOG
            WHERE AUDIT_TYPE_CODE='orders_vs_progress_nursing' AND PUSH_TIME>=:since
            GROUP BY STATUS, SEVERITY, CONTRACT_VALID, SKIP_REASON
            ORDER BY 1, 2, 5 DESC
        """), {"since": since}).fetchall()

        result["safety_relay_alert_count_must_be_0"] = int(relay_cnt or 0)
        result["scheduler_runs"] = [list(r) for r in sched_rows]
        result["funnel_48h"] = [list(r) for r in funnel]

        # 2. 分层抽取 20 例成功样本：high 最多 8 + medium 8 + low 4
        picked = []
        seen = set()
        for sev, need in (("high", 8), ("medium", 8), ("low", 4)):
            rows = conn.execute(text("""
                SELECT * FROM (
                    SELECT ID, TO_CHAR(PUSH_TIME,'YYYY-MM-DD HH24:MI'), DEPT,
                           PATIENT_ID, PATIENT_NAME, ADMISSION_NO, VISIT_NUMBER,
                           SEVERITY, ALERT_LEVEL, CONTRACT_VALID, ELAPSED_MS, MR_TEXT, AI_RESULT
                    FROM MED_PUSH_LOG
                    WHERE AUDIT_TYPE_CODE='orders_vs_progress_nursing' AND STATUS='success'
                      AND SUPERSEDED_BY IS NULL AND SEVERITY=:s AND PUSH_TIME>=:since
                    ORDER BY PUSH_TIME DESC
                ) WHERE ROWNUM <= :n
            """), {"s": sev, "since": since, "n": need * 2}).fetchall()
            c = 0
            for r in rows:
                if r[0] in seen:
                    continue
                seen.add(r[0])
                picked.append(r)
                c += 1
                if c >= need:
                    break
        if len(picked) < 20:
            extra = conn.execute(text("""
                SELECT * FROM (
                    SELECT ID, TO_CHAR(PUSH_TIME,'YYYY-MM-DD HH24:MI'), DEPT,
                           PATIENT_ID, PATIENT_NAME, ADMISSION_NO, VISIT_NUMBER,
                           SEVERITY, ALERT_LEVEL, CONTRACT_VALID, ELAPSED_MS, MR_TEXT, AI_RESULT
                    FROM MED_PUSH_LOG
                    WHERE AUDIT_TYPE_CODE='orders_vs_progress_nursing' AND STATUS='success'
                      AND SUPERSEDED_BY IS NULL AND PUSH_TIME>=:since
                    ORDER BY CASE SEVERITY WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, PUSH_TIME DESC
                ) WHERE ROWNUM <= 30
            """), {"since": since}).fetchall()
            for r in extra:
                if len(picked) >= 20:
                    break
                if r[0] not in seen:
                    seen.add(r[0])
                    picked.append(r)

        samples = []
        for idx, r in enumerate(picked, 1):
            lid, ptime, dept, pid, pname, adm, vid, sev, alert, cv, ems, mr_lob, ai_lob = r
            mr_txt = scrub_phi(read_lob(mr_lob), pname, adm, pid)
            dims = conn.execute(text("""
                SELECT DIMENSION_CODE, DIMENSION, STATUS, SEVERITY, ALERT_LEVEL,
                       ISSUE_SUMMARY, RECOMMENDATION, MEDICAL_EVIDENCE_JSON, NURSING_EVIDENCE_JSON, EXTRA_JSON
                FROM MED_AUDIT_DIMENSION_RESULT WHERE PUSH_LOG_ID=:lid ORDER BY ID
            """), {"lid": lid}).fetchall()
            dim_out = []
            for d in dims:
                ex = {}
                try:
                    ex = json.loads(read_lob(d[9]) or "{}")
                except Exception:
                    pass
                dim_out.append({
                    "code": d[0], "status": d[2], "severity": d[3], "alert_level": d[4],
                    "issue_summary": scrub_phi(read_lob(d[5]), pname, adm, pid)[:350],
                    "recommendation": scrub_phi(read_lob(d[6]), pname, adm, pid)[:250],
                    "ev_a": scrub_phi(read_lob(d[7]), pname, adm, pid)[:450],
                    "ev_b": scrub_phi(read_lob(d[8]), pname, adm, pid)[:450],
                    "source_labels": ex.get("source_labels"),
                    "semantic_shadow": ex.get("semantic_shadow"),
                })
            # 抽查该患者近 7 天原始 HIS.ORDERS 中是否混入作废状态 4/5/8 或纯氯化钠溶媒
            solvent_hits = len(re.findall(r"0\.9%氯化钠|生理盐水|葡萄糖注射液\s*\d+ml", mr_txt))
            samples.append({
                "no": idx, "push_log_id": int(lid), "patient_fp": pid_fp(str(pid or ""), str(vid or "")),
                "push_time": ptime, "dept": dept, "severity": sev, "alert_level": alert,
                "contract_valid": cv, "elapsed_ms": ems,
                "has_source_status_header": "【数据源完整性 source_status】" in mr_txt,
                "solvent_mentions_in_mr_text": solvent_hits,
                "problem_dims": [x for x in dim_out if x["status"] in ("warn","fail","⚠️","❌") or x["severity"] in ("high","medium")],
                "all_dim_statuses": {x["code"]: f"{x['status']}/{x['severity']}" for x in dim_out},
                "mr_text_sanitized": mr_txt[:6500],
            })
        result["samples_20"] = samples

        # 3. 另抽 5 例 skipped 校验跳过原因合理性
        sk = conn.execute(text("""
            SELECT * FROM (
                SELECT ID, DEPT, SKIP_REASON, TO_CHAR(PUSH_TIME,'YYYY-MM-DD HH24:MI')
                FROM MED_PUSH_LOG
                WHERE AUDIT_TYPE_CODE='orders_vs_progress_nursing' AND STATUS='skipped' AND PUSH_TIME>=:since
                ORDER BY PUSH_TIME DESC
            ) WHERE ROWNUM <= 5
        """), {"since": since}).fetchall()
        result["skipped_5"] = [list(r) for r in sk]

    print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
```

2. 运行脚本落盘 `review/066-qa-wp02/w1_orders_shadow.json`：
   ```powershell
   Get-Content "review\066-qa-wp02\scripts\w1_orders_shadow_ro.py" -Raw -Encoding UTF8 | ssh med-audit-prod "sed '1s/^\xef\xbb\xbf//' | tr -d '\r' | docker exec -i -e PYTHONPATH=/app -w /app med-audit python -" | Set-Content -Path "review\066-qa-wp02\w1_orders_shadow.json" -Encoding UTF8
   ```
3. **轨道 A 必查核验项**：
   - `safety_relay_alert_count_must_be_0` **必须为 `0`**（非 0 即 `P0` 阻断！）；
   - 逐例阅读 `samples_20`（全部 20 例），重点检查 4 件事：① `discharge_medication_consistency` 在院是否全为 `unknown`；② 高/中危是否真的存在临床矛盾；③ 是否存在「已停嘱无重叠误报」「皮试阴性/改药误报」「纯溶媒/计费噪音误报」；④ 给出 20 例实测精确率、误报分类计数与提示词/过滤优化建议。

---

### 步骤 W2：影子轨道 B — 病历时效影子 + S3-A 收口 20 例跨库核验（25 分钟）

1. 将下方跨库只读核验脚本（应用库 `216` Oracle × EMR `177` Vastbase）保存为 `review/066-qa-wp02/scripts/w2_timeliness_shadow_ro.py`：

```python
import hashlib
import json
from datetime import datetime
from pathlib import Path
from sqlalchemy import text
from app.database import engine
from app.timeliness import jhemr_reader

def pid_fp(pid: str, vid: str) -> str:
    return "P-" + hashlib.sha256(f"{pid}:{vid}".encode("utf-8")).hexdigest()[:8]

def read_lob(v) -> str:
    return v.read() if hasattr(v, "read") else (v or "")

def main():
    cfg = json.loads(Path("/app/config/config.json").read_text(encoding="utf-8"))
    tl = cfg.get("timeliness") or {}
    jw = tl.get("jhemr_write") or {}
    out = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "write_gates": {
            "jhemr_write.enabled": jw.get("enabled"),
            "insert_monitor_enabled": jw.get("insert_monitor_enabled"),
            "notify_mode": tl.get("notify_mode"),
        },
    }

    with engine.connect() as conn:
        # 1. 动作台账零 EXECUTED + 最近 10 轮扫描耗时
        action_dist = conn.execute(text('SELECT ACTION_TYPE, "MODE", COUNT(*) FROM MED_TL_ACTION_LOG GROUP BY ACTION_TYPE, "MODE"')).fetchall()
        scans = conn.execute(text("""
            SELECT * FROM (
                SELECT ID, TO_CHAR(STARTED_AT,'MM-DD HH24:MI'), STATUS, PATIENTS_SCANNED,
                       EVENTS_CREATED, EVENTS_UPDATED,
                       ROUND((CAST(FINISHED_AT AS DATE) - CAST(STARTED_AT AS DATE)) * 86400, 1) AS dur_s
                FROM MED_TL_SCAN_RUN ORDER BY ID DESC
            ) WHERE ROWNUM <= 10
        """)).fetchall()
        status_dist = conn.execute(text("SELECT STATUS, COUNT(*) FROM MED_TL_EVENT GROUP BY STATUS ORDER BY STATUS")).fetchall()
        out["action_log_dist"] = [list(r) for r in action_dist]
        out["recent_10_scans"] = [list(r) for r in scans]
        out["event_status_dist"] = [list(r) for r in status_dist]

        # 2. 抽 20 例：5 例 S3-A 转终态 + 5 例 S3-A 冻结 + 10 例当前在院未冻结 OVERDUE（覆盖不同 rule_code）
        g1 = conn.execute(text("""
            SELECT * FROM (
                SELECT e.ID, e.RULE_CODE, e.PATIENT_ID, e.VISIT_ID, e.DEPT_CODE, e.STATUS,
                       TO_CHAR(e.T0,'YYYY-MM-DD HH24:MI'), TO_CHAR(e.DEADLINE,'YYYY-MM-DD HH24:MI'),
                       TO_CHAR(e.COMPLETED_AT,'YYYY-MM-DD HH24:MI'), e.OVERDUE_MINUTES,
                       e.MATCHED_FILE_UNIQUE_ID, e.SOURCE_REF_JSON, v.TARGET_JSON
                FROM MED_TL_EVENT e
                JOIN MED_TL_EVENT_HISTORY h ON h.EVENT_ID = e.ID
                LEFT JOIN MED_TL_RULE_VERSION v ON v.ID = e.RULE_VERSION_ID
                WHERE h.REASON = 'reconciled_after_discharge_window'
                ORDER BY h.CREATED_AT DESC
            ) WHERE ROWNUM <= 5
        """)).fetchall()

        g2 = conn.execute(text("""
            SELECT * FROM (
                SELECT e.ID, e.RULE_CODE, e.PATIENT_ID, e.VISIT_ID, e.DEPT_CODE, e.STATUS,
                       TO_CHAR(e.T0,'YYYY-MM-DD HH24:MI'), TO_CHAR(e.DEADLINE,'YYYY-MM-DD HH24:MI'),
                       TO_CHAR(e.COMPLETED_AT,'YYYY-MM-DD HH24:MI'), e.OVERDUE_MINUTES,
                       e.MATCHED_FILE_UNIQUE_ID, e.SOURCE_REF_JSON, v.TARGET_JSON
                FROM MED_TL_EVENT e
                LEFT JOIN MED_TL_RULE_VERSION v ON v.ID = e.RULE_VERSION_ID
                WHERE e.STATUS = 'OVERDUE'
                  AND DBMS_LOB.INSTR(e.SOURCE_REF_JSON, '"patient_discharged": true') > 0
                ORDER BY e.UPDATED_AT DESC
            ) WHERE ROWNUM <= 5
        """)).fetchall()

        g3 = conn.execute(text("""
            SELECT * FROM (
                SELECT e.ID, e.RULE_CODE, e.PATIENT_ID, e.VISIT_ID, e.DEPT_CODE, e.STATUS,
                       TO_CHAR(e.T0,'YYYY-MM-DD HH24:MI'), TO_CHAR(e.DEADLINE,'YYYY-MM-DD HH24:MI'),
                       TO_CHAR(e.COMPLETED_AT,'YYYY-MM-DD HH24:MI'), e.OVERDUE_MINUTES,
                       e.MATCHED_FILE_UNIQUE_ID, e.SOURCE_REF_JSON, v.TARGET_JSON
                FROM MED_TL_EVENT e
                LEFT JOIN MED_TL_RULE_VERSION v ON v.ID = e.RULE_VERSION_ID
                WHERE e.STATUS = 'OVERDUE'
                  AND (e.SOURCE_REF_JSON IS NULL OR DBMS_LOB.INSTR(e.SOURCE_REF_JSON, '"patient_discharged": true') = 0)
                ORDER BY e.DEADLINE DESC
            ) WHERE ROWNUM <= 10
        """)).fetchall()

        grouped = [("S3A_COMPLETED", g1), ("S3A_FROZEN", g2), ("ACTIVE_IN_HOSP_OVERDUE", g3)]
        pairs = list({(str(r[2]), str(r[3])) for _, rows in grouped for r in rows})
        disch_rows = list(jhemr_reader.list_visit_discharges(pairs) or [])
        file_rows = list(jhemr_reader.list_files(pairs) or [])

        disch_map = {(str(d.get("patient_id")), str(d.get("visit_id"))): str(d.get("discharge_date_time") or "") for d in disch_rows}
        files_map = {}
        for f in file_rows:
            k = (str(f.get("patient_id")), str(f.get("visit_id")))
            files_map.setdefault(k, []).append({
                "uid": f.get("file_unique_id"),
                "mr_class": f.get("mr_class"),
                "topic": str(f.get("topic") or "")[:40],
                "file_flag": f.get("file_flag"),
                "first_sign": str(f.get("first_mr_sign_date_time") or ""),
            })

        samples = []
        for grp, rows in grouped:
            for r in rows:
                eid, rcode, pid, vid, dcode, st, t0, dl, comp, ovm, muid, sref, tjson = r
                pair = (str(pid), str(vid))
                samples.append({
                    "group": grp, "event_id": int(eid), "rule_code": rcode,
                    "patient_fp": pid_fp(str(pid), str(vid)), "dept_code": dcode,
                    "status": st, "t0": t0, "deadline": dl, "completed_at": comp,
                    "overdue_minutes": ovm, "matched_file_uid": muid,
                    "target_json": read_lob(tjson)[:300],
                    "source_ref": read_lob(sref)[:300],
                    "jhemr_177_discharge_time": disch_map.get(pair, ""),
                    "jhemr_177_files_count": len(files_map.get(pair, [])),
                    "jhemr_177_files": files_map.get(pair, [])[:15],
                })
        out["samples_20"] = samples

    print(json.dumps(out, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
```

2. 运行脚本落盘 `review/066-qa-wp02/w2_timeliness_shadow.json`：
   ```powershell
   Get-Content "review\066-qa-wp02\scripts\w2_timeliness_shadow_ro.py" -Raw -Encoding UTF8 | ssh med-audit-prod "sed '1s/^\xef\xbb\xbf//' | tr -d '\r' | docker exec -i -e PYTHONPATH=/app -w /app med-audit python -" | Set-Content -Path "review\066-qa-wp02\w2_timeliness_shadow.json" -Encoding UTF8
   ```
3. **轨道 B 逐例核验要点**：
   - `S3A_COMPLETED`（5 例）：核对 `matched_file_uid` 在 `jhemr_177_files` 中的 `mr_class`/`topic` 是否**严格匹配 `target_json`**（确认零把《入院记录》误判为《出院记录》/《首次查房》的 P0 缺陷！）。
   - `S3A_FROZEN`（5 例）：确认 `jhemr_177_discharge_time` 非空、且 `jhemr_177_files` 中确实无已签目标文书、`source_ref` 已写 `patient_discharged: true`。
   - `ACTIVE_IN_HOSP_OVERDUE`（10 例）：核对 `jhemr_177_discharge_time` 是否为空（若非空说明已出院残留漏网！）、检查是否包含“日间入院/日间出院/诊断证明”等模板误报，统计占比！

---

### 步骤 W3：影子轨道 C — 归档前形式预检（`med-prearchive`）15 例跨库核验（20 分钟）

1. 将下方只读核验脚本保存为 `review/066-qa-wp02/scripts/w3_prearchive_shadow_ro.py`：

```python
import hashlib
import json
from datetime import datetime
from sqlalchemy import text
from app.database import engine
from app.timeliness import jhemr_reader

def pid_fp(pid: str, vid: str) -> str:
    return "P-" + hashlib.sha256(f"{pid}:{vid}".encode("utf-8")).hexdigest()[:8]

def read_lob(v) -> str:
    return v.read() if hasattr(v, "read") else (v or "")

def main():
    out = {"captured_at": datetime.now().isoformat(timespec="seconds")}
    with engine.connect() as conn:
        out["outbox_count_must_be_0"] = int(conn.execute(text("SELECT COUNT(*) FROM MED_PREARCHIVE_OUTBOX")).scalar() or 0)
        out["delivery_log_count_must_be_0"] = int(conn.execute(text("SELECT COUNT(*) FROM MED_PREARCHIVE_DELIVERY_LOG")).scalar() or 0)
        out["run_status_dist"] = [list(r) for r in conn.execute(text("SELECT STATUS, COUNT(*) FROM MED_PREARCHIVE_RUN GROUP BY STATUS ORDER BY STATUS")).fetchall()]
        out["eval_status_dist"] = [list(r) for r in conn.execute(text("SELECT STATUS, COUNT(*) FROM MED_PREARCHIVE_RULE_EVAL GROUP BY STATUS ORDER BY STATUS")).fetchall()]
        out["issue_by_rule"] = [list(r) for r in conn.execute(text("SELECT RULE_ID, SEVERITY, STATUS, COUNT(*) FROM MED_PREARCHIVE_ISSUE GROUP BY RULE_ID, SEVERITY, STATUS ORDER BY COUNT(*) DESC")).fetchall()]

        # 抽 15 例最新 open issue（尽量覆盖不同 RULE_ID）
        rows = conn.execute(text("""
            SELECT * FROM (
                SELECT ID, RULE_ID, PATIENT_ID, VISIT_NUMBER, DEPT_CODE, SEVERITY, STATUS,
                       TO_CHAR(FIRST_SEEN_AT,'YYYY-MM-DD HH24:MI'), MESSAGE, DOCUMENT_REFS_JSON
                FROM MED_PREARCHIVE_ISSUE
                WHERE STATUS = 'open'
                ORDER BY FIRST_SEEN_AT DESC
            ) WHERE ROWNUM <= 60
        """)).fetchall()
        picked = []
        per_rule = {}
        for r in rows:
            rid = r[1]
            if per_rule.get(rid, 0) < 5 and len(picked) < 15:
                per_rule[rid] = per_rule.get(rid, 0) + 1
                picked.append(r)
        for r in rows:
            if len(picked) >= 15:
                break
            if r not in picked:
                picked.append(r)

        pairs = list({(str(r[2]), str(r[3])) for r in picked})
        disch_rows = list(jhemr_reader.list_visit_discharges(pairs) or [])
        file_rows = list(jhemr_reader.list_files(pairs) or [])
        visit_map = {
            (str(d.get("patient_id")), str(d.get("visit_id"))): {
                "admission": str(d.get("admission_date_time") or ""),
                "discharge": str(d.get("discharge_date_time") or ""),
            }
            for d in disch_rows
        }
        files_map = {}
        for f in file_rows:
            k = (str(f.get("patient_id")), str(f.get("visit_id")))
            files_map.setdefault(k, []).append({
                "mr_class": f.get("mr_class"),
                "topic": str(f.get("topic") or "")[:40],
                "file_flag": f.get("file_flag"),
                "first_sign": str(f.get("first_mr_sign_date_time") or ""),
            })

        samples = []
        for idx, r in enumerate(picked, 1):
            iid, rid, pid, vid, dcode, sev, st, seen_at, msg, drefs = r
            pair = (str(pid), str(vid))
            samples.append({
                "no": idx, "issue_id": str(iid), "rule_id": rid,
                "patient_fp": pid_fp(str(pid), str(vid)), "dept_code": dcode,
                "severity": sev, "status": st, "first_seen_at": seen_at,
                "message": read_lob(msg)[:250],
                "jhemr_177_visit": visit_map.get(pair, {}),
                "jhemr_177_files": files_map.get(pair, [])[:15],
            })
        out["samples_15"] = samples

    print(json.dumps(out, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
```

2. 运行脚本落盘 `review/066-qa-wp02/w3_prearchive_shadow.json`，并只读检查 `med-prearchive` 容器日志是否仍为 `ERROR=0`：
   ```powershell
   Get-Content "review\066-qa-wp02\scripts\w3_prearchive_shadow_ro.py" -Raw -Encoding UTF8 | ssh med-audit-prod "sed '1s/^\xef\xbb\xbf//' | tr -d '\r' | docker exec -i -e PYTHONPATH=/app -w /app med-audit python -" | Set-Content -Path "review\066-qa-wp02\w3_prearchive_shadow.json" -Encoding UTF8
   ssh med-audit-prod "docker logs --since 24h med-prearchive | grep -ciE 'error|traceback' || true"
   ```
3. **轨道 C 逐例核验要点**：对照 `jhemr_177_visit.admission` 与 `jhemr_177_files` 中对应文书的 `first_sign` 时间差，确认这 15 条 `MED_PREARCHIVE_ISSUE` 是「真实超时/缺失」还是「同义词漏配 / 日间手术未豁免 / 时区或建档时间偏差导致的误报」。

---

### 步骤 W4：汇总三件套回执与合规复核（10 分钟）

1. 生成 **`review/066-qa-wp02/SHADOW_SAMPLES_55_TABLE.md`**（分三节：表 1 医嘱影子 20 例 + 跳过 5 例、表 2 时效影子 20 例、表 3 归档前预检影子 15 例，每条含主键 ID、患者指纹、结论 `准确/误报/待确认` 与一句跨库核对依据）。
2. 生成 **`review/066-qa-wp02/RECEIPT.md`**（含 6 大必选章节：元数据、总放行结论、三影子红线安全核查表、三影子准确率汇总表、P0~P3 缺陷台账、给第 7 类能否进出院终末/放开企微告警的客观数据建议、供主控合并进 `01` 的摘要行）。
3. 运行收尾复核并写入 **`review/066-qa-wp02/EXEC_LOG.md`**：
   ```powershell
   .venv\Scripts\python.exe -c "import hashlib, pathlib; files=['prompts/一致性核查正式版V6.yml','app/services/qc_audit_catalog.json','app/timeliness/scanner.py','app/services/scheduler_audit_runner.py','app/services/source_field_contract.py','app/services/scheduler_run_modes.py','app/routers/mobile_timeliness.py','prearchive_service/rules/example_rules.json']; [print(f'{f:<52} {hashlib.sha256(pathlib.Path(f).read_bytes()).hexdigest()[:16]}') for f in files]"
   .venv\Scripts\python.exe -c "import pathlib, re; [print(p, 'LONG_DIGITS:', re.findall(r'\d{7,}', p.read_text(encoding='utf-8'))[:10]) for p in [pathlib.Path('review/066-qa-wp02/RECEIPT.md'), pathlib.Path('review/066-qa-wp02/SHADOW_SAMPLES_55_TABLE.md')]]"
   git status --short > review\066-qa-wp02\git_status_after.txt
   Compare-Object (Get-Content review\066-qa-wp02\git_status_before.txt) (Get-Content review\066-qa-wp02\git_status_after.txt)
   ```
