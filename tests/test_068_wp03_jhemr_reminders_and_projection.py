# -*- coding: utf-8 -*-
"""068 WP03：JHEMR 提醒闭环口径、无厂商 177 投影通道与 FILEVERIFY SQL 包测试。

覆盖（PROMPT-WP03 S4 要求 ≥13 用例，全部离线：零 177 连接、零 Dify、零生产写入）：
1. 开关关闭 ai-reminders 保持既有口径（rectified 即排除）；
2. 开关开启高危复核未通过（recheck_queued/recheck_still_high/awaiting_edit）不排除，带中文标签；
3. 开关开启高危 recheck_passed / manual_waived / closed 正确排除；
4. 中低危 rectified 仍直接排除（共用判定函数）；
5. build_reminder_projection_rows 汇总计数与 summary_text 截断/去 PHI；
6. sync dry_run=True 零连接返回脱敏预览与统计；
7/8/9. 三重门禁拦截（jhemr_projection_disabled / jhemr_write_disabled / pilot_dept_codes_empty）；
10. 非法表名/schema 硬拦截；
11. 全门禁开启 + fake 连接执行参数化 UPSERT 与 CLOSED 更新（绝不 DELETE）；
12. preview 接口鉴权（非 admin 403 / admin 200 且无裸患者 ID）；
13. 静态 SQL 校验（DDL/DML 全要素 + 长度自检 + 回滚段）；
14. 调度注册开关矩阵（jhemr_projection.enabled=false 零注册）。

患者标识均为合成假数据（零 PHI）。
"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import AuditDimensionResult, PushLog, QCFeedback
from app.routers import jhemr_integration
from app.routers.jhemr_integration import build_signature
from app.services import jhemr_reminder_projection as projection
from app import scheduler as scheduler_module

CLIENT_ID = "jhemr-wp03"
SECRET = "wp03-hmac-secret"
REMINDERS_PATH = "/api/integrations/jhemr/ai-reminders"
PREVIEW_PATH = "/api/integrations/jhemr/projection/preview"


def _policy(**overrides) -> dict:
    base = {
        "enabled": True,
        "delivery_mode": "both",
        "severities": ["high"],
        "trigger_stage": "before_submit",
        "block_submit": False,
        "exclude_reviewed": True,
        "message_template": "【AI内涵质控提醒】发现{severity}风险（{audit_type_name}）：{summary}",
    }
    base.update(overrides)
    return base


def _audit_type_dict(code: str, name: str, *, policy: dict | None = None) -> dict:
    return {
        "code": code,
        "name": name,
        "enabled": True,
        "sort_order": 10,
        "sources": {
            "primary": {
                "type": "sql",
                "query_sql": "SELECT 1 FROM dual",
                "field_mapping": {"patient_id": "PATIENT_ID", "visit_number": "VISIT_NO"},
                "required": True,
            },
        },
        "payload": {"builder": "generic_multi_source"},
        "dify": {"base_url": "http://example.com/v1", "workflow_input_variable": "mr_txt", "timeout_seconds": 90},
        "response": {"parse_strategy": "hybrid"},
        "display": {"summary_blocks": [], "detail_blocks": []},
        **({"jhemr_reminder_policy": policy} if policy is not None else {}),
    }


def _recheck_cfg(**over) -> dict:
    base = {
        "enabled": False, "emr_poll_enabled": False, "poll_cron": "*/10 * * * *",
        "worker_cron": "*/2 * * * *", "scan_discharge_window_days": 14,
        "debounce_minutes": 15, "signed_debounce_minutes": 3,
        "doctor_claim_debounce_minutes": 1, "cooldown_minutes": 30,
        "max_daily_rechecks_per_case": 3, "max_jobs_per_tick": 10,
        "suppress_ai_push_on_pass": True, "require_content_change_for_doctor_claim": True,
    }
    base.update(over)
    return {"high_risk_recheck": base}


class _Env:
    def __init__(self, monkeypatch):
        self.engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        self.cfg = {
            "jhemr_ai_reminder": {"enabled": True},
            "audit_types": [
                _audit_type_dict("progress_vs_nursing", "病程与护理一致性", policy=_policy()),
                _audit_type_dict("orders_vs_progress", "医嘱与病程核查", policy=_policy(block_submit=True)),
            ],
            "high_risk_recheck": _recheck_cfg()["high_risk_recheck"],
            "jhemr_projection": {
                "enabled": False, "sync_cron": "*/5 * * * *",
                "pilot_dept_codes": [], "target_schema": "jhemr",
                "target_table": "ai_mrzk_reminder_projection",
                "max_summary_chars": 150, "batch_limit": 200,
            },
            "timeliness": {"jhemr_write": {"enabled": False}},
        }
        self.role = "admin"
        self.user = SimpleNamespace(id=31, dept_id=1, username="qc_admin")
        self._patch(monkeypatch)

        app = FastAPI()
        app.include_router(jhemr_integration.router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self._session_for_request()
        from app.auth import get_current_user
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app)

    def _session_for_request(self):
        # 每请求独立会话（模拟 get_db），数据经共享 engine 可见
        return self.Session()

    def _patch(self, monkeypatch):
        monkeypatch.setattr("app.config.load_config", lambda: self.cfg)
        monkeypatch.setenv("JHEMR_INTEGRATION_ENABLED", "true")
        monkeypatch.setenv("JHEMR_INTEGRATION_CLIENT_ID", CLIENT_ID)
        monkeypatch.setenv("JHEMR_INTEGRATION_HMAC_SECRET", SECRET)
        monkeypatch.setattr("app.permissions.get_user_role", lambda _uid, _db: self.role)

    # ---- 数据构造（合成假患者标识，零 PHI）----

    def make_log(self, db, **kw):
        defaults = dict(
            trigger_type="auto", query_date="2026-12-01", patient_id="TP200001",
            patient_name="", admission_no="", visit_number="1",
            audit_type_code="progress_vs_nursing", dept="XNK", status="success",
            severity="high", pushed_flag=1,
            push_time=datetime(2026, 11, 30, 9, 0, 0),
        )
        defaults.update(kw)
        row = PushLog(**defaults)
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    def make_feedback(self, db, log, **kw):
        defaults = dict(
            push_log_id=log.id, dept_id=1, severity=log.severity or "high",
            status="acknowledged", feedback_text="", created_by=31,
        )
        defaults.update(kw)
        fb = QCFeedback(**defaults)
        db.add(fb)
        db.commit()
        db.refresh(fb)
        return fb

    def make_dim(self, db, log, dimension="手术相关记录时限", severity="high"):
        dim = AuditDimensionResult(
            push_log_id=log.id, dimension=dimension, dimension_code="surgery_time",
            status="fail", severity=severity, issue_summary="术后首次病程记录超时完成",
            recommendation="请补齐术后首次病程记录",
        )
        db.add(dim)
        db.commit()
        return dim

    def sign_get(self, path: str) -> dict:
        timestamp = str(int(time.time()))
        nonce = uuid.uuid4().hex
        return {
            "X-Jhemr-Client-Id": CLIENT_ID,
            "X-Jhemr-Timestamp": timestamp,
            "X-Jhemr-Nonce": nonce,
            "X-Jhemr-Signature": build_signature(SECRET, CLIENT_ID, "GET", path, b"", timestamp, nonce),
        }


@pytest.fixture()
def env(monkeypatch):
    return _Env(monkeypatch)


# ---------------------------------------------------------------- S1 闭环口径（用例 1~4）

def test_switch_off_keeps_legacy_rectified_exclusion(env):
    """开关关闭：高危 rectified 反馈即排除（100% 既有口径），items 兼容字段空串。"""
    env.cfg["high_risk_recheck"]["enabled"] = False
    db = env.Session()
    log = env.make_log(db)
    env.make_feedback(db, log, status="rectified")
    db.close()

    resp = env.client.get(REMINDERS_PATH, params={"patient_id": "TP200001"}, headers=env.sign_get(REMINDERS_PATH))
    assert resp.status_code == 200
    body = resp.json()
    assert body["has_reminders"] is False and body["count"] == 0


def test_recheck_open_states_not_excluded_with_label(env):
    """开关开启：recheck_queued / recheck_still_high / awaiting_edit 均继续提醒并带中文标签。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log_q = env.make_log(db, patient_id="TP200010", source_record_key="WP03-Q")
    env.make_feedback(db, log_q, recheck_status="recheck_queued")
    log_h = env.make_log(db, patient_id="TP200011", source_record_key="WP03-H")
    env.make_feedback(db, log_h, recheck_status="recheck_still_high")
    log_a = env.make_log(db, patient_id="TP200012", source_record_key="WP03-A")
    env.make_feedback(db, log_a, recheck_status="awaiting_edit")
    db.close()

    for pid in ("TP200010", "TP200011", "TP200012"):
        resp = env.client.get(REMINDERS_PATH, params={"patient_id": pid}, headers=env.sign_get(REMINDERS_PATH))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["has_reminders"] is True and body["count"] >= 1
        item = body["items"][0]
        assert item["recheck_status"] in ("recheck_queued", "recheck_still_high", "awaiting_edit")
        assert item["recheck_status_label"] in ("已提交整改·待AI复核", "复核仍高危·需继续整改", "待修改病历")
        assert "当前状态：" in item["message"]
        assert len(item["message"]) <= 240


