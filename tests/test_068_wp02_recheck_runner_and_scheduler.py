# -*- coding: utf-8 -*-
"""068 WP02：高危定向 AI 复跑引擎、防抖配额、自动结案流水线与调度注册测试。

覆盖（PROMPT-WP02 S4 要求 ≥13 用例，全部离线 mock Dify 与 EMR，零外部网络）：
1. 内容哈希未变化 → 跳过 Dify（零调用），任务 skipped_unchanged，反馈回 awaiting_edit 不结案；
2. 内容变化 + 复跑降级 → superseded_by 指向新记录、任务 passed、反馈自动 rectified + recheck_passed；
3. 内容变化 + 仍高危 → 任务 still_high，反馈严禁 rectified（保持 acknowledged + recheck_still_high）；
4. 冷却窗口保护 → 顺延 debouncing，不调 Dify、不计失败；
5. 每日配额保护 → 第 4 次 skipped_quota，反馈 recheck_failed；
6. 管理员 manual_admin 绕过冷却；
7. 异常隔离 → 第 1 条 TimeoutError 落 failed，同滴答第 2 条正常 passed；
8. 已人工豁免/已结案/已被低危替代 → 挂起任务自动 cancelled；
9. replace_current + allow_rectified 穿透 push_skip_policy（rectified_suppressed 绕过 + 适配器构造验证）；
10. 调度注册开关矩阵（关=零注册 / 仅 worker / 双注册独立锁）；
11. API 权限矩阵（跨科 403 / 非管理员 403 / 开关关 409）；
12. 防抖期内任务不被提前消费；
13. 开关关闭 run_pending_recheck_jobs 直接 skipped=True 零消费；
14. recheck-now 医生申请（首建/幂等提前）与 manual_admin 触发源；
15. run-once 管理员受控消费返回汇总计数。

测试全程使用 tmp_path 隔离 SQLite，患者标识均为合成假数据（零 PHI）。
"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
import app.models as models
from app.routers import qc_feedback as qc_feedback_module
from app.services import high_risk_recheck_policy as policy
from app.services import high_risk_recheck_runner as runner
from app.services.push_skip_policy import get_skip_reason


# ---------------------------------------------------------------- 夹具与工具

def _default_cfg(**over) -> dict:
    """PROMPT-00 §三 统一配置段。"""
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
        self.engine = create_engine(f"sqlite:///{tmp_path / 'wp02.db'}")
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.cfg = _default_cfg()
        self.role = "clinician"
        self.perms = {"view_feedback", "edit_feedback"}
        self.user = SimpleNamespace(id=21, dept_id=1, username="doc02")
        self._patch(monkeypatch)

        db = self.Session()
        db.add(models.Department(id=1, name="心内科", code="XNK"))
        db.add(models.Department(id=2, name="呼吸内科", code="HNK"))
        db.commit()
        db.close()

        app = FastAPI()
        app.include_router(qc_feedback_module.router, prefix="/api/qc/feedback")

        def _override_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        import app.database as database_module
        app.dependency_overrides[database_module.get_db] = _override_db
        from app.auth import get_current_user
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app)

    def _patch(self, monkeypatch):
        monkeypatch.setattr(qc_feedback_module, "load_config", lambda: self.cfg)
        monkeypatch.setattr("app.config.load_config", lambda: self.cfg)
        monkeypatch.setattr(qc_feedback_module, "get_user_role", lambda _uid, _db: self.role)
        monkeypatch.setattr(qc_feedback_module, "get_user_permissions", lambda _uid, _db: set(self.perms))
        # 注入 stub 审计类型（离线：不读真实配置/数据库）
        monkeypatch.setattr(
            runner, "_resolve_audit_type",
            lambda code: SimpleNamespace(code=str(code or "progress"), payload={}, response={}, dify={}),
        )

    # ---- 数据构造（合成假患者标识，零 PHI）----

    def make_push_log(self, db, **kw):
        defaults = dict(
            trigger_type="auto",
            query_date="2026-12-01",
            patient_id="TP100001",
            patient_name="",
            admission_no="",
            visit_number="1",
            audit_type_code="progress",
            dept="心内科",
            status="success",
            severity="high",
            pushed_flag=1,
            mr_text="术前病程记录与术后记录原文，用于哈希对比。",
            push_time=datetime.now() - timedelta(hours=2),
        )
        defaults.update(kw)
        row = models.PushLog(**defaults)
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    def make_feedback(self, db, log, **kw):
        defaults = dict(
            push_log_id=log.id,
            dept_id=1,
            severity=log.severity or "high",
            status="acknowledged",
            feedback_text="",
            created_by=21,
        )
        defaults.update(kw)
        fb = models.QCFeedback(**defaults)
        db.add(fb)
        db.commit()
        db.refresh(fb)
        return fb

    def make_job(self, db, log, feedback, *, trigger_source="doctor_claim", eligible_now=True):
        """经 WP01 幂等入队后，把 eligible_after 拨到可消费时间。"""
        job, _created = policy.enqueue_recheck_job(
            db,
            push_log=log,
            feedback=feedback,
            trigger_source=trigger_source,
            config=self.cfg,
        )
        if eligible_now:
            job.eligible_after = datetime.now() - timedelta(seconds=1)
        db.commit()
        db.refresh(job)
        return job

    def make_executed_job(self, db, log, feedback, *, status="passed", minutes_ago=5):
        """构造一条当天已实际执行过 Dify 的历史任务（配额/冷却基准）。"""
        at = datetime.now() - timedelta(minutes=minutes_ago)
        job = models.QCRecheckJob(
            feedback_id=feedback.id if feedback is not None else None,
            original_push_log_id=log.id,
            patient_id=str(log.patient_id or ""),
            visit_number=str(log.visit_number or ""),
            audit_type_code=str(log.audit_type_code or ""),
            trigger_source="doctor_claim",
            status=status,
            before_severity="high",
            after_severity="medium" if status == "passed" else "high",
            eligible_after=at,
            created_at=at,
            started_at=at,
            finished_at=at,
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        return job


@pytest.fixture()
def env(monkeypatch, tmp_path):
    return _Env(monkeypatch, tmp_path)


class _RunSpy:
    """可编程 mock 定向推送：按 patient_id 决定行为，记录每次调用。"""

    def __init__(self, severity_by_case="medium", raise_for=None, set_supersede=False):
        self.calls = []
        self.severity_by_case = severity_by_case
        self.raise_for = raise_for or {}
        self.set_supersede = set_supersede

    def __call__(self, db, *, push_log, audit_type, config):
        pid = str(push_log.patient_id or "")
        self.calls.append(pid)
        if pid in self.raise_for:
            raise self.raise_for[pid]
        severity = self.severity_by_case if isinstance(self.severity_by_case, str) else self.severity_by_case[pid]
        new_log = models.PushLog(
            trigger_type="manual",
            query_date=push_log.query_date,
            patient_id=push_log.patient_id,
            patient_name=push_log.patient_name,
            admission_no=push_log.admission_no,
            visit_number=push_log.visit_number,
            audit_type_code=push_log.audit_type_code,
            dept=push_log.dept,
            status="success",
            severity=severity,
            pushed_flag=1,
            mr_text=push_log.mr_text,
            push_time=datetime.now(),
        )
        db.add(new_log)
        db.flush()
        if self.set_supersede:
            push_log.superseded_by = new_log.id
            push_log.superseded_at = datetime.now()
        return new_log


# ---------------------------------------------------------------- 用例 1：哈希去噪

def test_unchanged_content_skips_dify_and_back_to_awaiting_edit(env):
    """内容未变化：零 Dify 调用，任务 skipped_unchanged，反馈回 awaiting_edit 且不结案。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log, status="acknowledged", recheck_status="recheck_queued")
    job = env.make_job(db, log, fb)
    spy = _RunSpy()
    done = runner.process_one_recheck_job(
        db, job.id, config=env.cfg, fetch_mr_fn=lambda *a: log.mr_text, run_single_push_fn=spy,
    )
    db.commit()
    db.refresh(fb)
    assert spy.calls == []                        # 未消耗任何 Dify 算力
    assert done.status == "skipped_unchanged"
    assert "未检测到" in (done.error_message or "")
    assert done.finished_at is not None
    assert fb.status == "acknowledged"            # 不结案
    assert fb.recheck_status == "awaiting_edit"
    hist = db.query(models.QCFeedbackHistory).filter_by(feedback_id=fb.id).all()
    assert any("无实质变更" in (h.change_reason or "") for h in hist)
    db.close()


