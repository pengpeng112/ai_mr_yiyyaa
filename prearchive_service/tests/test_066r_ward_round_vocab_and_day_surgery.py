# -*- coding: utf-8 -*-
"""066R 归档前预检规则回归单测（物理隔离，零 import app.*）。

验证 example_rules.json + RuleEngine + collectors 真实链路：
1. R-TIME-FIRST-WARD-ROUND-48H 词表覆盖主任/副主任/主治医师查房记录，排除护理查房；
   窗口内按时完成 PASS，超 48h 报迟到（非 doc_not_found）；
2. R-TIME-FIRST-PROGRESS-8H 与 R-TIME-FIRST-WARD-ROUND-48H 正确豁免日间手术场景；
3. JhemrCollector 根据「日间入出院记录」/ EMR09.00.02 自动补全「日间手术」场景标签。
"""
from __future__ import annotations

from pathlib import Path

from prearchive.collectors import JhemrCollector
from prearchive.context import FinishedVisit, SRC_JHEMR_BLWS
from prearchive.engine import RuleEngine
from prearchive.rules import load_rules

from helpers import doc, dt, make_ctx

RULES_PATH = Path(__file__).resolve().parents[1] / "rules" / "example_rules.json"


def _load_rule(rule_id: str):
    rules = load_rules(RULES_PATH)
    assert len(rules) == 16
    return next(r for r in rules if r.rule_id == rule_id)


def test_ward_round_48h_matches_real_physician_titles_within_limit():
    rule = _load_rule("R-TIME-FIRST-WARD-ROUND-48H")
    for title in (
        "上级医生查房记录",
        "查房记录",
        "主任医师查房记录",
        "副主任医师查房记录",
        "刘志勇主治医师查房记录",
    ):
        ctx = make_ctx(
            admit_time=dt("2026-11-23 16:55:00"),
            finished_date_time=dt("2026-11-26 10:00:00"),
            check_time=dt("2026-11-27 09:00:00"),
        )
        ctx.documents = [
            doc(SRC_JHEMR_BLWS, title, event_time=dt("2026-11-24 18:18:00")),
        ]
        output = RuleEngine([rule]).evaluate(ctx)
        assert output.problems == [], f"应命中并判按时通过: {title}"


def test_ward_round_48h_detects_real_late_not_doc_not_found():
    rule = _load_rule("R-TIME-FIRST-WARD-ROUND-48H")
    ctx = make_ctx(
        admit_time=dt("2026-11-15 11:44:00"),
        finished_date_time=dt("2026-11-20 10:00:00"),
        check_time=dt("2026-11-21 09:00:00"),
    )
    ctx.documents = [
        doc(SRC_JHEMR_BLWS, "副主任医师查房记录", event_time=dt("2026-11-17 16:32:00")),  # 52.8h > 48h
    ]
    output = RuleEngine([rule]).evaluate(ctx)
    assert len(output.problems) == 1
    details = output.problems[0]["details"]
    assert not details.get("missing"), "已找到真实查房文书但迟到，不应标 missing"
    assert details["elapsed_hours"] > 48.0


def test_ward_round_48h_excludes_nursing_ward_round():
    rule = _load_rule("R-TIME-FIRST-WARD-ROUND-48H")
    ctx = make_ctx(
        admit_time=dt("2026-11-15 08:00:00"),
        finished_date_time=dt("2026-11-20 10:00:00"),
        check_time=dt("2026-11-21 09:00:00"),
    )
    ctx.documents = [
        doc(SRC_JHEMR_BLWS, "护理查房记录", event_time=dt("2026-11-15 18:00:00")),
    ]
    output = RuleEngine([rule]).evaluate(ctx)
    assert len(output.problems) == 1
    assert output.problems[0]["details"].get("missing") is True


def test_day_surgery_exempts_first_progress_8h_and_ward_round_48h():
    rule_8h = _load_rule("R-TIME-FIRST-PROGRESS-8H")
    rule_48h = _load_rule("R-TIME-FIRST-WARD-ROUND-48H")
    ctx = make_ctx(
        admit_time=dt("2026-11-20 09:06:00"),
        finished_date_time=dt("2026-11-20 17:15:00"),
        check_time=dt("2026-11-25 09:00:00"),
    )
    ctx.scenes = ["日间手术"]
    ctx.documents = [
        doc(SRC_JHEMR_BLWS, "日间入出院记录", event_time=dt("2026-11-20 17:15:00")),
    ]
    output = RuleEngine([rule_8h, rule_48h]).evaluate(ctx)
    assert output.problems == []


def test_jhemr_collector_tags_day_surgery_scene_from_template():
    class _FakeGateway:
        def fetch_pat_visit(self, _pid, _vid):
            return {
                "admit_time": "2026-11-20 09:06:00",
                "discharge_time": "2026-11-20 17:15:00",
                "dept_code": "D01",
                "dept_name": "眼科",
            }

        def fetch_file_index(self, _pid, _vid):
            return []

        def fetch_blws(self, _pid, _vid):
            return [
                {
                    "progress_template_name": "日间入出院记录",
                    "finished_time": "2026-11-20 17:15:00",
                    "progress_status": "3",
                }
            ]

    collector = JhemrCollector(_FakeGateway())
    fallback = FinishedVisit(
        patient_id="SYN-DAY-1",
        visit_id="1",
        finished_date_time=dt("2026-11-20 17:15:00"),
    )
    ctx = collector.load_part("SYN-DAY-1", "1", fallback)
    assert "日间手术" in ctx.scenes