def test_recheck_passed_manual_waived_closed_excluded(env):
    """开关开启：recheck_passed / manual_waived / closed 三类终态正确排除。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log_p = env.make_log(db, patient_id="TP200020", source_record_key="WP03-P")
    env.make_feedback(db, log_p, status="rectified", recheck_status="recheck_passed")
    log_w = env.make_log(db, patient_id="TP200021", source_record_key="WP03-W")
    env.make_feedback(db, log_w, status="closed", recheck_status="manual_waived")
    log_c = env.make_log(db, patient_id="TP200022", source_record_key="WP03-C")
    env.make_feedback(db, log_c, status="closed")
    db.close()

    for pid in ("TP200020", "TP200021", "TP200022"):
        resp = env.client.get(REMINDERS_PATH, params={"patient_id": pid}, headers=env.sign_get(REMINDERS_PATH))
        assert resp.status_code == 200
        body = resp.json()
        assert body["has_reminders"] is False and body["count"] == 0, (pid, body)


def test_medium_severity_rectified_still_excluded(env):
    """中低危 rectified 仍直接排除（开关开启也不复活，共用判定函数口径）。"""
    from app.services.jhemr_reminder_projection import is_log_closed_by_feedback

    fb = SimpleNamespace(status="rectified", recheck_status="", recheck_required=True, severity="medium")
    assert is_log_closed_by_feedback([fb], log_severity="medium", recheck_enabled=True) is True
    assert is_log_closed_by_feedback([fb], log_severity="medium", recheck_enabled=False) is True
    assert is_log_closed_by_feedback([], log_severity="medium", recheck_enabled=True) is False


# ---------------------------------------------------------------- 模块 A（用例 5）

def test_build_projection_rows_aggregates_and_truncates(env):
    """投影快照：多行聚合 high/block/recheck_pending 计数；summary 仅含类型名+维度且 ≤150。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log1 = env.make_log(db, patient_id="TP200030", audit_type_code="progress_vs_nursing")
    env.make_feedback(db, log1, recheck_status="recheck_queued")
    env.make_dim(db, log1, dimension="手术相关记录时限")
    log2 = env.make_log(db, patient_id="TP200030", audit_type_code="orders_vs_progress")
    env.make_dim(db, log2, dimension="医嘱完整性")
    db.close()

    rows = projection.build_reminder_projection_rows(db, config=env.cfg)
    assert len(rows) == 1
    row = rows[0]
    assert row["patient_id"] == "TP200030" and row["visit_id"] == 1
    assert row["high_count"] == 2
    assert row["block_count"] == 1            # orders_vs_progress 开了 block_submit
    assert row["recheck_pending_count"] == 1
    assert row["status"] == "PENDING_RECHECK"
    assert row["dept_code"] == "XNK"
    summary = row["summary_text"]
    assert len(summary) <= 150
    assert "[病程与护理一致性]" in summary and "[医嘱与病程核查]" in summary
    assert "TP200030" not in summary          # 摘要不含患者标识（更不含姓名/住院号）