# ---------------------------------------------------------------- 用例 2：复跑通过自动结案

def test_content_changed_and_passed_auto_rectifies(env):
    """内容变化 + 复跑 medium：passed，superseded_by 回填，反馈自动 rectified + recheck_passed。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log, recheck_status="recheck_queued")
    job = env.make_job(db, log, fb)
    spy = _RunSpy(severity_by_case="medium", set_supersede=False)  # 适配器语义：由流水线幂等回填
    done = runner.process_one_recheck_job(
        db, job.id, config=env.cfg,
        fetch_mr_fn=lambda *a: "修改后的病程记录，内容已实质变化。",
        run_single_push_fn=spy,
    )
    db.commit()
    db.refresh(fb)
    db.refresh(log)
    assert spy.calls == [log.patient_id]
    assert done.status == "passed"
    new_id = done.new_push_log_id
    assert new_id is not None
    assert log.superseded_by == new_id and log.superseded_at is not None
    assert done.after_severity == "medium"
    assert fb.status == "rectified"
    assert fb.recheck_status == "recheck_passed"
    assert fb.recheck_push_log_id == new_id
    assert fb.recheck_attempts == 1
    assert fb.last_recheck_at is not None
    assert fb.rectification_date is not None
    assert fb.suppress_ai_push is True            # suppress_ai_push_on_pass 默认 True
    hist = db.query(models.QCFeedbackHistory).filter_by(feedback_id=fb.id).all()
    assert any("AI定向复核通过" in (h.change_reason or "") and h.new_status == "rectified" for h in hist)
    db.close()


# ---------------------------------------------------------------- 用例 3：仍为高危

def test_content_changed_but_still_high_keeps_open(env):
    """内容变化 + 复跑仍 high：任务 still_high，反馈严禁 rectified，保持 acknowledged + suppress=False。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log, status="acknowledged", recheck_status="recheck_queued")
    job = env.make_job(db, log, fb)
    spy = _RunSpy(severity_by_case="high", set_supersede=True)
    done = runner.process_one_recheck_job(
        db, job.id, config=env.cfg,
        fetch_mr_fn=lambda *a: "又改了一版，但仍存在高危不一致。",
        run_single_push_fn=spy,
    )
    db.commit()
    db.refresh(fb)
    db.refresh(log)
    assert done.status == "still_high"
    assert fb.status == "acknowledged"            # 严禁置 rectified
    assert fb.recheck_status == "recheck_still_high"
    assert fb.suppress_ai_push is False
    assert fb.recheck_push_log_id == done.new_push_log_id
    assert log.superseded_by == done.new_push_log_id
    hist = db.query(models.QCFeedbackHistory).filter_by(feedback_id=fb.id).all()
    assert any("仍检出高危风险" in (h.change_reason or "") for h in hist)
    db.close()


