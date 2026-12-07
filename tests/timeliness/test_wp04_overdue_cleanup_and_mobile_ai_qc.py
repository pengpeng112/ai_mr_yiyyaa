"""065 WP-04 回归单测：时效超长超时根因修复 + 手机端 AI 质控后端 API。

覆盖任务书要求的 10 项核心用例：
1.  list_inpatients SQL 含 ``v.discharge_date_time IS NULL``（拦截已出院残留）；
2.  list_visit_discharges / list_patient_names 只读批量辅助；
3.  scanner.reconcile_stale_active_events 情况 A（已补签→COMPLETED_LATE + history）；
4.  情况 B（未补签→patient_discharged 冻结）且二次扫描零脏写；
5.  FakeReader 无 list_visit_discharges 时安全跳过（零 AttributeError）；
6.  _persist_results 对已冻结事件 overdue_minutes 零递增刷写；
7.  _remain_text 25,983 小时 → 「1082 天 15 小时」+ 冻结事件停止增长；
8.  /events scope 三口径 + sort=recent + is_discharged/is_stale_long/admission_year_mismatch；
9.  /overview ai_qc_high_pending 与净化的 in_hosp_overdue；
10. ai-qc summary/patients 科室隔离（admin 全院 / scoped 本科 / HIS 虚拟本科）+ 跨科详情 403
    + 动态 source_a/b_label + feedback 落库与 HIS 虚拟 403。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import auth as auth_module
from app.database import Base, get_db
from app.models import (
    AuditConclusion,
    AuditDimensionResult,
    Department,
    Permission,
    PushLog,
    QCFeedback,
    Role,
    RolePermission,
    User,
)
from app.routers import mobile_qc, mobile_timeliness
from app.timeliness.config import TimelinessPermissionMissing
from app.timeliness.models import TLEvent, TLEventHistory, TLRule, TLRuleVersion
from app.timeliness.rules_seed import seed_rules
from app.timeliness.scanner import TimelinessScanner

NOW = datetime(2026, 11, 24, 10, 0, 0)


def _clock(now):
    return lambda: now


# ---- 1/2. jhemr_reader SQL 契约 ----


class _FakeCursor:
    def __init__(self, results=None, error=None):
        self.executed: list[tuple[str, list]] = []
        self._results = results or []
        self._error = error

    def execute(self, sql, params=None):
        self.executed.append((sql, list(params or [])))
        if self._error is not None:
            raise self._error

    @property
    def description(self):
        if not self._results:
            return []
        first = self._results[0]
        if isinstance(first, dict):
            return [(k.upper(),) for k in first.keys()]
        return []

    def fetchall(self):
        if self._results and isinstance(self._results[0], dict):
            keys = list(self._results[0].keys())
            return [tuple(row[k] for k in keys) for row in self._results]
        return self._results

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeConn:
    def __init__(self, cursor: _FakeCursor):
        self._cursor = cursor
        self.closed = False

    def set_session(self, **kwargs):
        pass

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def _patch_conn(monkeypatch, cursor: _FakeCursor):
    from app.timeliness import jhemr_reader

    conn = _FakeConn(cursor)
    monkeypatch.setattr(
        jhemr_reader, "get_jhemr_readonly_connection", lambda *a, **k: conn
    )
    return conn


def test_list_inpatients_sql_filters_discharged_residue(monkeypatch):
    """list_inpatients SQL 必须含 v.discharge_date_time IS NULL（拦截已出院残留脏行）。"""
    from app.timeliness import jhemr_reader

    cursor = _FakeCursor()
    _patch_conn(monkeypatch, cursor)
    jhemr_reader.list_inpatients()
    sql, _params = cursor.executed[0]
    normalized = " ".join(sql.split()).upper()
    assert "V.DISCHARGE_DATE_TIME IS NULL" in normalized
    assert "PAT_VISIT" in normalized


def test_list_visit_discharges_and_patient_names_helpers(monkeypatch):
    """list_visit_discharges 按患者对批量核验；list_patient_names 批量取姓名映射。"""
    from app.timeliness import jhemr_reader

    cursor = _FakeCursor(results=[
        {"patient_id": "P1", "visit_id": "1", "admission_date_time": None,
         "discharge_date_time": "2026-11-10", "dept_discharge_from": "0401",
         "doctor_in_charge_id": "2201"},
    ])
    _patch_conn(monkeypatch, cursor)
    rows = jhemr_reader.list_visit_discharges([("P1", "1"), ("P2", "2")])
    sql, params = cursor.executed[0]
    normalized = " ".join(sql.split()).upper()
    assert "PAT_VISIT" in normalized and "VALUES" in normalized
    assert params[:4] == ["P1", "1", "P2", "2"]
    assert rows and rows[0]["patient_id"] == "P1"

    # list_patient_names：ANY(%s) 批量取姓名
    name_cursor = _FakeCursor(results=[{"patient_id": "P9", "name": "测试甲"}])
    _patch_conn(monkeypatch, name_cursor)
    names = jhemr_reader.list_patient_names(["P9", "P8"])
    sql2, params2 = name_cursor.executed[0]
    assert "PAT_MASTER_INDEX" in " ".join(sql2.split()).upper()
    assert params2[0] == ["P9", "P8"]
    assert names == {"P9": "测试甲"}
    # 空入参零连库
    assert jhemr_reader.list_patient_names([]) == {}


def test_list_patient_names_permission_missing_propagates(monkeypatch):
    """缺 pat_master_index 权限（42501）抛 TimelinessPermissionMissing 由调用方降级。"""
    from app.timeliness import jhemr_reader

    exc = type("InsufficientPrivilege", (Exception,), {"pgcode": "42501"})("permission denied")
    cursor = _FakeCursor(error=exc)
    _patch_conn(monkeypatch, cursor)
    with pytest.raises(TimelinessPermissionMissing):
        jhemr_reader.list_patient_names(["P9"])


# ---- 3/4/5/6. scanner 对账收口与冻结 ----


class ReconcileReader:
    """支持 list_visit_discharges/list_files 的假 Reader（最小集）。"""

    def __init__(self, discharges_map, files):
        self._discharges = discharges_map
        self._files = files

    def list_visit_discharges(self, patient_visits):
        wanted = {(str(p[0]), str(p[1])) for p in patient_visits or ()}
        rows = []
        for pair in wanted:
            info = self._discharges.get(pair)
            if info is not None:
                rows.append({
                    "patient_id": pair[0], "visit_id": pair[1],
                    "admission_date_time": info.get("admission"),
                    "discharge_date_time": info.get("discharge"),
                    "dept_discharge_from": "0401",
                    "doctor_in_charge_id": "2201",
                })
        return rows

    def list_files(self, patient_visits):
        wanted = {(str(p[0]), str(p[1])) for p in patient_visits or ()}
        return [f for f in self._files if (str(f.get("patient_id")), str(f.get("visit_id"))) in wanted]


@pytest.fixture()
def scanner_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    seed_rules(session)
    yield session
    session.close()


def _version(db) -> TLRuleVersion:
    return (
        db.query(TLRuleVersion)
        .join(TLRule, TLRule.id == TLRuleVersion.rule_id)
        .filter(TLRule.rule_code == "FIRST_COURSE", TLRuleVersion.version_no == 1)
        .one()
    )


def _seed_event(db, pid, vid, status, deadline, *, overdue_minutes=None, source_ref=None):
    version = _version(db)
    event = TLEvent(
        event_uid=f"FIRST_COURSE:{pid}:{vid}:1", rule_code="FIRST_COURSE",
        rule_version_id=version.id, patient_id=pid, visit_id=vid,
        dept_code="040112", t0=deadline - timedelta(hours=48), status=status,
        deadline=deadline, overdue_minutes=overdue_minutes,
        last_scan_at=NOW, created_at=NOW, updated_at=NOW,
        source_ref_json=json.dumps(source_ref or {"source_unique_id": "u1"}, ensure_ascii=False),
    )
    db.add(event)
    db.commit()
    return event


def test_reconcile_case_a_signed_file_completes_late_with_history(scanner_db):
    """情况 A：已出院且目标文书（EMR10.00.01 首次病程）已补签 → COMPLETED_LATE + history。"""
    db = scanner_db
    deadline = NOW - timedelta(days=30)
    event = _seed_event(db, "PD01", "1", "OVERDUE", deadline, overdue_minutes=720)

    reader = ReconcileReader(
        discharges_map={("PD01", "1"): {"discharge": datetime(2026, 10, 25, 10, 0)}},
        files=[{
            "patient_id": "PD01", "visit_id": "1", "file_unique_id": "F9",
            "file_flag": "1", "mr_class": "EMR10.00.01", "topic": "首次病程记录",
            "first_mr_sign_date_time": datetime(2026, 10, 26, 9, 0),
            "last_modify_date_time": datetime(2026, 10, 26, 9, 0),
        }],
    )
    scanner = TimelinessScanner(db, reader, now_fn=_clock(NOW), config={"timeliness": {}})
    stats = scanner.reconcile_stale_active_events({"inpatients": [], "discharges": []}, 1, NOW)
    assert stats["reconciled_completed"] == 1
    db.expire_all()
    refreshed = db.query(TLEvent).filter(TLEvent.id == event.id).one()
    assert refreshed.status == "COMPLETED_LATE"
    assert refreshed.completed_at == datetime(2026, 10, 26, 9, 0)
    assert json.loads(refreshed.source_ref_json)["patient_discharged"] is True
    history = (
        db.query(TLEventHistory)
        .filter(TLEventHistory.event_id == event.id, TLEventHistory.reason == "reconciled_after_discharge_window")
        .all()
    )
    assert len(history) == 1


def test_reconcile_unrelated_signed_file_does_not_false_complete(scanner_db):
    """WP-05R P0-2 回归：FIRST_COURSE 事件仅有已签《入院记录》（EMR09.00.01，
    不匹配 FIRST_COURSE target_json=EMR10.00.01）→ 必须走情况 B 冻结，
    绝不把不相关已签文书误判为目标规则已完成（COMPLETED_LATE）。"""
    db = scanner_db
    deadline = NOW - timedelta(days=30)
    event = _seed_event(db, "PD05", "1", "OVERDUE", deadline, overdue_minutes=720)

    reader = ReconcileReader(
        discharges_map={("PD05", "1"): {"discharge": datetime(2026, 10, 25, 10, 0)}},
        files=[{
            "patient_id": "PD05", "visit_id": "1", "file_unique_id": "FADM",
            "file_flag": "1", "mr_class": "EMR09.00.01", "topic": "入院记录",
            "first_mr_sign_date_time": datetime(2026, 10, 26, 9, 0),
            "last_modify_date_time": datetime(2026, 10, 26, 9, 0),
        }],
    )
    scanner = TimelinessScanner(db, reader, now_fn=_clock(NOW), config={"timeliness": {}})
    stats = scanner.reconcile_stale_active_events({"inpatients": [], "discharges": []}, 1, NOW)
    assert stats["reconciled_completed"] == 0, "不相关已签文书不得转 COMPLETED_LATE"
    assert stats["reconciled_frozen"] == 1
    db.expire_all()
    frozen = db.query(TLEvent).filter(TLEvent.id == event.id).one()
    assert frozen.status == "OVERDUE"
    assert frozen.completed_at is None
    assert frozen.matched_file_unique_id is None
    ref = json.loads(frozen.source_ref_json)
    assert ref["patient_discharged"] is True


def test_reconcile_case_b_freezes_and_second_run_zero_dirty_write(scanner_db):
    """情况 B：已出院未补签 → patient_discharged=true 冻结；二次扫描零重复写。"""
    db = scanner_db
    deadline = NOW - timedelta(days=40)
    event = _seed_event(db, "PD02", "1", "OVERDUE", deadline, overdue_minutes=1000)

    reader = ReconcileReader(
        discharges_map={("PD02", "1"): {"discharge": datetime(2026, 10, 15, 8, 0)}},
        files=[{
            "patient_id": "PD02", "visit_id": "1", "file_unique_id": "FT",
            "file_flag": "T", "first_mr_sign_date_time": None,
            "last_modify_date_time": None,
        }],
    )
    scanner = TimelinessScanner(db, reader, now_fn=_clock(NOW), config={"timeliness": {}})
    stats = scanner.reconcile_stale_active_events({"inpatients": [], "discharges": []}, 1, NOW)
    assert stats["reconciled_frozen"] == 1
    db.expire_all()
    frozen = db.query(TLEvent).filter(TLEvent.id == event.id).one()
    ref = json.loads(frozen.source_ref_json)
    assert ref["patient_discharged"] is True
    assert ref["frozen_overdue_minutes"] == 1000
    assert frozen.status == "OVERDUE"  # 业务状态不篡改考核历史

    # 二次扫描：已标记 → 不再重复入候、零重复写（frozen=0，updated_at 不变）
    updated_before = frozen.updated_at
    stats2 = scanner.reconcile_stale_active_events({"inpatients": [], "discharges": []}, 2, NOW)
    assert stats2["reconciled_frozen"] == 0
    assert stats2["candidates"] == 0
    db.expire_all()
    assert db.query(TLEvent).filter(TLEvent.id == event.id).one().updated_at == updated_before

    # 分批推进验证：第 1 批满额冻结后，第 2 批必须跳过已冻结事件继续收口后续事件（防前 200 条永久饿死后批）
    e_extra = _seed_event(db, "PD02B", "1", "OVERDUE", NOW - timedelta(days=20), overdue_minutes=500)
    reader2 = ReconcileReader(
        discharges_map={
            ("PD02", "1"): {"discharge": datetime(2026, 10, 15, 8, 0)},
            ("PD02B", "1"): {"discharge": datetime(2026, 10, 20, 8, 0)},
        },
        files=[],
    )
    scanner2 = TimelinessScanner(db, reader2, now_fn=_clock(NOW), config={"timeliness": {}})
    scanner2.RECONCILE_MAX_PAIRS = 1
    stats3 = scanner2.reconcile_stale_active_events({"inpatients": [], "discharges": []}, 3, NOW)
    assert stats3["candidates"] == 1
    assert stats3["reconciled_frozen"] == 1
    db.expire_all()
    assert json.loads(db.query(TLEvent).filter(TLEvent.id == e_extra.id).one().source_ref_json)["patient_discharged"] is True


def test_reconcile_skips_fake_reader_without_discharge_support(scanner_db):
    """FakeReader 未实现 list_visit_discharges：安全跳过不抛 AttributeError。"""
    db = scanner_db
    _seed_event(db, "PD03", "1", "OVERDUE", NOW - timedelta(days=5))

    class MinimalReader:
        def list_files(self, patient_visits):
            return []

    scanner = TimelinessScanner(db, MinimalReader(), now_fn=_clock(NOW), config={"timeliness": {}})
    stats = scanner.reconcile_stale_active_events({"inpatients": [], "discharges": []}, 1, NOW)
    assert stats["skipped_no_reader"] == 1


def test_persist_results_freezes_overdue_minutes_for_discharged_events(scanner_db):
    """_persist_results：已冻结事件状态未变时 overdue_minutes 零递增刷写。"""
    db = scanner_db
    deadline = NOW - timedelta(days=10)
    event = _seed_event(
        db, "PD04", "1", "OVERDUE", deadline,
        overdue_minutes=100,
        source_ref={"source_unique_id": "u1", "patient_discharged": True},
    )
    scanner = TimelinessScanner(db, ReconcileReader({}, []), now_fn=_clock(NOW), config={"timeliness": {}})
    version = _version(db)
    rule = db.query(TLRule).filter(TLRule.rule_code == "FIRST_COURSE").one()
    result = SimpleNamespace(
        event_uid=event.event_uid, rule_version_id=version.id,
        patient_id="PD04", visit_id="1", dept_code="040112",
        responsible_doctor_id=None, t0=event.t0, deadline=deadline,
        status="OVERDUE", matched_file_unique_id=None, completed_at=None,
        overdue_minutes=200, source_unique_id="u1",
    )
    created, updated = scanner._persist_results([result], rule=rule, version=version, run_id=1, now=NOW)
    db.expire_all()
    frozen = db.query(TLEvent).filter(TLEvent.id == event.id).one()
    assert frozen.overdue_minutes == 100, "已出院冻结事件不得随 now 递增刷写"
    assert created == 0 and updated == 0


# ---- 7. _remain_text 友好时长 ----


def test_remain_text_friendly_format_and_frozen_events():
    from app.routers.mobile_timeliness import _remain_text

    deadline = NOW - timedelta(hours=25983.1)
    text = _remain_text(deadline, NOW)
    assert "1082 天 15 小时" in text
    assert "25983" not in text and "小时" in text
    # 分钟级
    assert _remain_text(NOW - timedelta(minutes=5), NOW) == "已超时 5 分钟"
    # 1~48 小时
    assert "3.5 小时" in _remain_text(NOW - timedelta(hours=3.5), NOW)
    # 48 小时以上按天
    assert "3 天 5 小时" in _remain_text(NOW - timedelta(hours=77), NOW)
    # 剩余口径
    assert _remain_text(NOW + timedelta(minutes=30), NOW) == "剩余 30 分钟"
    # 冻结事件：按出院时刻计算并停止增长 + （已出院）标注
    frozen_at = datetime(2026, 10, 1, 8, 0)
    t1 = _remain_text(deadline, NOW, frozen_at=frozen_at)
    t2 = _remain_text(deadline, NOW + timedelta(days=365), frozen_at=frozen_at)
    assert t1 == t2, "冻结事件时长不得随查询时刻增长"
    assert "（已出院）" in t1


# ---- 8/9/10. 手机端接口（events/overview/ai-qc） ----


@pytest.fixture()
def mobile_env():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    seed_rules(db)
    permissions = {}
    for name in ("timeliness_view", "timeliness_admin", "edit_feedback"):
        perm = Permission(name=name, description=name, module="timeliness")
        db.add(perm)
        permissions[name] = perm
    admin_role = Role(name="admin", description="管理员")
    db.add(admin_role)
    db.flush()
    admin = User(username="wp04_admin", password_hash=auth_module.hash_password("admin-pass"),
                 full_name="系统管理员", role_id=admin_role.id)
    db.add(admin)
    scoped_role = Role(name="wp04_scoped", description="科室管理员")
    db.add(scoped_role)
    db.flush()
    db.add(RolePermission(role_id=scoped_role.id, permission_id=permissions["timeliness_view"].id))
    # WP-05R P1-4：scoped 角色补反馈写权限（验证科室隔离与写权限双层守卫的科室层）
    db.add(RolePermission(role_id=scoped_role.id, permission_id=permissions["edit_feedback"].id))
    dept_a = Department(name="耳鼻喉一科", code="040112")
    dept_b = Department(name="呼吸内科", code="030221")
    db.add_all([dept_a, dept_b])
    db.flush()
    scoped = User(username="wp04_scoped", password_hash=auth_module.hash_password("scoped-pass"),
                  full_name="王主任", role_id=scoped_role.id, dept_id=dept_a.id)
    db.add(scoped)
    # WP-05R P1-4：纯只读查看员（仅 timeliness_view，无任何反馈写权限）
    reader_role = Role(name="wp04_reader", description="只读查看员")
    db.add(reader_role)
    db.flush()
    db.add(RolePermission(role_id=reader_role.id, permission_id=permissions["timeliness_view"].id))
    reader = User(username="wp04_reader", password_hash=auth_module.hash_password("reader-pass"),
                  full_name="查看员", role_id=reader_role.id, dept_id=dept_a.id)
    db.add(reader)
    db.commit()

    version = _version(db)

    def add_event(pid, status, deadline, *, dept="040112", source_ref=None, t0=None):
        event = TLEvent(
            event_uid=f"FIRST_COURSE:{pid}:1:1", rule_code="FIRST_COURSE",
            rule_version_id=version.id, patient_id=pid, visit_id="1",
            dept_code=dept, t0=t0 or NOW, status=status, deadline=deadline,
            last_scan_at=NOW, created_at=NOW, updated_at=NOW,
            source_ref_json=json.dumps(source_ref or {"source_unique_id": "u"}, ensure_ascii=False),
        )
        db.add(event)
        return event

    # 三条 OVERDUE：正常在院 / 已出院冻结（超 30 天历史滞留）/ 僵尸在院；另 1 条去年 t0
    add_event("M0001", "OVERDUE", NOW - timedelta(hours=3), dept="040112")
    # 已出院冻结：deadline=2026-08-15（出院 2026-10-15 时已超时约 61 天 → 历史滞留）
    add_event("M0002", "OVERDUE", datetime(2026, 8, 15, 8, 0), dept="040112",
              source_ref={"source_unique_id": "u", "patient_discharged": True,
                          "discharge_date_time": "2026-10-15T08:00:00",
                          "frozen_overdue_minutes": 87840})
    add_event("M0003", "OVERDUE", NOW - timedelta(days=3), dept="030221",
              source_ref={"source_unique_id": "u", "stale_zombie_admission": True})
    add_event("M0004", "OVERDUE", NOW - timedelta(hours=6), dept="030221",
              t0=datetime(NOW.year - 1, 12, 6, 8, 0))

    def add_log(pid, dept_name, severity, push_time, *, code="progress_vs_nursing", log_id=None):
        log = PushLog(
            push_time=push_time, trigger_type="auto", query_date="2026-11-24",
            patient_id=pid, visit_number="1", patient_name=f"患者{pid}",
            admission_no=f"ADM{pid}", audit_type_code=code,
            audit_run_mode="daily_increment",
            status="success", pushed_flag=1, dept=dept_name, severity=severity,
        )
        if log_id is not None:
            log.id = log_id
        db.add(log)
        db.flush()
        return log

    log_a = add_log("A0001", "耳鼻喉一科", "high", NOW - timedelta(days=2))
    add_log("A0002", "耳鼻喉一科", "medium", NOW - timedelta(days=3))
    add_log("A0003", "呼吸内科", "high", NOW - timedelta(days=1))
    # WP-05R P1-3：被替代（superseded_by）与契约失败（contract_valid=0）的高危历史行
    # 不得计入 overview/summary/patients 任何 AI 质控口径
    stale_superseded = add_log("A0004", "呼吸内科", "high", NOW - timedelta(days=1))
    stale_superseded.superseded_by = 999
    stale_invalid = add_log("A0005", "呼吸内科", "high", NOW - timedelta(days=1))
    stale_invalid.contract_valid = 0
    db.add(AuditConclusion(push_log_id=log_a.id, overall_conclusion="发现需要关注的维度：诊断一致性。"))
    db.add(AuditDimensionResult(
        push_log_id=log_a.id, dimension_code="diagnosis_consistency", dimension="诊断一致性",
        status="warn", severity="medium", issue_summary="病程与出院诊断不一致",
        recommendation="复核诊断记录",
        medical_evidence_json=json.dumps(["病程：急性阑尾炎"], ensure_ascii=False),
        nursing_evidence_json=json.dumps(["出院记录：胆囊炎"], ensure_ascii=False),
        extra_json=json.dumps({"source_labels": {"a": "自定义左", "b": "自定义右"}}, ensure_ascii=False),
    ))
    db.commit()

    app = FastAPI()
    app.include_router(mobile_timeliness.router)
    app.include_router(mobile_qc.router)
    app.dependency_overrides[get_db] = lambda: db
    his_virtual = SimpleNamespace(
        his_virtual=True, username="04123", full_name="李医生",
        his_dept_name="耳鼻喉一科", dept_id=None, role_id=None,
        id=0, is_active=True, password_setup_required=False,
    )
    yield db, {"admin": admin, "scoped": scoped, "his": his_virtual, "reader": reader}, app
    db.close()


def _client(app, user):
    app.dependency_overrides[auth_module.get_current_user] = lambda: user
    return TestClient(app)


def _login(app, user, username, password):
    client = _client(app, user)
    resp = client.post("/api/mobile/timeliness/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    client.headers.update({"Authorization": f"Bearer {resp.json()['access_token']}"})
    return client


def test_events_scope_sort_and_new_fields(mobile_env):
    _, users, app = mobile_env
    client = _login(app, users["admin"], "wp04_admin", "admin-pass")
    # 默认 scope=in_hospital：排除已出院冻结 M0002 与僵尸 M0003
    default = client.get("/api/mobile/timeliness/events?status=OVERDUE").json()
    pids = {i["patient_id"] for i in default["items"]}
    assert "M0002" not in pids and "M0003" not in pids
    assert "M0001" in pids
    # sort=recent 默认：deadline 最新在前
    deadlines = [i["deadline"] for i in default["items"]]
    assert deadlines == sorted(deadlines, reverse=True)
    # scope=discharged_unclosed 仅看已出院未闭环
    discharged = client.get("/api/mobile/timeliness/events?scope=discharged_unclosed").json()
    assert {i["patient_id"] for i in discharged["items"]} == {"M0002"}
    item = discharged["items"][0]
    assert item["is_discharged"] is True
    assert item["is_stale_long"] is True  # 冻结在出院时刻，超 30 天 → 历史滞留灰标
    assert "（已出院）" in item["remain_text"]
    assert "天" in item["remain_text"] and "小时" in item["remain_text"]
    # scope=all 全量；admission_year_mismatch 标注去年 t0
    everything = client.get("/api/mobile/timeliness/events?scope=all").json()
    assert {i["patient_id"] for i in everything["items"]} == {"M0001", "M0002", "M0003", "M0004"}
    m0004 = next(i for i in everything["items"] if i["patient_id"] == "M0004")
    assert m0004["admission_year_mismatch"] is True
    m0001 = next(i for i in everything["items"] if i["patient_id"] == "M0001")
    assert m0001["is_discharged"] is False and m0001["is_stale_long"] is False


def test_overview_purified_counts_and_ai_qc_badge(mobile_env):
    _, users, app = mobile_env
    client = _login(app, users["admin"], "wp04_admin", "admin-pass")
    data = client.get("/api/mobile/timeliness/overview").json()
    # in_hosp_overdue 净化后：仅 M0001（M0002 已出院冻结、M0003/M0004 僵尸/在院但 M0004 属正常在院）
    assert data["in_hosp_overdue"] == 2  # M0001 + M0004（正常在院）
    assert data["discharged_unclosed_overdue"] == 1
    assert data["ai_qc_high_pending"] == 2  # A0001/A0003 高危且未闭环
    # scoped 用户仅本科室（040112）：高危 pending 只看 A0001
    scoped = _login(app, users["scoped"], "wp04_scoped", "scoped-pass")
    scoped_overview = scoped.get("/api/mobile/timeliness/overview").json()
    assert scoped_overview["ai_qc_high_pending"] == 1


def test_ai_qc_summary_dept_isolation(mobile_env):
    _, users, app = mobile_env
    admin = _login(app, users["admin"], "wp04_admin", "admin-pass")
    summary = admin.get("/api/mobile/timeliness/ai-qc/summary").json()
    assert summary["high_patients"] == 2 and summary["medium_patients"] == 1
    assert summary["total_patients"] == 3
    assert summary["pending_feedback_count"] == 3
    codes = {item["code"] for item in summary["by_audit_type"]}
    assert codes == {"progress_vs_nursing"}

    scoped = _login(app, users["scoped"], "wp04_scoped", "scoped-pass")
    scoped_summary = scoped.get("/api/mobile/timeliness/ai-qc/summary").json()
    assert scoped_summary["total_patients"] == 2  # 仅耳鼻喉一科 A0001/A0002
    assert scoped_summary["high_patients"] == 1

    his = _client(app, users["his"])
    his_summary = his.get("/api/mobile/timeliness/ai-qc/summary").json()
    assert his_summary["total_patients"] == 2  # HIS 虚拟仅本科室


def test_ai_qc_patients_list_focus_and_labels(mobile_env):
    _, users, app = mobile_env
    client = _login(app, users["admin"], "wp04_admin", "admin-pass")
    data = client.get("/api/mobile/timeliness/ai-qc/patients?severity=focus").json()
    assert data["total"] == 3
    first = data["items"][0]
    assert first["severity"] == "high"  # 风险最高优先
    assert first["severity_label"] == "高危"
    assert first["feedback_status_label"] == "待处理"
    assert "status=" not in first["overall_conclusion"]
    a0001 = next(i for i in data["items"] if i["patient_id"] == "A0001")
    assert a0001["audit_types"][0]["code"] == "progress_vs_nursing"
    # severity=low：无低危患者
    assert client.get("/api/mobile/timeliness/ai-qc/patients?severity=low").json()["total"] == 0


def test_ai_qc_patient_detail_labels_and_cross_dept_403(mobile_env):
    _, users, app = mobile_env
    admin = _login(app, users["admin"], "wp04_admin", "admin-pass")
    detail = admin.get("/api/mobile/timeliness/ai-qc/patients/A0001").json()
    assert detail["patient"]["patient_name"] == "患者A0001"
    assert detail["summary"]["high_count"] == 1
    assert detail["can_feedback"] is True
    issue = detail["issues"][0]
    # extra.source_labels 优先（WP-01/WP-02 目录驱动动态双栏标题）
    assert issue["source_a_label"] == "自定义左"
    assert issue["source_b_label"] == "自定义右"
    assert issue["medical_evidence"] == ["病程：急性阑尾炎"]
    assert "status=" not in issue["issue_summary"]

    # admin 查 A0003 正常，其类型无维度 → issues 空
    # （dependency_overrides 为 app 级共享：admin 请求须先于 scoped 登录重设身份）
    admin_detail = admin.get("/api/mobile/timeliness/ai-qc/patients/A0003").json()
    assert admin_detail["issues"] == []
    assert admin_detail["patient"]["dept"] == "呼吸内科"
    # scoped 仅 040112：跨科查 A0003（呼吸内科）→ 403
    scoped = _login(app, users["scoped"], "wp04_scoped", "scoped-pass")
    resp = scoped.get("/api/mobile/timeliness/ai-qc/patients/A0003")
    assert resp.status_code == 403


def test_ai_qc_catalog_fallback_labels_for_orders_type(mobile_env):
    """第 7 类医嘱质控维度回退目录 evidence_labels（HIS 有效医嘱 / 病程 / 护理 / 过敏史）。"""
    env = mobile_env
    db, users, app = env
    log = db.query(PushLog).filter(PushLog.patient_id == "A0001").one()
    log.audit_type_code = "orders_vs_progress_nursing"
    log.audit_type_name = "医嘱与病程及护理核查"
    dim = db.query(AuditDimensionResult).filter(AuditDimensionResult.push_log_id == log.id).one()
    dim.extra_json = "{}"
    db.commit()

    client = _login(app, users["admin"], "wp04_admin", "admin-pass")
    detail = client.get("/api/mobile/timeliness/ai-qc/patients/A0001").json()
    issue = detail["issues"][0]
    assert issue["source_a_label"] == "HIS 有效医嘱"
    assert issue["source_b_label"] == "病程 / 护理 / 过敏史"


def test_ai_qc_feedback_persists_and_rejects(mobile_env):
    db, users, app = mobile_env
    client = _login(app, users["admin"], "wp04_admin", "admin-pass")
    target = db.query(PushLog).filter(PushLog.patient_id == "A0002").one()
    resp = client.post("/api/mobile/timeliness/ai-qc/feedback",
                       json={"push_log_id": target.id, "action": "rectified", "reason": "已补写病程"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["status"] == "rectified" and body["status_label"] == "已整改"
    feedback = db.query(QCFeedback).filter(QCFeedback.push_log_id == target.id).one()
    assert feedback.status == "rectified" and feedback.suppress_ai_push is True
    from app.models import QCFeedbackHistory

    history = db.query(QCFeedbackHistory).filter(QCFeedbackHistory.feedback_id == feedback.id).all()
    assert len(history) == 1
    # 详情反馈状态联动
    detail = client.get("/api/mobile/timeliness/ai-qc/patients/A0002").json()
    assert detail["issues"] == [] or all(
        i["feedback_status"] != "rectified" for i in detail["issues"]
    )  # A0002 无维度行，issues 空

    # HIS 虚拟身份 403 只读
    his = _client(app, users["his"])
    his_resp = his.post("/api/mobile/timeliness/ai-qc/feedback",
                        json={"push_log_id": target.id, "action": "acknowledged"})
    assert his_resp.status_code == 403
    # 跨科 push_log_id 403
    scoped = _login(app, users["scoped"], "wp04_scoped", "scoped-pass")
    cross = db.query(PushLog).filter(PushLog.patient_id == "A0003").one()
    assert scoped.post("/api/mobile/timeliness/ai-qc/feedback",
                       json={"push_log_id": cross.id, "action": "acknowledged"}).status_code == 403


def test_ai_qc_current_result_filter_excludes_stale_versions(mobile_env):
    """WP-05R P1-3 回归：superseded_by=999 / contract_valid=0 的高危行不计入
    /overview ai_qc_high_pending、/ai-qc/summary 与 /ai-qc/patients；纯历史行
    患者详情 404（无当前有效结果）。"""
    db, users, app = mobile_env
    client = _login(app, users["admin"], "wp04_admin", "admin-pass")
    overview = client.get("/api/mobile/timeliness/overview").json()
    assert overview["ai_qc_high_pending"] == 2, "被替代/契约失败的高危历史行不得计入红点角标"
    summary = client.get("/api/mobile/timeliness/ai-qc/summary").json()
    assert summary["high_patients"] == 2 and summary["total_patients"] == 3
    patients = client.get("/api/mobile/timeliness/ai-qc/patients?severity=all").json()
    pids = {i["patient_id"] for i in patients["items"]}
    assert "A0004" not in pids and "A0005" not in pids
    assert client.get("/api/mobile/timeliness/ai-qc/patients/A0004").status_code == 404
    assert client.get("/api/mobile/timeliness/ai-qc/patients/A0005").status_code == 404


def test_ai_qc_feedback_requires_write_permission(mobile_env):
    """WP-05R P1-4 回归：纯只读 timeliness_reader 详情 can_feedback=False 且
    POST /ai-qc/feedback 403；具备 edit_feedback 的科室角色本科可反馈、跨科仍 403
    （写权限 × 科室隔离双层守卫）。"""
    db, users, app = mobile_env
    reader = _login(app, users["reader"], "wp04_reader", "reader-pass")
    detail = reader.get("/api/mobile/timeliness/ai-qc/patients/A0001").json()
    assert detail["can_feedback"] is False, "纯只读查看员不得获得反馈写权限"
    target = db.query(PushLog).filter(PushLog.patient_id == "A0001").one()
    resp = reader.post("/api/mobile/timeliness/ai-qc/feedback",
                       json={"push_log_id": target.id, "action": "rectified", "reason": "越权尝试"})
    assert resp.status_code == 403
    assert "permission" in str(resp.json()["detail"])

    scoped = _login(app, users["scoped"], "wp04_scoped", "scoped-pass")
    scoped_detail = scoped.get("/api/mobile/timeliness/ai-qc/patients/A0002").json()
    assert scoped_detail["can_feedback"] is True
    same_dept = scoped.post("/api/mobile/timeliness/ai-qc/feedback",
                            json={"push_log_id": target.id, "action": "acknowledged"})
    assert same_dept.status_code == 200, same_dept.text
    assert same_dept.json()["status"] == "acknowledged"


def test_events_sort_overdue_alias_compatible(mobile_env):
    """WP-05R P2-6 后端双保险：sort=overdue 按 oldest（deadline 升序）处理，不再 400。"""
    _, users, app = mobile_env
    client = _login(app, users["admin"], "wp04_admin", "admin-pass")
    ok = client.get("/api/mobile/timeliness/events?status=OVERDUE&scope=all&sort=overdue")
    assert ok.status_code == 200, ok.text
    deadlines = [i["deadline"] for i in ok.json()["items"]]
    assert deadlines == sorted(deadlines)
    legacy = client.get("/api/mobile/timeliness/events?status=OVERDUE&scope=all&sort=oldest").json()
    assert [i["patient_id"] for i in legacy["items"]] == [i["patient_id"] for i in ok.json()["items"]]