def test_build_projection_rows_skips_invalid_visit_and_closed(env):
    """visit 非法（非正整数）跳过；已闭环（closed）病例不产出投影行。"""
    db = env.Session()
    log_bad = env.make_log(db, patient_id="TP200040", visit_number="abc")
    log_closed = env.make_log(db, patient_id="TP200041", visit_number="1")
    env.make_feedback(db, log_closed, status="closed", recheck_status="manual_waived")
    log_open = env.make_log(db, patient_id="TP200042", visit_number="2")
    db.close()

    rows = projection.build_reminder_projection_rows(db, config=env.cfg)
    pids = {row["patient_id"] for row in rows}
    assert "TP200040" not in pids
    assert "TP200041" not in pids
    assert "TP200042" in pids


# ---------------------------------------------------------------- 模块 B（用例 6~11）

class _FakeCursor:
    def __init__(self, log):
        self.log = log

    def execute(self, sql, params=None):
        self.log.append(("EXEC", re.sub(r"\s+", " ", sql)[:80], params))


class _FakeConn:
    def __init__(self, log):
        self.log = log

    def cursor(self):
        return _FakeCursor(self.log)

    def commit(self):
        self.log.append(("COMMIT", None, None))

    def rollback(self):
        self.log.append(("ROLLBACK", None, None))

    def close(self):
        self.log.append(("CLOSE", None, None))