# ---------------------------------------------------------------- 用例 4：冷却窗口

def test_cooldown_defers_second_auto_trigger(env):
    """冷却保护：30 分钟内第 2 次自动触发被顺延为 debouncing（不调 Dify、不计失败）。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log, recheck_status="recheck_queued")
    first = env.make_executed_job(db, log, fb, status="passed", minutes_ago=5)
    job = env.make_job(db, log, fb, trigger_source="emr_edit_poll")
    spy = _RunSpy()
    done = runner.process_one_recheck_job(
        db, job.id, config=env.cfg, fetch_mr_fn=lambda *a: "内容确实又变了", run_single_push_fn=spy,
    )
    assert spy.calls == []                        # 冷却期内绝不调 Dify
    assert done.status == "debouncing"
    assert done.started_at is None                # 认领已回退
    assert done.error_message in (None, "")
    expect_floor = (first.finished_at or first.started_at) + timedelta(minutes=30)
    assert done.eligible_after >= expect_floor - timedelta(seconds=5)
    db.refresh(fb)
    assert fb.status == "acknowledged"            # 不计失败、不动反馈终态
    db.close()


# ---------------------------------------------------------------- 用例 5：每日配额

def test_daily_quota_exceeded_marks_skipped_quota(env):
    """配额保护：当日已复跑 3 次，第 4 次 skipped_quota，反馈 recheck_failed 且不动 status。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log, recheck_status="recheck_queued")
    for minutes in (300, 200, 100):
        env.make_executed_job(db, log, fb, status="passed", minutes_ago=minutes)
    job = env.make_job(db, log, fb, trigger_source="emr_edit_poll")
    spy = _RunSpy()
    done = runner.process_one_recheck_job(
        db, job.id, config=env.cfg, fetch_mr_fn=lambda *a: "内容又变了", run_single_push_fn=spy,
    )
    assert spy.calls == []
    assert done.status == "skipped_quota"
    assert "超出单日自动复核配额" in (done.error_message or "")
    db.refresh(fb)
    assert fb.status == "acknowledged"            # 反馈 status 不被覆盖
    assert fb.recheck_status == "recheck_failed"
    db.close()


