# -*- coding: utf-8 -*-
"""068 WP04：高危定向复跑全链路闭环 E2E（离线 SQLite + mock EMR + mock Dify，零外部调用）。

完整串跑（PROMPT-WP04 S3.1）：
高危入库 → ai-reminders 命中 → 投影 OPEN → 医生声明整改不放行（仍提醒）→
内容未变化复跑零 Dify 跳过（提醒仍在）→ EMR 实质修改探测入队 → 复跑降级自动结案
（superseded_by + rectified + recheck_passed）→ 提醒自动消除 → 投影不再 OPEN →
并行验证人工豁免权限矩阵（医生 403 / 质控科 200 → 提醒立即消除）。

患者标识均为合成假数据（零 PHI）。
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import AuditDimensionResult, PushLog, QCFeedback, QCRecheckJob
from app.routers import jhemr_integration
from app.routers import qc_feedback as qc_feedback_module
from app.routers.jhemr_integration import build_signature
from app.services import high_risk_recheck_runner as runner
from app.services.emr_edit_detector import detect_emr_edits_for_open_high_risk
from app.services.jhemr_reminder_projection import (
    build_reminder_projection_rows,
    sync_reminder_projection_to_jhemr,
)

CLIENT_ID = "jhemr-e2e"
SECRET = "e2e-hmac-secret"
REMINDERS_PATH = "/api/integrations/jhemr/ai-reminders"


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


def _audit_type_dict(code: str, name: str, *, policy: dict) -> dict:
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
        "jhemr_reminder_policy": policy,
    }


def _default_cfg() -> dict:
    return {
        "jhemr_ai_reminder": {"enabled": True},
        "audit_types": [
            _audit_type_dict("progress_vs_nursing", "病程与护理一致性", policy=_policy()),
        ],
        "high_risk_recheck": {
            "enabled": True, "emr_poll_enabled": True,
            "poll_cron": "*/10 * * * *", "worker_cron": "*/2 * * * *",
            "scan_discharge_window_days": 14, "debounce_minutes": 15,
            "signed_debounce_minutes": 3, "doctor_claim_debounce_minutes": 1,
            "cooldown_minutes": 30, "max_daily_rechecks_per_case": 3,
            "max_jobs_per_tick": 10, "suppress_ai_push_on_pass": True,
            "require_content_change_for_doctor_claim": True,
        },
        "jhemr_projection": {
            "enabled": False, "sync_cron": "*/5 * * * *", "pilot_dept_codes": [],
            "target_schema": "jhemr", "target_table": "ai_mrzk_reminder_projection",
            "max_summary_chars": 150, "batch_limit": 200,
        },
    }


class _RunSpy:
    """mock 定向复跑（Dify 替身）：记录调用次数，按脚本返回新 PushLog。"""

    def __init__(self, severity_script: dict):
        self.calls: list[str] = []
        self.severity_script = severity_script  # patient_id -> severity

    def __call__(self, db, *, push_log, audit_type, config):
        pid = str(push_log.patient_id or "")
        self.calls.append(pid)
        severity = self.severity_script.get(pid, "low")
        new_log = PushLog(
            trigger_type="manual", query_date=push_log.query_date,
            patient_id=push_log.patient_id, patient_name=push_log.patient_name,
            admission_no=push_log.admission_no, visit_number=push_log.visit_number,
            audit_type_code=push_log.audit_type_code, dept=push_log.dept,
            status="success", severity=severity, pushed_flag=1,
            mr_text=push_log.mr_text, push_time=datetime.now(),
        )
        db.add(new_log)
        db.flush()
        return new_log


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)

    cfg = _default_cfg()
    role = "clinician"
    perms = {"view_feedback", "edit_feedback"}
    user = SimpleNamespace(id=41, dept_id=1, username="doc_e2e")

    monkeypatch.setattr("app.config.load_config", lambda: cfg)
    monkeypatch.setattr(qc_feedback_module, "load_config", lambda: cfg)
    monkeypatch.setattr(qc_feedback_module, "get_user_role", lambda _uid, _db: role)
    monkeypatch.setattr(qc_feedback_module, "get_user_permissions", lambda _uid, _db: set(perms))
    monkeypatch.setenv("JHEMR_INTEGRATION_ENABLED", "true")
    monkeypatch.setenv("JHEMR_INTEGRATION_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("JHEMR_INTEGRATION_HMAC_SECRET", SECRET)
    # 审计类型 stub（离线：复核引擎按 code 取类型仅用于组合 mr_text，测试注入 fetch）
    from app.services import high_risk_recheck_runner as runner_module
    monkeypatch.setattr(
        runner_module, "_resolve_audit_type",
        lambda code: SimpleNamespace(code=str(code or "progress_vs_nursing"), payload={}, response={}, dify={}),
    )

    app = FastAPI()
    app.include_router(qc_feedback_module.router, prefix="/api/qc/feedback")
    app.include_router(jhemr_integration.router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: Session()
    from app.auth import get_current_user
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)

    holder = SimpleNamespace(
        engine=engine, Session=Session, cfg=cfg, client=client,
        role_ref=lambda: None,  # 占位：角色经可变 dict 切换
    )

    def set_role(new_role: str, new_perms: set[str]) -> None:
        nonlocal role, perms
        role = new_role
        perms = new_perms

    holder.set_role = set_role

    def sign(path: str) -> dict:
        timestamp = str(int(time.time()))
        nonce = uuid.uuid4().hex
        return {
            "X-Jhemr-Client-Id": CLIENT_ID,
            "X-Jhemr-Timestamp": timestamp,
            "X-Jhemr-Nonce": nonce,
            "X-Jhemr-Signature": build_signature(SECRET, CLIENT_ID, "GET", path, b"", timestamp, nonce),
        }

    holder.sign = sign

    def make_high_case(patient_id: str, mr_text: str, visit_number: str = "1") -> tuple[PushLog, QCFeedback]:
        db = Session()
        log = PushLog(
            trigger_type="auto", query_date="2026-12-01", patient_id=patient_id,
            patient_name="", admission_no="", visit_number=visit_number,
            audit_type_code="progress_vs_nursing", dept="XNK", status="success",
            severity="high", pushed_flag=1, mr_text=mr_text,
            push_time=datetime.now() - timedelta(hours=2),
        )
        db.add(log)
        db.commit()
        db.refresh(log)
        db.expunge(log)  # 脱离 session：close 后属性仍可安全读取（与 WP01 测试同模式）
        fb = QCFeedback(
            push_log_id=log.id, dept_id=1, severity="high", status="pending",
            feedback_text="", created_by=41,
        )
        db.add(fb)
        db.commit()
        db.refresh(fb)
        db.expunge(fb)
        db.close()
        return log, fb

    holder.make_high_case = make_high_case

    def reminders(patient_id: str) -> dict:
        resp = client.get(REMINDERS_PATH, params={"patient_id": patient_id}, headers=sign(REMINDERS_PATH))
        assert resp.status_code == 200, resp.text
        return resp.json()

    holder.reminders = reminders

    def consume_pending(patient_id: str, *, fetch_text: str, spy: _RunSpy) -> None:
        """把该病例待消费任务的防抖拨到到期后消费一轮。"""
        db = Session()
        jobs = (
            db.query(QCRecheckJob)
            .filter(QCRecheckJob.patient_id == patient_id, QCRecheckJob.status.in_(("pending", "debouncing")))
            .all()
        )
        for job in jobs:
            job.eligible_after = datetime.now() - timedelta(seconds=1)
        db.commit()
        summary = runner.run_pending_recheck_jobs(
            db, config=cfg, limit=10,
            fetch_mr_fn=lambda *a: fetch_text, run_single_push_fn=spy,
        )
        db.close()
        holder.last_summary = summary

    holder.consume_pending = consume_pending
    yield holder

ORIG_TEXT = "术前病程记录与护理记录存在时间矛盾，原文内容A。"
CHANGED_TEXT = "术后首次病程已补齐并修正时间，实质修改后的内容B。"


def test_full_closure_flow_and_waive_matrix(env):
    """全链路闭环：提醒命中 → 整改不放行 → 哈希去噪 → 实质修改复跑通过自动结案 → 提醒消除；
    并行验证人工豁免权限矩阵（医生 403 / 质控科 200 → 提醒立即消除）。"""
    # ── Step 1：高危入库（病例一走 AI 闭环，病例二走人工豁免对照）──
    log1, fb1 = env.make_high_case("TP300001", ORIG_TEXT)
    log2, fb2 = env.make_high_case("TP300002", ORIG_TEXT)
    assert log1.severity == "high" and env.cfg["high_risk_recheck"]["enabled"] is True
    assert env.cfg["high_risk_recheck"]["emr_poll_enabled"] is True
    assert env.cfg["jhemr_ai_reminder"]["enabled"] is True

    # ── Step 2：提醒命中 + 投影 OPEN ──
    body = env.reminders("TP300001")
    assert body["has_reminders"] is True and body["count"] == 1
    assert body["items"][0]["recheck_status"] == ""

    db = env.Session()
    rows = build_reminder_projection_rows(db, config=env.cfg)
    row1 = next((r for r in rows if r["patient_id"] == "TP300001"), None)
    assert row1 is not None
    assert row1["high_count"] == 1 and row1["status"] == "OPEN"
    db.close()

    # ── Step 3：医生声明整改 → 不放行（recheck_queued），提醒仍在 ──
    r = env.client.post(f"/api/qc/feedback/{fb1.id}/rectify", json={"rectification_text": "已修改病程"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "acknowledged"
    assert r.json()["recheck_status"] == "recheck_queued"

    body2 = env.reminders("TP300001")
    assert body2["has_reminders"] is True, "随便点已整改不能绕过提醒"
    assert body2["items"][0]["recheck_status"] == "recheck_queued"
    assert body2["items"][0]["recheck_status_label"] == "已提交整改·待AI复核"
    assert "当前状态：" in body2["items"][0]["message"]

    # ── Step 4：内容未变化复跑 → 零 Dify 消耗 skipped_unchanged，提醒仍在 ──
    spy4 = _RunSpy({})
    env.consume_pending("TP300001", fetch_text=ORIG_TEXT, spy=spy4)
    assert spy4.calls == [], "内容未变化时严禁调用 Dify"
    assert env.last_summary["skipped_unchanged"] == 1

    db = env.Session()
    job4 = db.query(QCRecheckJob).filter_by(patient_id="TP300001").order_by(QCRecheckJob.id.desc()).first()
    assert job4.status == "skipped_unchanged"
    fb1_row = db.get(QCFeedback, fb1.id)
    assert fb1_row.recheck_status == "awaiting_edit"
    assert fb1_row.status == "acknowledged"       # 不结案
    db.close()

    body3 = env.reminders("TP300001")
    assert body3["has_reminders"] is True

    # ── Step 5：EMR 实质修改探测 → 复跑 low → 自动结案 ──
    now = datetime.now()
    db = env.Session()
    log1_row = db.get(PushLog, log1.id)
    push_time = log1_row.push_time
    db.close()

    def _list_files(batch):
        return [
            {"patient_id": pid, "visit_id": vid,
             "last_modify_date_time": now.strftime("%Y-%m-%d %H:%M:%S"),
             "first_mr_sign_date_time": (push_time - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")}
            for pid, vid in batch
        ]

    db = env.Session()
    summary5 = detect_emr_edits_for_open_high_risk(db, config=env.cfg, list_files_fn=_list_files, now=now)
    db.close()
    assert summary5["edits_detected"] >= 1 and summary5["jobs_enqueued"] >= 1

    spy5 = _RunSpy({"TP300001": "low"})
    env.consume_pending("TP300001", fetch_text=CHANGED_TEXT, spy=spy5)
    assert spy5.calls == ["TP300001"], "实质修改后应真实定向复跑（1 次）"
    assert env.last_summary["passed"] == 1

    db = env.Session()
    job5 = (
        db.query(QCRecheckJob)
        .filter_by(patient_id="TP300001", status="passed")
        .order_by(QCRecheckJob.id.desc())
        .first()
    )
    assert job5 is not None and job5.new_push_log_id is not None and job5.after_severity == "low"
    log1_fresh = db.get(PushLog, log1.id)
    assert log1_fresh.superseded_by == job5.new_push_log_id and log1_fresh.superseded_at is not None
    fb1_fresh = db.get(QCFeedback, fb1.id)
    assert fb1_fresh.status == "rectified"
    assert fb1_fresh.recheck_status == "recheck_passed"
    assert fb1_fresh.recheck_push_log_id == job5.new_push_log_id
    assert fb1_fresh.rectification_date is not None
    assert fb1_fresh.suppress_ai_push is True
    db.close()

    # ── Step 6：提醒自动消除 + 投影不再 OPEN ──
    body6 = env.reminders("TP300001")
    assert body6["has_reminders"] is False and body6["count"] == 0

    db = env.Session()
    rows6 = build_reminder_projection_rows(db, config=env.cfg)
    db.close()
    assert all(r["patient_id"] != "TP300001" for r in rows6), "复跑通过结案后投影快照不得再有 OPEN 行"

    # ── Step 7：人工豁免权限矩阵（病例二）──
    body7 = env.reminders("TP300002")
    assert body7["has_reminders"] is True

    # 普通医生豁免 → 403
    env.set_role("clinician", {"view_feedback", "edit_feedback"})
    r_doc = env.client.post(f"/api/qc/feedback/{fb2.id}/waive", json={"reason": "经核对属于误报"})
    assert r_doc.status_code == 403

    # 质控科（approve_feedback）豁免 → 200 closed + manual_waived
    env.set_role("admin", {"approve_feedback"})
    r_admin = env.client.post(f"/api/qc/feedback/{fb2.id}/waive", json={"reason": "经质控科复核属于规则误报，予以豁免"})
    assert r_admin.status_code == 200, r_admin.text
    assert r_admin.json()["status"] == "closed"
    assert r_admin.json()["recheck_status"] == "manual_waived"

    body8 = env.reminders("TP300002")
    assert body8["has_reminders"] is False and body8["count"] == 0, "人工豁免后提醒应立即消除"

    # 投影 dry_run：全文无裸患者 ID（脱敏样例）
    db = env.Session()
    dry = sync_reminder_projection_to_jhemr(db, config=env.cfg, dry_run=True)
    db.close()
    assert dry["status"] == "dry_run"
    assert "TP300001" not in str(dry) and "TP300002" not in str(dry)


def test_switch_off_full_legacy_zero_regression(env):
    """总开关关闭：整改直闭环、提醒随之消除、投影空、零复核任务（既有行为端到端保持）。"""
    env.cfg["high_risk_recheck"]["enabled"] = False
    env.cfg["high_risk_recheck"]["emr_poll_enabled"] = False

    log, fb = env.make_high_case("TP300010", ORIG_TEXT)
    body = env.reminders("TP300010")
    assert body["has_reminders"] is True

    r = env.client.post(f"/api/qc/feedback/{fb.id}/rectify", json={"rectification_text": "已整改"})
    assert r.status_code == 200
    assert r.json()["status"] == "rectified"          # 既有直闭环
    assert r.json()["suppress_ai_push"] is True
    assert r.json()["recheck_status"] == ""

    db = env.Session()
    assert db.query(QCRecheckJob).count() == 0
    rows = build_reminder_projection_rows(db, config=env.cfg)
    db.close()
    assert all(row["patient_id"] != "TP300010" for row in rows)  # rectified 即投影排除

    body2 = env.reminders("TP300010")
    assert body2["has_reminders"] is False            # 既有口径：rectified 即消除