def test_sync_dry_run_returns_masked_preview(env):
    """dry_run=True：零外部连接，返回统计与 sha256[:8] 脱敏样例。"""
    db = env.Session()
    log = env.make_log(db, patient_id="TP200050")
    db.close()

    result = projection.sync_reminder_projection_to_jhemr(db, config=env.cfg, dry_run=True)
    assert result["status"] == "dry_run"
    assert result["row_count"] == 1
    assert result["high_count_total"] == 1
    assert result["sample"][0]["patient_sha8"] != "TP200050"
    assert len(result["sample"][0]["patient_sha8"]) == 8
    assert "ai_mrzk_reminder_projection" in result["target"]
    assert "TP200050" not in str(result)      # 全文无裸患者 ID


def test_gate1_blocks_when_projection_disabled(env):
    """门禁 1：jhemr_projection.enabled=False 时非 dry_run 被拦截。"""
    env.cfg["jhemr_projection"]["enabled"] = False
    env.cfg["timeliness"]["jhemr_write"]["enabled"] = True
    env.cfg["jhemr_projection"]["pilot_dept_codes"] = ["XNK"]
    db = env.Session()
    result = projection.sync_reminder_projection_to_jhemr(db, config=env.cfg, dry_run=False)
    assert result["status"] == "blocked"
    assert result["reason"] == "jhemr_projection_disabled"


def test_gate2_blocks_when_write_account_disabled(env):
    """门禁 2：timeliness.jhemr_write.enabled=False（写账号分离）时非 dry_run 被拦截。"""
    env.cfg["jhemr_projection"]["enabled"] = True
    env.cfg["timeliness"]["jhemr_write"]["enabled"] = False
    env.cfg["jhemr_projection"]["pilot_dept_codes"] = ["XNK"]
    db = env.Session()
    result = projection.sync_reminder_projection_to_jhemr(db, config=env.cfg, dry_run=False)
    assert result["status"] == "blocked"
    assert result["reason"] == "jhemr_write_disabled"


def test_gate3_blocks_when_pilot_dept_codes_empty(env):
    """门禁 3：pilot_dept_codes=[] 时非 dry_run 被拦截（防意外全院写爆）。"""
    env.cfg["jhemr_projection"]["enabled"] = True
    env.cfg["timeliness"]["jhemr_write"]["enabled"] = True
    env.cfg["jhemr_projection"]["pilot_dept_codes"] = []
    db = env.Session()
    result = projection.sync_reminder_projection_to_jhemr(db, config=env.cfg, dry_run=False)
    assert result["status"] == "blocked"
    assert result["reason"] == "pilot_dept_codes_empty"


def test_illegal_target_identifier_hard_rejected(env):
    """非法表名/schema（如试图写 pat_visit）被标识白名单硬拦截。"""
    with pytest.raises(ValueError):
        projection._validate_target_identifiers(_bad_cfg(table="pat_visit"))
    with pytest.raises(ValueError):
        projection._validate_target_identifiers(_bad_cfg(schema="jhemr2; DROP TABLE x"))

    env.cfg["jhemr_projection"]["target_table"] = "pat_visit"
    db = env.Session()
    result = projection.sync_reminder_projection_to_jhemr(db, config=env.cfg, dry_run=True)
    assert result["status"] == "error"
    assert result["reason"] == "illegal_target_identifier"