# ---------------------------------------------------------------- 用例 6：管理员绕过冷却

def test_manual_admin_bypasses_cooldown(env):
    """manual_admin 显式复跑绕过冷却窗口直接执行（配额仍生效）。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log, recheck_status="recheck_queued")
    env.make_executed_job(db, log, fb, status="still_high", minutes_ago=2)  # 冷却期内
    job = env.make_job(db, log, fb, trigger_source="manual_admin")
    spy = _RunSpy(severity_by_case="medium", set_supersede=True)
    done = runner.process_one_recheck_job(
        db, job.id, config=env.cfg, fetch_mr_fn=lambda *a: "管理员确认已实质修改", run_single_push_fn=spy,
    )
    assert spy.calls == [log.patient_id]          # 冷却被绕过，真实执行
    assert done.status == "passed"
    db.close()


# ---------------------------------------------------------------- 用例 7：异常隔离

def test_exception_isolated_within_same_tick(env):
    """异常隔离：第 1 条 TimeoutError 落 failed，同一滴答第 2 条正常 passed。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log1 = env.make_push_log(db, patient_id="TP100010")
    fb1 = env.make_feedback(db, log1, recheck_status="recheck_queued")
    job1 = env.make_job(db, log1, fb1)
    log2 = env.make_push_log(db, patient_id="TP100011")
    fb2 = env.make_feedback(db, log2, recheck_status="recheck_queued")
    job2 = env.make_job(db, log2, fb2)
    spy = _RunSpy(severity_by_case="medium", raise_for={"TP100010": TimeoutError("Dify timeout")})
    summary = runner.run_pending_recheck_jobs(
        db, config=env.cfg, limit=10,
        fetch_mr_fn=lambda *a: "内容已变化", run_single_push_fn=spy,
    )
    db.refresh(job1)
    db.refresh(job2)
    db.refresh(fb1)
    assert summary["processed"] == 2
    assert summary["failed"] == 1 and summary["passed"] == 1
    assert job1.status == "failed"
    assert "Dify timeout" in (job1.error_message or "")
    assert fb1.recheck_status == "recheck_failed"
    assert job2.status == "passed" and spy.calls == ["TP100010", "TP100011"]
    db.close()


