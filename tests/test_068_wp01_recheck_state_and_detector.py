# -*- coding: utf-8 -*-
"""068 WP01：高危整改复核状态机、EMR 修改只读探测与双库迁移测试。

覆盖（PROMPT-WP01 S5 要求 ≥14 用例）：
- 开关关闭（默认 enabled=False）四入口 100% 零回归；
- 开关开启 + 中低危直闭环不建复核任务；
- 开关开启 + 高危三入口统一转 recheck_queued（含 PUT 防绕过拦截）；
- 幂等入队与防抖提前/顺延；人工豁免权限（403/200）与参数校验（422）；
- mr_text 归一化哈希稳定性；EMR 探测双闸/命中防抖窗/未命中与终态排除/分批；
- SQLite 老库 qc_feedback 迁移 + _verify_required_schema。

测试全程使用 tmp_path 隔离 SQLite，零生产写入、零 PHI（患者标识均为合成假数据）。
"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.database import Base
import app.models as models
from app import database as database_module
from app.routers import qc_feedback as qc_feedback_module
from app.routers import patient_qc as patient_qc_module
from app.routers import mobile_timeliness as mobile_module
from app.services import high_risk_recheck_policy as policy
from app.services.emr_edit_detector import detect_emr_edits_for_open_high_risk


# ---------------------------------------------------------------- 夹具与工具

def _default_cfg(**over) -> dict:
    """PROMPT-00 §三 统一配置段（默认全关）。"""
    base = {
        "enabled": False,
        "emr_poll_enabled": False,
        "poll_cron": "*/10 * * * *",
        "worker_cron": "*/2 * * * *",
        "scan_discharge_window_days": 14,
        "debounce_minutes": 15,
        "signed_debounce_minutes": 3,
        "doctor_claim_debounce_minutes": 1,
        "cooldown_minutes": 30,
        "max_daily_rechecks_per_case": 3,
        "max_jobs_per_tick": 10,
        "suppress_ai_push_on_pass": True,
        "require_content_change_for_doctor_claim": True,
    }
    base.update(over)
    return {"high_risk_recheck": base}


class _Env:
    """单用例隔离环境：临时 SQLite + TestClient + 可切换配置/身份。"""

    def __init__(self, monkeypatch, tmp_path):
        self.engine = create_engine(f"sqlite:///{tmp_path / 'wp01.db'}")
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.cfg = _default_cfg()
        self.role = "clinician"                      # 当前用户角色
        self.perms = {"view_feedback", "create_feedback", "edit_feedback"}
        self.user = SimpleNamespace(id=11, dept_id=1, username="doc01")
        self._patch(monkeypatch)

        db = self.Session()
        db.add(models.Department(id=1, name="心内科", code="XNK"))
        db.add(models.Department(id=2, name="呼吸内科", code="HNK"))
        db.commit()
        db.close()

        app = FastAPI()
        app.include_router(qc_feedback_module.router, prefix="/api/qc/feedback")
        app.include_router(patient_qc_module.router, prefix="/api/patient-qc")
        app.include_router(mobile_module.router)

        def _override_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[__import__("app.database", fromlist=["get_db"]).get_db] = _override_db
        from app.auth import get_current_user

        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[mobile_module.require_mobile_view] = lambda: self.user
        self.client = TestClient(app)

    def _patch(self, monkeypatch):
        monkeypatch.setattr(qc_feedback_module, "load_config", lambda: self.cfg)
        monkeypatch.setattr("app.config.load_config", lambda: self.cfg)  # 函数内延迟导入路径
        monkeypatch.setattr(qc_feedback_module, "get_user_role", lambda _uid, _db: self.role)
        monkeypatch.setattr(qc_feedback_module, "get_user_permissions", lambda _uid, _db: set(self.perms))
        monkeypatch.setattr(patient_qc_module, "get_user_role", lambda _uid, _db: self.role)
        monkeypatch.setattr(mobile_module, "_is_his_virtual", lambda _user: False)
        monkeypatch.setattr(mobile_module, "_can_submit_ai_qc_feedback", lambda _db, _user: True)
        monkeypatch.setattr(mobile_module, "_mobile_ai_qc_dept_names", lambda _db, _user: None)

    # ---- 数据构造（合成假患者标识，零 PHI）----

    def make_push_log(self, db, **kw):
        defaults = dict(
            trigger_type="auto",
            query_date="2026-12-01",
            patient_id="TP000001",
            patient_name="",
            admission_no="",
            visit_number="1",
            audit_type_code="progress",
            dept="心内科",
            status="success",
            severity="high",
            pushed_flag=1,
            mr_text="入院记录与病程记录正文，用于归一化哈希验证。",
            push_time=datetime.now() - timedelta(hours=2),
        )
        defaults.update(kw)
        row = models.PushLog(**defaults)
        db.add(row)
        db.commit()
        db.refresh(row)
        db.expunge(row)  # 脱离 session：后续 commit 不再使其 expire，close 后仍可安全读属性
        return row

    def make_feedback(self, db, log, **kw):
        defaults = dict(
            push_log_id=log.id,
            dept_id=1,
            severity=log.severity or "high",
            status="pending",
            feedback_text="",
            created_by=11,
        )
        defaults.update(kw)
        fb = models.QCFeedback(**defaults)
        db.add(fb)
        db.commit()
        db.refresh(fb)
        db.expunge(fb)
        return fb

    def job_count(self, db) -> int:
        return db.query(models.QCRecheckJob).count()


@pytest.fixture()
def env(monkeypatch, tmp_path):
    return _Env(monkeypatch, tmp_path)


# ---------------------------------------------------------------- 用例 1/2：开关关闭零回归

def test_switch_off_rectify_and_put_zero_regression(env):
    """开关关闭（默认）：高危 /rectify 与 PUT 均 100% 保持既有直闭环，零复核任务。"""
    db = env.Session()
    log = env.make_push_log(db, severity="high")
    fb = env.make_feedback(db, log, status="pending")
    fb_id, log_id = fb.id, log.id
    db.close()

    r = env.client.post(f"/api/qc/feedback/{fb_id}/rectify", json={"rectification_text": "已核对并修正"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "rectified"
    assert body["suppress_ai_push"] is True
    assert body["recheck_required"] is False
    assert body["recheck_status"] == ""

    db = env.Session()
    assert env.job_count(db) == 0
    log2 = env.make_push_log(db, patient_id="TP000002")
    fb2 = env.make_feedback(db, log2, status="acknowledged")
    fb2_id = fb2.id
    db.close()

    r2 = env.client.put(f"/api/qc/feedback/{fb2_id}", json={"status": "rectified"})
    assert r2.status_code == 200
    assert r2.json()["status"] == "rectified"
    db = env.Session()
    assert env.job_count(db) == 0
    hist = db.query(models.QCFeedbackHistory).filter_by(feedback_id=fb2_id).all()
    assert any(h.new_status == "rectified" for h in hist)
    db.close()


def test_switch_off_quick_action_and_mobile_zero_regression(env):
    """开关关闭：quick-action 与手机端 feedback 高危仍直闭环（零回归）。"""
    db = env.Session()
    log1 = env.make_push_log(db, patient_id="TP000003")
    log2 = env.make_push_log(db, patient_id="TP000004")
    db.close()

    r = env.client.post(
        "/api/patient-qc/feedback/quick-action",
        json={"push_log_id": log1.id, "action": "rectified", "reason": "已整改"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["message"] == "已标记整改完成"
    assert body["data"]["recheck_queued"] is False

    r2 = env.client.post(
        "/api/mobile/timeliness/ai-qc/feedback",
        json={"push_log_id": log2.id, "action": "rectified", "reason": "已整改"},
    )
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["ok"] is True
    assert body2["status"] == "rectified"
    assert body2["recheck_queued"] is False

    db = env.Session()
    assert env.job_count(db) == 0
    fb = db.query(models.QCFeedback).filter_by(push_log_id=log1.id).first()
    assert fb is not None and fb.status == "rectified" and fb.suppress_ai_push is True
    db.close()


# ---------------------------------------------------------------- 用例 3：中低危直闭环

def test_enabled_medium_severity_direct_close_no_job(env):
    """开关开启 + 中危：/rectify 与 quick-action 仍直闭环，不建复核任务。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log1 = env.make_push_log(db, patient_id="TP000005", severity="medium")
    log2 = env.make_push_log(db, patient_id="TP000006", severity="medium")
    fb = env.make_feedback(db, log1, severity="medium")
    fb_id = fb.id
    db.close()

    r = env.client.post(f"/api/qc/feedback/{fb_id}/rectify", json={"rectification_text": "已整改"})
    assert r.status_code == 200
    assert r.json()["status"] == "rectified"
    assert r.json()["suppress_ai_push"] is True

    r2 = env.client.post(
        "/api/patient-qc/feedback/quick-action",
        json={"push_log_id": log2.id, "action": "rectified", "reason": "已整改"},
    )
    assert r2.status_code == 200
    assert r2.json()["data"]["recheck_queued"] is False

    db = env.Session()
    assert env.job_count(db) == 0
    db.close()