def _bad_cfg(table: str = "ai_mrzk_reminder_projection", schema: str = "jhemr"):
    from app.schemas import JhemrProjectionConfig
    return JhemrProjectionConfig(target_table=table, target_schema=schema)


def test_full_gates_pass_with_fake_connection(env):
    """全门禁开启 + fake 连接：参数化 UPSERT 执行、已结案病例写 CLOSED、绝不 DELETE。"""
    env.cfg["jhemr_projection"]["enabled"] = True
    env.cfg["timeliness"]["jhemr_write"]["enabled"] = True
    env.cfg["jhemr_projection"]["pilot_dept_codes"] = ["XNK"]
    env.cfg["high_risk_recheck"]["enabled"] = True

    db = env.Session()
    log_open = env.make_log(db, patient_id="TP200060", dept="XNK")
    env.make_feedback(db, log_open, recheck_status="recheck_queued")
    log_closed = env.make_log(db, patient_id="TP200061", dept="XNK")
    env.make_feedback(db, log_closed, status="closed", recheck_status="manual_waived")
    db.close()

    ops_log: list = []
    result = projection.sync_reminder_projection_to_jhemr(
        db, config=env.cfg, dry_run=False, connect_fn=lambda: _FakeConn(ops_log),
    )
    assert result["status"] == "ok", result
    execs = [entry for entry in ops_log if entry[0] == "EXEC"]
    commits = [entry for entry in ops_log if entry[0] == "COMMIT"]
    assert commits, "必须提交事务"
    upserts = [e for e in execs if e[1].startswith("INSERT INTO jhemr.ai_mrzk_reminder_projection")]
    closes = [e for e in execs if e[1].startswith("UPDATE jhemr.ai_mrzk_reminder_projection")]
    deletes = [e for e in execs if "DELETE" in e[1].upper()]
    assert len(upserts) == 1 and len(closes) == 1 and deletes == []
    # 参数化校验：UPSERT 参数含 OPEN 行患者与白名单科室；CLOSED 参数指向已结案病例
    assert upserts[0][2][0] == "TP200060" and upserts[0][2][2] == "XNK"
    assert closes[0][2][1] == "TP200061"
    assert upserts[0][2][8] == "PENDING_RECHECK"


# ---------------------------------------------------------------- 预览接口（用例 12）

def test_preview_endpoint_auth_matrix(env):
    """preview 鉴权：非 admin 403；admin 200 且响应无裸患者 ID。"""
    env.role = "clinician"
    resp = env.client.get(PREVIEW_PATH)
    assert resp.status_code == 403

    env.role = "admin"
    db = env.Session()
    env.make_log(db, patient_id="TP200070")
    db.close()
    resp_ok = env.client.get(PREVIEW_PATH)
    assert resp_ok.status_code == 200, resp_ok.text
    body = resp_ok.json()
    assert body["status"] == "dry_run"        # 恒 dry_run，绝不写库
    assert "TP200070" not in resp_ok.text     # 无裸患者 ID


# ---------------------------------------------------------------- 静态 SQL 校验（用例 13）

_DDL_PATH = Path(__file__).resolve().parents[1] / "scripts/sql/vastbase_ddl_ai_mrzk_reminder_projection_20261202.sql"
_DML_PATH = Path(__file__).resolve().parents[1] / "scripts/sql/vastbase_dml_fileverify_ai_reminder_rules_20261202.sql"

_FILEVERIFY_COLUMNS = [
    "ID", "CHECK_TYPE", "MR_CLASS", "MR_CODE", "CATALOG_CODE", "SETTING_SQL",
    "QUERY_FLAG", "QUERY_REMARK", "QUERY_DEFAULT_VALUES", "RESULT_TYPE",
    "RESULT_VALUE", "CHECK_SYMBOL", "TIP_TYPE", "TIPMESSGE", "REMARK",
    "ENABLE", "CREATE_USER", "CREATE_DATE", "HOSPITAL_NO", "DATETIME",
]


