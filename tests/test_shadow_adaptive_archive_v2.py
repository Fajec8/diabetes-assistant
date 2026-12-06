from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from app.services.shadow_adaptive_archive_v2 import (
    _validate_stats,
    attach_archive_outcome_research,
    summarize_archive,
)
from scripts.build_shadow_adaptive_archive_v2 import build_summary


def input_snapshot(food="Těstoviny", carbs=70, current=7.5):
    return {
        "planned_meal": {"description": food, "carbohydrates_g": carbs},
        "glucose": {"current": current},
    }


def ep(number, *, category="Těstoviny", pattern="ONE_DOSE", carbs=70):
    doses = [{"research_units": 4.0}]
    if pattern != "ONE_DOSE":
        doses.append({"research_units": 4.0})
    return {
        "id": f"SEC_{number:05d}",
        "meal_time": f"2026-09-{number:02d}T12:00:00",
        "meal_detail": category + " soukromý popis",
        "carbohydrates_g": carbs,
        "doses": doses,
        "pattern": pattern,
        "quality_flags": [],
        "structural_candidate": True,
        "feedback_history": [{
            "feedback": "MALO" if number % 2 == 0 else "AKORAT",
            "text": "Důvěrná poznámka",
        }],
    }


def case(ep_id, low=False):
    return {
        "episode_id": ep_id,
        "research_only": True,
        "cgm": {
            "baseline": 7.5,
            "plus_120": 8.0,
            "plus_180": 11.0,
            "coverage_points": 12,
            "trace": {
                "0": {"glucose": 7.5},
                "60": {"glucose": 3.2 if low else 8.1},
                "120": {"glucose": 8.0},
                "180": {"glucose": 11.0},
            },
        },
    }


def fixture():
    episodes = [
        ep(i, pattern="SPLIT_CANDIDATE" if i <= 3 else "ONE_DOSE")
        for i in range(1, 9)
    ]
    episodes.append(ep(9, category="Pizza", pattern="ONE_DOSE"))
    episodes.append({
        **ep(10),
        "structural_candidate": False,
        "quality_flags": ["UNVERIFIED_RAPID_UNITS"],
    })
    history = {"version": "SHADOW_HISTORY_V2_SEQUENCE", "episodes": episodes}
    cgm = {
        "version": "SHADOW_HISTORY_V2_1_CGM",
        "episodes": [case(x["id"], low=x["id"] == "SEC_00001") for x in episodes[:8]],
    }
    return history, cgm


def test_private_summary_and_matching():
    h, cgm = fixture()
    agg = build_summary(h, cgm)
    assert agg["eligible_episodes"] == 9
    assert agg["cgm_linked_episodes"] == 8
    encoded = json.dumps(agg, ensure_ascii=False)
    assert "SEC_00001" not in encoded
    assert "Důvěrná poznámka" not in encoded
    assert "soukromý popis" not in encoded
    assert '"research_units"' not in encoded

    finding = summarize_archive(input_snapshot(), agg, datetime(2026, 12, 6))
    assert finding["status"] == "ARCHIVE_EVIDENCE_AVAILABLE"
    assert finding["scope"] == "SAME_FOOD_CARB_BAND_GLUCOSE_BAND"
    assert finding["comparable_cases"] == 8
    assert finding["observed_plan_patterns"]["SPLIT_CANDIDATE"] == 3
    assert finding["observed_outcomes_by_pattern"]["SPLIT_CANDIDATE"]["low_cgm_observed"] == 1
    assert finding["recommended_units"] is None
    assert finding["suggested_strategy"] is None


def test_archive_replay_does_not_use_future_information():
    h, cgm = fixture()
    finding = summarize_archive(
        input_snapshot(), build_summary(h, cgm), datetime(2026, 9, 3)
    )
    assert finding["status"] == "ARCHIVE_HAS_NONPRIOR_DATA"
    assert finding["observed_plan_patterns"] is None


def test_no_meal_is_not_assumed_to_be_correction():
    h, cgm = fixture()
    finding = summarize_archive(
        {"planned_meal": None, "glucose": {"current": 10}},
        build_summary(h, cgm),
        datetime(2026, 12, 6),
    )
    assert finding["status"] == "NO_MEAL_ARCHIVE_NOT_APPLICABLE"