# ---------------------------------------------------------------- 用例 4/5：高危状态机

def test_enabled_high_risk_rectify_queues_recheck(env):
    """开关开启 + 高危：/rectify 不置 rectified/suppress，转 acknowledged + recheck_queued 并建任务。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db, severity="high")
    fb = env.make_feedback(db, log, status="pending")
    fb_id = fb.id
    db.close()

    r = env.client.post(f"/api/qc/feedback/{fb_id}/rectify", json={"rectification_text": "已修改病历"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "acknowledged"
    assert body["recheck_status"] == "recheck_queued"
    assert body["recheck_status_label"] == "已提交整改·待AI复核"
    assert body["recheck_required"] is True
    assert body["suppress_ai_push"] is False

    db = env.Session()
    jobs = db.query(models.QCRecheckJob).all()
    assert len(jobs) == 1
    job = jobs[0]
    assert job.trigger_source == "doctor_claim"
    assert job.status == "pending"
    assert job.patient_id == "TP000001"
    assert job.before_severity == "high"
    assert job.before_content_hash != ""          # mr_text 已加载，指纹落库
    assert job.eligible_after > datetime.now()    # 防抖未到期
    hist = db.query(models.QCFeedbackHistory).filter_by(feedback_id=fb_id).all()
    assert any(h.change_reason == "高危问题已提交整改，已进入定向AI复核队列" for h in hist)
    db.close()


def test_enabled_high_risk_put_rectified_bypass_blocked(env):
    """开关开启 + 高危：PUT 直接改 rectified 被状态机拦截转 recheck_queued（防绕过）。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db, patient_id="TP000007")
    fb = env.make_feedback(db, log, status="acknowledged")
    fb_id = fb.id
    db.close()

    r = env.client.put(f"/api/qc/feedback/{fb_id}", json={"status": "rectified"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "acknowledged"
    assert body["recheck_status"] == "recheck_queued"
    assert body["suppress_ai_push"] is False

    db = env.Session()
    assert env.job_count(db) == 1
    db.close()


def test_enabled_high_risk_quick_action_and_mobile_queue(env):
    """开关开启 + 高危：quick-action 与手机端提交整改均统一转 recheck_queued（幂等单任务）。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db, patient_id="TP000008")
    db.close()

    r = env.client.post(
        "/api/patient-qc/feedback/quick-action",
        json={"push_log_id": log.id, "action": "rectified", "reason": "已补充病程记录"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["message"] == "已提交整改说明，高危问题已进入 AI 定向复核队列"
    assert body["data"]["recheck_queued"] is True
    assert body["data"]["recheck_status"] == "recheck_queued"

    r2 = env.client.post(
        "/api/mobile/timeliness/ai-qc/feedback",
        json={"push_log_id": log.id, "action": "rectified", "reason": "再次补充"},
    )
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["ok"] is True
    assert body2["recheck_queued"] is True
    assert body2["recheck_status"] == "recheck_queued"
    assert body2["status_label"] == "已提交整改·待AI复核"

    db = env.Session()
    assert env.job_count(db) == 1  # 幂等：两入口只建 1 个活动任务
    fb = db.query(models.QCFeedback).filter_by(push_log_id=log.id).first()
    assert fb.status == "acknowledged" and fb.recheck_status == "recheck_queued"
    assert fb.suppress_ai_push is False
    db.close()


# ---------------------------------------------------------------- 用例 6：幂等入队与防抖

def test_enqueue_idempotent_and_doctor_claim_pulls_forward(env):
    """同病例重复入队不建重复任务；debouncing 收到医生声明时 eligible_after 正确提前。"""
    cfg = _default_cfg(enabled=True)["high_risk_recheck"]
    db = env.Session()
    log = env.make_push_log(db, patient_id="TP000009")
    fb = env.make_feedback(db, log)
    before = datetime.now()

    job1, created1 = policy.enqueue_recheck_job(
        db, push_log=log, feedback=fb, trigger_source="emr_edit_poll",
        emr_last_modify_at=datetime.now() - timedelta(minutes=5),
        debounce_minutes=cfg["debounce_minutes"], config=env.cfg,
    )
    assert created1 is True
    first_eligible = job1.eligible_after
    assert timedelta(seconds=14 * 60) <= (first_eligible - before) <= timedelta(seconds=16 * 60)

    job2, created2 = policy.enqueue_recheck_job(
        db, push_log=log, feedback=fb, trigger_source="doctor_claim", config=env.cfg,
    )
    assert created2 is False and job2.id == job1.id
    assert job2.eligible_after <= first_eligible  # 医生声明把防抖从 15m 提前到 1m
    assert timedelta(seconds=0) <= (job2.eligible_after - datetime.now()) <= timedelta(seconds=2 * 60)

    job3, created3 = policy.enqueue_recheck_job(
        db, push_log=log, feedback=fb, trigger_source="emr_edit_poll",
        emr_last_modify_at=datetime.now(), debounce_minutes=cfg["debounce_minutes"], config=env.cfg,
    )
    assert created3 is False and job3.id == job1.id
    assert job3.eligible_after >= job2.eligible_after  # EMR 新修改再顺延
    assert db.query(models.QCRecheckJob).count() == 1
    db.close()


# ---------------------------------------------------------------- 用例 7/8：人工豁免

def test_waive_permission_doctor_403_and_approver_200(env):
    """豁免权限：普通医生 403；具备 approve_feedback 的质科管理员 200 并取消挂起任务。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db, patient_id="TP000010")
    fb = env.make_feedback(db, log)
    fb_id = log.id
    db.close()

    # 医生先提交整改（进复核队列，产生 pending 任务）
    r = env.client.post(f"/api/qc/feedback/{fb_id}/rectify", json={"rectification_text": "已修改"})
    assert r.status_code == 200
    db = env.Session()
    assert env.job_count(db) == 1
    db.close()

    # 普通医生（无 approve_feedback）→ 403
    r_doc = env.client.post(f"/api/qc/feedback/{fb_id}/waive", json={"reason": "经核对属于误报"})
    assert r_doc.status_code == 403

    # 质科管理员 → 200，closed + manual_waived，挂起任务 cancelled
    env.role = "admin"
    env.perms = {"approve_feedback"}
    r_admin = env.client.post(f"/api/qc/feedback/{fb_id}/waive", json={"reason": "经复核属规则误报，予以豁免"})
    assert r_admin.status_code == 200, r_admin.text
    body = r_admin.json()
    assert body["status"] == "closed"
    assert body["recheck_status"] == "manual_waived"
    assert body["recheck_status_label"] == "质控科人工豁免"
    assert body["suppress_ai_push"] is True
    assert "人工豁免" in body["rectification_text"]

    db = env.Session()
    job = db.query(models.QCRecheckJob).first()
    assert job.status == "cancelled" and job.finished_at is not None
    hist = db.query(models.QCFeedbackHistory).filter_by(feedback_id=fb_id).order_by(models.QCFeedbackHistory.id.desc()).first()
    assert hist.new_status == "closed" and "豁免" in hist.change_reason
    db.close()


def test_waive_reason_too_short_returns_422(env):
    """豁免参数校验：理由不足 4 字返回 422。"""
    db = env.Session()
    log = env.make_push_log(db, patient_id="TP000011")
    fb = env.make_feedback(db, log)
    fb_id = fb.id
    db.close()
    env.role = "admin"
    env.perms = {"approve_feedback"}
    r = env.client.post(f"/api/qc/feedback/{fb_id}/waive", json={"reason": "误报"})
    assert r.status_code == 422


# ---------------------------------------------------------------- 用例 9：归一化哈希

def test_compute_normalized_mr_hash_stability():
    """CRLF/LF/尾随空格归一化一致；实质文字修改哈希变化；空值返回空串。"""
    h_crlf = policy.compute_normalized_mr_hash("第一段\r\n第二段  ")
    h_lf = policy.compute_normalized_mr_hash("第一段\n第二段")
    h_pad = policy.compute_normalized_mr_hash("  第一段\n\n第二段\n")
    assert h_crlf == h_lf == h_pad
    assert len(h_crlf) == 64
    assert policy.compute_normalized_mr_hash("第一段变体\r\n第二段  ") != h_crlf
    assert policy.compute_normalized_mr_hash("") == ""
    assert policy.compute_normalized_mr_hash(None) == ""
    assert policy.compute_normalized_mr_hash("   \r\n  ") == ""


# ---------------------------------------------------------------- 用例 10：探测双闸

def test_detector_disabled_skips_without_listing(env):
    """探测双闸：任一开关关闭直接跳过，不调用 list_files_fn。"""
    calls = []

    def _spy(_batch):
        calls.append(_batch)
        return []

    cfg_off = _default_cfg(enabled=False, emr_poll_enabled=True)
    r1 = detect_emr_edits_for_open_high_risk(env.Session(), config=cfg_off, list_files_fn=_spy)
    assert r1["skipped"] is True and r1["reason"] == "disabled"
    cfg_poll_off = _default_cfg(enabled=True, emr_poll_enabled=False)
    r2 = detect_emr_edits_for_open_high_risk(env.Session(), config=cfg_poll_off, list_files_fn=_spy)
    assert r2["skipped"] is True
    assert calls == []


# ---------------------------------------------------------------- 用例 11/12：探测命中与防抖窗

def _pair_file(pid, vid, modify, sign=None):
    return {
        "patient_id": pid,
        "visit_id": vid,
        "last_modify_date_time": modify,
        "first_mr_sign_date_time": sign,
    }


def test_detector_edit_detected_with_debounce_windows(env):
    """命中修改：更新 feedback→edit_detected；未首签 15m / 已首签 3m 差异化防抖。"""
    cfg = _default_cfg(enabled=True, emr_poll_enabled=True)
    fixed_now = datetime.now()
    db = env.Session()
    log_a = env.make_push_log(db, patient_id="TP000020", push_time=fixed_now - timedelta(hours=1))
    log_b = env.make_push_log(db, patient_id="TP000021", push_time=fixed_now - timedelta(hours=1))
    fb_a = env.make_feedback(db, log_a)
    fb_b = env.make_feedback(db, log_b)
    db.close()

    files = [
        # 病例 A：推送后修改且无新首签 → debounce 15m
        _pair_file("TP000020", "1", fixed_now - timedelta(minutes=30), sign=fixed_now - timedelta(hours=2)),
        # 病例 B：推送后修改且出现新首签 → signed debounce 3m
        _pair_file("TP000021", "1", fixed_now - timedelta(minutes=20), sign=fixed_now - timedelta(minutes=40)),
    ]

    def _list(batch):
        want = {p for p, _ in batch}
        return [f for f in files if f["patient_id"] in want]

    summary = detect_emr_edits_for_open_high_risk(env.Session(), config=cfg, list_files_fn=_list, now=fixed_now)
    assert summary["skipped"] is False
    assert summary["scanned_cases"] == 2
    assert summary["edits_detected"] == 2
    assert summary["jobs_enqueued"] == 2

    db = env.Session()
    fb_a_row = db.get(models.QCFeedback, fb_a.id)
    fb_b_row = db.get(models.QCFeedback, fb_b.id)
    assert fb_a_row.recheck_status == "edit_detected"
    assert fb_b_row.recheck_status == "edit_detected"
    assert fb_a_row.source_edit_detected_at == fixed_now - timedelta(minutes=30)
    assert fb_a_row.recheck_required is True
    jobs = {j.patient_id: j for j in db.query(models.QCRecheckJob).all()}
    assert set(jobs) == {"TP000020", "TP000021"}
    for pid, expect_min in (("TP000020", 15), ("TP000021", 3)):
        delta = (jobs[pid].eligible_after - datetime.now()).total_seconds() / 60
        assert expect_min - 1 <= delta <= expect_min + 1, (pid, delta)
        assert jobs[pid].trigger_source == "emr_edit_poll"
    db.close()


# ---------------------------------------------------------------- 用例 13：未修改/终态不入队

def test_detector_skips_unedited_and_terminal_cases(env):
    """未修改（last_modify<=push_time）与复核通过/人工豁免病例均不入队。"""
    cfg = _default_cfg(enabled=True, emr_poll_enabled=True)
    fixed_now = datetime.now()
    db = env.Session()
    log_unedited = env.make_push_log(db, patient_id="TP000030", push_time=fixed_now - timedelta(hours=1))
    env.make_feedback(db, log_unedited)
    log_passed = env.make_push_log(db, patient_id="TP000031", push_time=fixed_now - timedelta(hours=1))
    env.make_feedback(db, log_passed, recheck_status="recheck_passed", status="closed")
    log_open = env.make_push_log(db, patient_id="TP000032", push_time=fixed_now - timedelta(hours=1))
    env.make_feedback(db, log_open)
    db.close()

    files = [
        _pair_file("TP000030", "1", fixed_now - timedelta(hours=2)),   # 早于推送 → 未修改
        _pair_file("TP000031", "1", fixed_now - timedelta(minutes=10)),  # 有修改但已复核通过
        _pair_file("TP000032", "1", fixed_now - timedelta(minutes=10)),
    ]

    def _list(batch):
        want = {p for p, _ in batch}
        return [f for f in files if f["patient_id"] in want]

    summary = detect_emr_edits_for_open_high_risk(env.Session(), config=cfg, list_files_fn=_list, now=fixed_now)
    assert summary["edits_detected"] == 1
    assert summary["jobs_enqueued"] == 1

    db = env.Session()
    pids = {j.patient_id for j in db.query(models.QCRecheckJob).all()}
    assert pids == {"TP000032"}
    db.close()


# ---------------------------------------------------------------- 用例 14：>50 病例分批

def test_detector_batches_over_fifty_pairs(env):
    """51 个病例按 ≤50 对/批分 2 批查询，无报错。"""
    cfg = _default_cfg(enabled=True, emr_poll_enabled=True)
    fixed_now = datetime.now()
    db = env.Session()
    total = 51
    for i in range(total):
        env.make_push_log(db, patient_id=f"TPB{i:05d}", push_time=fixed_now - timedelta(hours=1))
    db.close()

    calls = []

    def _list(batch):
        calls.append(len(batch))
        # 全部命中修改
        return [
            _pair_file(pid, vid, fixed_now - timedelta(minutes=5))
            for pid, vid in batch
        ]

    summary = detect_emr_edits_for_open_high_risk(env.Session(), config=cfg, list_files_fn=_list, now=fixed_now)
    assert calls == [50, 1]
    assert summary["scanned_cases"] == 51
    assert summary["jobs_enqueued"] == 51

    db = env.Session()
    assert db.query(models.QCRecheckJob).count() == 51
    db.close()


# ---------------------------------------------------------------- 用例 15：老库迁移

def test_old_sqlite_migration_upgrades_qc_feedback(monkeypatch, tmp_path):
    """空缺 7 列的 SQLite 老 qc_feedback 表经迁移函数升级后列齐全且 _verify_required_schema 通过。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            """
            CREATE TABLE qc_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                push_log_id INTEGER NOT NULL,
                dept_id INTEGER NOT NULL,
                severity VARCHAR(10) DEFAULT 'medium',
                status VARCHAR(20) DEFAULT 'pending',
                assigned_to INTEGER,
                feedback_text TEXT DEFAULT '',
                rectification_text TEXT DEFAULT '',
                rectification_date DATETIME,
                created_by INTEGER NOT NULL,
                created_at DATETIME,
                updated_at DATETIME
            )
            """
        )
        conn.exec_driver_sql(
            "INSERT INTO qc_feedback (push_log_id, dept_id, created_by) VALUES (1, 1, 1)"
        )
    # 其余全部表按最新模型建（qc_recheck_job 由 create_all 创建）
    Base.metadata.create_all(bind=engine)

    monkeypatch.setattr(database_module, "engine", engine)
    database_module._migrate_qc_feedback_columns()

    insp = inspect(engine)
    cols = {c["name"] for c in insp.get_columns("qc_feedback")}
    need = {
        "recheck_required", "recheck_status", "source_edit_detected_at",
        "source_content_hash", "recheck_push_log_id", "recheck_attempts", "last_recheck_at",
    }
    assert need <= cols, f"迁移后仍缺列: {need - cols}"
    job_cols = {c["name"] for c in insp.get_columns("qc_recheck_job")}
    assert "eligible_after" in job_cols and "trigger_source" in job_cols
    fb_indexes = {i["name"] for i in insp.get_indexes("qc_feedback")}
    assert "idx_qc_feedback_recheck_status" in fb_indexes

    # 幂等：重复迁移不报错
    database_module._migrate_qc_feedback_columns()
    # 全库 Schema 自检通过（含 qc_feedback 新列与 qc_recheck_job 必选列）
    database_module._verify_required_schema()