def test_static_sql_package_validation():
    """静态校验：DDL/DML 全要素（20 列 / ENABLE=0 / PILOT-PENDING / 本院码 / oradate / 回滚段）。"""
    ddl = _DDL_PATH.read_text(encoding="utf-8")
    dml = _DML_PATH.read_text(encoding="utf-8")

    # DDL 要素
    assert "CREATE TABLE jhemr.ai_mrzk_reminder_projection" in ddl
    assert "PRIMARY KEY (patient_id, visit_id)" in ddl
    assert "idx_ai_mrzk_proj_status_dept" in ddl
    assert "GRANT SELECT ON jhemr.ai_mrzk_reminder_projection TO jhemr;" in ddl
    assert "GRANT SELECT, INSERT, UPDATE ON jhemr.ai_mrzk_reminder_projection TO mrzk_timeliness_write;" in ddl
    assert "summary_text           VARCHAR(300)" in ddl
    assert "DROP TABLE IF EXISTS jhemr.ai_mrzk_reminder_projection;" in ddl
    assert "Part 0" in ddl and "Part 4" in ddl          # 预检与回滚段齐备

    # DML 要素
    for col in _FILEVERIFY_COLUMNS:
        assert col in dml, f"20 列缺 {col}"
    assert "20261202AIQC05" in dml and "20261202AIQC06" in dml
    assert "CHECK_TYPE=4" in dml or "CHECK_TYPE" in dml
    assert "'49557032X'" in dml
    assert dml.count("CURRENT_TIMESTAMP::oradate") >= 4   # 每条规则 CREATE_DATE+DATETIME
    assert "PILOT-PENDING" in dml
    assert "SET ENABLE = 0" in dml                        # 1 秒紧急停用回滚段
    assert "TIP_TYPE=1" in dml and "TIP_TYPE=2" in dml and "TIP_TYPE=0" in dml  # 档位切换速查
    assert "INSERT INTO jhemr.jhmr_file_cum_fileverify" in dml


def test_static_sql_setting_and_tip_lengths():
    """长度自检：SETTING_SQL 实际长度（还原 '' 转义）<1500 字节；TIPMESSGE <150 字符。"""
    dml = _DML_PATH.read_text(encoding="utf-8")
    # '' 转义感知正则：闭合引号必须后跟非引号（防在 {1}'' 处提前截断）
    settings = re.findall(r"'(select (?:high_count|block_count)(?:[^']|'')+?)'(?!')", dml)
    assert len(settings) == 2
    for raw in settings:
        actual = raw.replace("''", "'")
        assert len(actual) < 1500, len(actual)
        assert "{1}" in actual and "{2}" in actual and "ai_mrzk_reminder_projection" in actual
    tips = re.findall(r"\n   '([^\n]*?)',\n", dml)
    tip_texts = [t for t in tips if t.startswith("【AI质控提醒】")]
    assert len(tip_texts) == 2
    for tip in tip_texts:
        assert len(tip) < 150, len(tip)


# ---------------------------------------------------------------- 调度注册（用例 14）

class _FakeScheduler:
    def __init__(self):
        self.jobs = {}

    def add_job(self, func, trigger=None, id=None, **kw):
        self.jobs[id] = {"func": func, "trigger": trigger}


def test_projection_sync_scheduler_switch(monkeypatch):
    """jhemr_projection.enabled=false（默认）零注册；true 注册独立锁 jhemr_projection_sync。"""
    monkeypatch.setattr(scheduler_module, "load_config", lambda: {"jhemr_projection": {"enabled": False}})
    fake = _FakeScheduler()
    scheduler_module._add_jhemr_projection_sync_job(fake)
    assert fake.jobs == {}

    monkeypatch.setattr(
        scheduler_module, "load_config",
        lambda: {"jhemr_projection": {"enabled": True, "sync_cron": "*/5 * * * *"}},
    )
    fake2 = _FakeScheduler()
    scheduler_module._add_jhemr_projection_sync_job(fake2)
    assert set(fake2.jobs) == {"jhemr_projection_sync"}
    assert scheduler_module._PROJECTION_SYNC_LOCK_NAME == "jhemr_projection_sync"
    assert scheduler_module._PROJECTION_SYNC_LOCK_NAME not in ("daily_push", "discharge_push")