# ---------------------------------------------------------------- 用例 8：已结案/豁免/已替代自动取消

def test_closed_waived_or_superseded_jobs_cancelled(env):
    """已人工豁免（closed/manual_waived）或原结果已被低危替代 → 挂起任务自动 cancelled，零 Dify。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log_waived = env.make_push_log(db, patient_id="TP100020")
    fb_waived = env.make_feedback(db, log_waived, status="closed", recheck_status="manual_waived")
    job_waived = env.make_job(db, log_waived, fb_waived)

    log_sup = env.make_push_log(db, patient_id="TP100021")
    fb_sup = env.make_feedback(db, log_sup, recheck_status="recheck_queued")
    newer = models.PushLog(
        trigger_type="manual", query_date=log_sup.query_date,
        patient_id=log_sup.patient_id, patient_name="", admission_no="",
        visit_number=log_sup.visit_number, audit_type_code=log_sup.audit_type_code,
        dept=log_sup.dept, status="success", severity="low", pushed_flag=1,
        mr_text="x", push_time=datetime.now(),
    )
    db.add(newer)
    db.flush()
    log_sup.superseded_by = newer.id
    db.commit()
    job_sup = env.make_job(db, log_sup, fb_sup)

    spy = _RunSpy()
    summary = runner.run_pending_recheck_jobs(
        db, config=env.cfg, limit=10,
        fetch_mr_fn=lambda *a: "任意", run_single_push_fn=spy,
    )
    db.refresh(job_waived)
    db.refresh(job_sup)
    assert spy.calls == []
    assert summary["cancelled"] == 2
    assert job_waived.status == "cancelled" and "closed/waived" in (job_waived.error_message or "")
    assert job_sup.status == "cancelled" and "superseded" in (job_sup.error_message or "")
    db.close()


# ---------------------------------------------------------------- 用例 9：replace_current + allow_rectified 穿透

def test_replace_current_and_allow_rectified_penetrate_skip_policy(env, monkeypatch):
    """定向复跑穿透 push_skip_policy：rectified_suppressed 在 replace+allow 下不再拦截；
    默认适配器必须以 replace_current=True + allow_rectified=True 构造 PushConfig。"""
    db = env.Session()
    log = env.make_push_log(db)
    env.make_feedback(db, log, status="rectified", suppress_ai_push=True)
    db.flush()

    blocked = get_skip_reason(
        db, log.patient_id, log.visit_number, log.audit_type_code,
        "progress::TP100001::1", "daily_increment",
        replace_current=False, allow_rectified=False,
    )
    assert blocked[0] == "rectified_suppressed"
    allowed = get_skip_reason(
        db, log.patient_id, log.visit_number, log.audit_type_code,
        "progress::TP100001::1", "daily_increment",
        replace_current=True, allow_rectified=True,
    )
    assert allowed[0] in ("", None)
    db.close()

    # 默认适配器构造验证（全离线：mock bundle 加载与 PushExecutor.execute）
    captured = {}

    def _fake_execute(self, _db, grouped_records, push_config):
        captured["push_config"] = push_config
        captured["grouped"] = grouped_records
        return SimpleNamespace(total=1, success=1, failed=0, skipped=0, results=[], duration_seconds=0)

    fake_bundle = SimpleNamespace(
        group_values={"patient_id": "TP100001", "visit_number": "1"},
        sources={"primary": [{}]},
        primary_source="primary",
        query_date="2026-12-01",
    )
    monkeypatch.setattr("app.services.data_source_loader.load_patient_bundles", lambda *a, **k: [fake_bundle])
    monkeypatch.setattr("app.services.config_parser.ConfigParser.resolve_dify_target_pool", lambda *a, **k: {"base_config": {}, "targets": []})
    monkeypatch.setattr("app.services.config_parser.ConfigParser.parse_dify_config", lambda *a, **k: {})
    monkeypatch.setattr("app.services.config_parser.ConfigParser.get_field_mapping", lambda *a, **k: {})
    monkeypatch.setattr("app.services.config_parser.ConfigParser.get_data_source_type", lambda *a, **k: "fixture")
    monkeypatch.setattr("app.services.push_executor.PushExecutor.execute", _fake_execute)

    db = env.Session()
    log = db.query(models.PushLog).filter_by(patient_id="TP100001").first()
    db.close()

    db = env.Session()
    runner._default_run_single_push(
        db, push_log=log, audit_type=SimpleNamespace(code="progress", payload={}), config=env.cfg,
    )
    db.close()
    pc = captured["push_config"]
    assert pc.replace_current is True
    assert pc.allow_rectified is True
    assert pc.notify_enabled is False             # 067 P0 教训：不群发通知
    assert pc.alert_policy == "suppress"
    assert captured["grouped"].keys() == {"TP100001"}


# ---------------------------------------------------------------- 用例 10：调度注册开关矩阵

class _FakeScheduler:
    def __init__(self):
        self.jobs = {}

    def add_job(self, func, trigger=None, id=None, **kw):
        self.jobs[id] = {"func": func, "trigger": trigger}


def test_scheduler_registration_switch_matrix(monkeypatch):
    """开关矩阵：关=零注册；开+轮询关=仅 worker；全开=双注册且独立锁名。"""
    from app import scheduler as scheduler_module

    # 1) 默认关闭：零注册
    monkeypatch.setattr(scheduler_module, "load_config", lambda: _default_cfg())
    fake = _FakeScheduler()
    scheduler_module._add_high_risk_recheck_jobs(fake)
    assert fake.jobs == {}

    # 2) enabled=True, emr_poll_enabled=False：仅 worker
    monkeypatch.setattr(scheduler_module, "load_config", lambda: _default_cfg(enabled=True))
    fake2 = _FakeScheduler()
    scheduler_module._add_high_risk_recheck_jobs(fake2)
    assert set(fake2.jobs) == {"high_risk_recheck_worker"}

    # 3) 全开：poll + worker 双注册，独立锁名（绝不共享 daily_push/discharge_push）
    monkeypatch.setattr(
        scheduler_module, "load_config",
        lambda: _default_cfg(enabled=True, emr_poll_enabled=True),
    )
    fake3 = _FakeScheduler()
    scheduler_module._add_high_risk_recheck_jobs(fake3)
    assert set(fake3.jobs) == {"high_risk_recheck_poll", "high_risk_recheck_worker"}
    assert "daily_push" not in fake3.jobs and "discharge_push" not in fake3.jobs
    assert scheduler_module._RECHECK_JOB_POLL_ID == "high_risk_recheck_poll"
    assert scheduler_module._RECHECK_JOB_WORKER_ID == "high_risk_recheck_worker"


# ---------------------------------------------------------------- 用例 11：API 权限矩阵

def test_api_permission_matrix(env):
    """跨科查 recheck-jobs 403；普通用户 run-once 403；开关关 recheck-now 409。"""
    db = env.Session()
    foreign_log = env.make_push_log(db, patient_id="TP100030")
    foreign_fb = env.make_feedback(db, foreign_log, dept_id=2)   # 他科反馈
    foreign_id = foreign_fb.id
    own_log = env.make_push_log(db, patient_id="TP100031")
    own_fb = env.make_feedback(db, own_log)
    own_id = own_fb.id
    db.close()

    # 跨科查询 → 403
    r = env.client.get(f"/api/qc/feedback/{foreign_id}/recheck-jobs")
    assert r.status_code == 403

    # 本科查询 → 200 空列表
    r_ok = env.client.get(f"/api/qc/feedback/{own_id}/recheck-jobs")
    assert r_ok.status_code == 200
    assert r_ok.json()["jobs"] == []

    # 普通用户调 run-once → 403
    r_once = env.client.post("/api/qc/feedback/recheck/run-once")
    assert r_once.status_code == 403

    # 开关关闭调 recheck-now → 409（英文 detail）
    r_now = env.client.post(f"/api/qc/feedback/{own_id}/recheck-now")
    assert r_now.status_code == 409
    assert r_now.json()["detail"] == "High-risk recheck is disabled"
    db = env.Session()
    assert db.query(models.QCRecheckJob).count() == 0
    db.close()


# ---------------------------------------------------------------- 用例 12：防抖期内不提前消费

def test_debounce_window_blocks_early_consumption(env):
    """eligible_after > now 的任务不会被提前消费（批量与单条双路径）。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log, recheck_status="recheck_queued")
    job, _ = policy.enqueue_recheck_job(
        db, push_log=log, feedback=fb, trigger_source="emr_edit_poll", config=env.cfg,
    )
    db.commit()
    assert job.eligible_after > datetime.now()

    spy = _RunSpy()
    summary = runner.run_pending_recheck_jobs(
        db, config=env.cfg, limit=10,
        fetch_mr_fn=lambda *a: "x", run_single_push_fn=spy,
    )
    db.refresh(job)
    assert summary["processed"] == 0
    assert spy.calls == []
    assert job.status == "pending"

    done = runner.process_one_recheck_job(
        db, job.id, config=env.cfg, fetch_mr_fn=lambda *a: "x", run_single_push_fn=spy,
    )
    db.refresh(job)
    assert done is not None and job.status == "pending" and job.started_at is None
    db.close()