def test_unknown_food_stays_unknown():
    h, cgm = fixture()
    finding = summarize_archive(
        input_snapshot(food="Neznámé jídlo"),
        build_summary(h, cgm),
        datetime(2026, 12, 6),
    )
    assert finding["status"] == "UNRECOGNIZED_FOOD"


def test_missing_cgm_does_not_mean_good_outcome():
    h, cgm = fixture()
    cgm["episodes"] = []
    agg = build_summary(h, cgm)
    finding = summarize_archive(input_snapshot(), agg, datetime(2026, 12, 6))
    assert finding["cgm_outcome_coverage"] == 0
    assert finding["observed_outcomes_by_pattern"]["ONE_DOSE"]["high_cgm_at_180"] == 0


def test_wrong_owner_never_gets_archive(tmp_path: Path):
    h, cgm = fixture()
    destination = tmp_path / "aggregate.json"
    destination.write_text(json.dumps(build_summary(h, cgm)))
    original = {"status": "ESTIMATED", "estimated_units": 5.0}
    assert attach_archive_outcome_research(
        result=original, user_id="wrong",
        decision_at=datetime(2026, 12, 6),
        input_snapshot=input_snapshot(),
        environment={
            "SHADOW_ADAPTIVE_ARCHIVE_ENABLED": "1",
            "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "right",
            "SHADOW_ADAPTIVE_ARCHIVE_SUMMARY_FILE": str(destination),
        },
    ) is original


def test_enabled_adds_evidence_only(tmp_path: Path):
    h, cgm = fixture()
    destination = tmp_path / "aggregate.json"
    destination.write_text(json.dumps(build_summary(h, cgm)))
    original = {
        "status": "ESTIMATED",
        "estimated_units": 5.0,
        "evidence_snapshot": {"food_pattern_research": {"ok": True}},
    }
    enriched = attach_archive_outcome_research(
        result=original, user_id="right",
        decision_at=datetime(2026, 12, 6),
        input_snapshot=input_snapshot(),
        environment={
            "SHADOW_ADAPTIVE_ARCHIVE_ENABLED": "1",
            "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "right",
            "SHADOW_ADAPTIVE_ARCHIVE_SUMMARY_FILE": str(destination),
        },
    )
    assert enriched["estimated_units"] == 5.0
    assert enriched["status"] == "ESTIMATED"
    assert enriched["evidence_snapshot"]["food_pattern_research"] == {"ok": True}
    assert enriched["evidence_snapshot"]["adaptive_archive_research"]["comparable_cases"] == 8
    assert "adaptive_archive_research" not in original["evidence_snapshot"]


def test_missing_summary_fail_closed():
    original = {"status": "ESTIMATED", "estimated_units": 5.0}
    finding = attach_archive_outcome_research(
        result=original, user_id="right",
        decision_at=datetime(2026, 12, 6),
        input_snapshot=input_snapshot(),
        environment={
            "SHADOW_ADAPTIVE_ARCHIVE_ENABLED": "1",
            "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "right",
        },
    )
    assert finding["estimated_units"] == 5
    assert finding["evidence_snapshot"]["adaptive_archive_research"]["status"] == "SUMMARY_NOT_CONFIGURED"


def test_corrupt_summary_rejected(tmp_path: Path):
    path = tmp_path / "bad.json"
    path.write_text('{"version":"X","aggregate_only":true}')
    original = {"status": "ABSTAIN", "abstain_reason": "low_support"}
    result = attach_archive_outcome_research(
        result=original, user_id="right",
        decision_at=datetime(2026, 12, 6),
        input_snapshot=input_snapshot(),
        environment={
            "SHADOW_ADAPTIVE_ARCHIVE_ENABLED": "1",
            "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "right",
            "SHADOW_ADAPTIVE_ARCHIVE_SUMMARY_FILE": str(path),
        },
    )
    assert result["status"] == "ABSTAIN"
    assert result["evidence_snapshot"]["adaptive_archive_research"]["status"] == "ARCHIVE_UNAVAILABLE"


def test_invalid_aggregate_counts():
    assert not _validate_stats({"total": 0, "patterns": {}})