# ---------------------------------------------------------------- 用例 13：开关关闭零消费

def test_run_pending_disabled_returns_skipped_without_touching_jobs(env):
    """开关关闭：run_pending_recheck_jobs 直接 skipped=True，挂起任务零消费零调用。"""
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log, recheck_status="recheck_queued")
    job = env.make_job(db, log, fb)               # eligible_after 已到期
    spy = _RunSpy()
    summary = runner.run_pending_recheck_jobs(
        db, config=env.cfg, limit=10,
        fetch_mr_fn=lambda *a: "x", run_single_push_fn=spy,
    )
    db.refresh(job)
    assert summary["skipped"] is True and summary["processed"] == 0
    assert spy.calls == []
    assert job.status == "pending"
    db.close()


# ---------------------------------------------------------------- 用例 14：recheck-now 医生/管理员申请

def test_recheck_now_creates_and_pulls_forward(env):
    """recheck-now：医生首建 doctor_claim 任务；重复调用幂等提前 eligible_after。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log)
    fb_id, log_id = fb.id, log.id
    db.close()

    r1 = env.client.post(f"/api/qc/feedback/{fb_id}/recheck-now")
    assert r1.status_code == 200, r1.text
    body1 = r1.json()
    assert body1["job_id"] > 0
    assert body1["trigger_source"] == "doctor_claim"
    assert body1["created"] is True
    assert "复核" in body1["message"]

    db = env.Session()
    job_id = body1["job_id"]
    job = db.get(models.QCRecheckJob, job_id)
    late_eligible = datetime.now() + timedelta(minutes=15)
    job.eligible_after = late_eligible            # 模拟此前被 EMR 探测顺延
    db.commit()
    db.close()

    r2 = env.client.post(f"/api/qc/feedback/{fb_id}/recheck-now")
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["created"] is False and body2["job_id"] == job_id

    db = env.Session()
    job = db.get(models.QCRecheckJob, job_id)
    assert job.eligible_after <= datetime.now() + timedelta(minutes=2)  # 医生声明提前
    assert db.query(models.QCRecheckJob).count() == 1                   # 幂等不重复建
    db.close()

    # 管理员（approve_feedback）→ manual_admin 触发源
    env.role = "admin"
    env.perms = {"edit_feedback", "approve_feedback"}
    r3 = env.client.post(f"/api/qc/feedback/{fb_id}/recheck-now")
    assert r3.status_code == 200
    assert r3.json()["trigger_source"] == "manual_admin"


def test_recheck_now_rejects_non_high_feedback(env):
    """recheck-now：非高危反馈返回 400（英文 detail）。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    db = env.Session()
    log = env.make_push_log(db, severity="medium")
    fb = env.make_feedback(db, log, severity="medium")
    fb_id = fb.id
    db.close()
    r = env.client.post(f"/api/qc/feedback/{fb_id}/recheck-now")
    assert r.status_code == 400
    assert r.json()["detail"] == "Only high-risk feedback requires targeted recheck"


# ---------------------------------------------------------------- 用例 15：run-once 管理员受控消费

def test_run_once_admin_consumes_one_round(env, monkeypatch):
    """run-once：admin 且开关开启 → 执行一轮并返回汇总计数；limit ≤ 10。"""
    env.cfg["high_risk_recheck"]["enabled"] = True
    env.role = "admin"
    env.perms = {"edit_feedback", "approve_feedback"}

    calls = {}

    def _fake_run(db, *, config=None, limit=None, **kw):
        calls["limit"] = limit
        return {"skipped": False, "processed": 1, "passed": 1, "still_high": 0,
                "skipped_unchanged": 0, "skipped_quota": 0, "deferred_cooldown": 0,
                "failed": 0, "cancelled": 0}

    monkeypatch.setattr(runner, "run_pending_recheck_jobs", _fake_run)
    r = env.client.post("/api/qc/feedback/recheck/run-once")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"]["processed"] == 1
    assert calls["limit"] <= 10

    # 开关关闭：admin 也拿 409
    env.cfg["high_risk_recheck"]["enabled"] = False
    r_off = env.client.post("/api/qc/feedback/recheck/run-once")
    assert r_off.status_code == 409


# ---------------------------------------------------------------- 用例 16：配额函数单元边界

def test_check_recheck_quota_boundary(env):
    """check_recheck_quota：未执行→放行；达配额→daily_quota_exceeded；冷却期内→cooldown_active；
    bypass_cooldown=True 仅绕过冷却不绕过配额。"""
    from app.schemas import HighRiskRecheckConfig
    cfg = HighRiskRecheckConfig(enabled=True)
    db = env.Session()
    now = datetime.now()
    log = env.make_push_log(db)
    fb = env.make_feedback(db, log)

    ok, reason = runner.check_recheck_quota(
        db, patient_id=log.patient_id, visit_number=log.visit_number,
        audit_type_code=log.audit_type_code, cfg=cfg, now=now,
    )
    assert ok is True and reason == ""

    env.make_executed_job(db, log, fb, status="passed", minutes_ago=5)
    ok2, reason2 = runner.check_recheck_quota(
        db, patient_id=log.patient_id, visit_number=log.visit_number,
        audit_type_code=log.audit_type_code, cfg=cfg, now=now,
    )
    assert ok2 is False and reason2 == "cooldown_active"

    ok3, reason3 = runner.check_recheck_quota(
        db, patient_id=log.patient_id, visit_number=log.visit_number,
        audit_type_code=log.audit_type_code, cfg=cfg, now=now, bypass_cooldown=True,
    )
    assert ok3 is True and reason3 == ""          # 绕过冷却

    env.make_executed_job(db, log, fb, status="still_high", minutes_ago=120)
    env.make_executed_job(db, log, fb, status="failed", minutes_ago=240)
    ok4, reason4 = runner.check_recheck_quota(
        db, patient_id=log.patient_id, visit_number=log.visit_number,
        audit_type_code=log.audit_type_code, cfg=cfg, now=now, bypass_cooldown=True,
    )
    assert ok4 is False and reason4 == "daily_quota_exceeded"  # 配额不可绕过
    db.close()
