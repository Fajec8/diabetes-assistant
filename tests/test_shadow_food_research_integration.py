from __future__ import annotations

import json

from app.services.shadow_food_research_integration import (
    attach_food_pattern_research,
    food_pattern_for_user,
)


def episode(pattern, name, carbs=60, date="2026-01-01T12:00:00"):
    doses = [{"research_units": 4.0}]
    if pattern != "ONE_DOSE":
        doses.append({"research_units": 2.0})
    return {
        "meal_detail": name,
        "carbohydrates_g": carbs,
        "meal_time": date,
        "pattern": pattern,
        "structural_candidate": True,
        "quality_flags": [],
        "doses": doses,
    }


def setup_env(tmp_path, episodes):
    file = tmp_path / "history.json"
    file.write_text(json.dumps({"episodes": episodes}), encoding="utf-8")
    return {
        "SHADOW_FOOD_RESEARCH_ENABLED": "1",
        "SHADOW_FOOD_RESEARCH_OWNER_USER_ID": "the-owner",
        "SHADOW_FOOD_RESEARCH_HISTORY_FILE": str(file),
    }


def test_default_disabled_no_side_effects():
    original = {
        "status": "ESTIMATED",
        "estimated_units": 6.0,
        "evidence_snapshot": {"base": 5},
        "support_count": 8,
    }
    output = attach_food_pattern_research(
        result=original, user_id="the-owner",
        input_snapshot={"planned_meal": {"description": "Pizza"}},
        environment={},
    )
    assert output is original
    assert "food_pattern_research" not in original["evidence_snapshot"]


def test_wrong_owner_never_gets_private_history(tmp_path):
    env = setup_env(tmp_path, [episode("SPLIT_CANDIDATE", "Pizza")])
    result = food_pattern_for_user(
        user_id="not-the-owner",
        input_snapshot={"planned_meal": {"description": "Pizza"}},
        environment=env,
    )
    assert result is None


def test_pasta_evidence_describes_behavior_and_never_advises(tmp_path):
    records = (
        [episode("SPLIT_CANDIDATE", "Těstoviny", 70)] * 5
        + [episode("SMALL_SECOND_DOSE_AMBIGUOUS", "Špagety", 65)] * 4
        + [episode("ONE_DOSE", "Těstoviny", 70)] * 2
        + [episode("CORRECTION_CANDIDATE_AFTER_MALO", "Těstoviny", 70)]
    )
    env = setup_env(tmp_path, records)
    base = {
        "status": "ESTIMATED",
        "estimated_units": 7.5,
        "abstain_reason": None,
        "evidence_snapshot": {"existing_model": "V25"},
        "strategy": "SINGLE",
    }
    input_snapshot = {
        "planned_meal": {
            "description": "Těstoviny s omáčkou",
            "carbohydrates_g": 70,
        }
    }
    output = attach_food_pattern_research(
        result=base,
        user_id="the-owner",
        input_snapshot=input_snapshot,
        environment=env,
    )
    assert output is not base
    assert output["status"] == base["status"]
    assert output["estimated_units"] == base["estimated_units"]
    assert output["strategy"] == base["strategy"]
    assert output["abstain_reason"] == base["abstain_reason"]
    assert output["evidence_snapshot"]["existing_model"] == "V25"
    assert "food_pattern_research" not in base["evidence_snapshot"]

    analysis = output["evidence_snapshot"]["food_pattern_research"]
    assert analysis["food_category"] == "PASTA"
    assert analysis["data_status"] == "HISTORY_AVAILABLE"
    observed = analysis["observed_dosing_behavior"]
    assert observed["observed_pattern"] == "SPLIT_CANDIDATES_RECUR_IN_HISTORY"
    assert observed["single_recorded_dose_cases"] == 2
    assert observed["candidate_split_cases"] == 5
    assert observed["small_second_dose_ambiguous_cases"] == 4
    assert observed["late_correction_candidate_cases_not_counted_as_split"] == 1
    assert observed["early_two_dose_recorded_fraction"] == 0.818
    assert observed["recommended_dose_units"] is None
    assert observed["treatment_strategy"] is None
    assert analysis["suggested_strategy"] is None
    assert analysis["split_units"] is None
    assert analysis["split_timing_minutes"] is None
    assert analysis["clinical_recommendation"] is None


def test_future_cases_cannot_enter_replay_history(tmp_path):
    env = setup_env(tmp_path, [
        episode("ONE_DOSE", "Pizza", date="2026-01-01T12:00:00"),
        episode("SPLIT_CANDIDATE", "Pizza", date="2026-04-01T12:00:00"),
    ])
    outcome = food_pattern_for_user(
        user_id="the-owner",
        input_snapshot={
            "planned_meal": {"description": "Pizza"},
            "decision_at": "2026-02-01T12:00:00",
        },
        environment=env,
    )
    assert outcome["history"]["total_reliable_cases"] == 1
    assert outcome["history"]["split_candidate"] == 0


def test_missing_history_no_crash_or_accidental_split(tmp_path):
    env = setup_env(tmp_path, [])
    env["SHADOW_FOOD_RESEARCH_HISTORY_FILE"] = str(tmp_path / "missing.json")
    original = {"status": "ABSTAIN", "estimated_units": None}
    result = attach_food_pattern_research(
        result=original,
        user_id="the-owner",
        input_snapshot={"planned_meal": {"description": "McDonald's"}},
        environment=env,
    )
    assert result["status"] == "ABSTAIN"
    assert result["estimated_units"] is None
    assert result["evidence_snapshot"]["food_pattern_research"]["data_status"] == "HISTORY_UNAVAILABLE"


def test_invalid_history_json_fails_closed(tmp_path):
    env = setup_env(tmp_path, [])
    file = tmp_path / "history.json"
    file.write_text("invalid json", encoding="utf-8")
    result = food_pattern_for_user(
        user_id="the-owner",
        input_snapshot={"planned_meal": {"description": "Pizza"}},
        environment=env,
    )
    assert result["data_status"] == "HISTORY_UNAVAILABLE"


def test_unrecognized_dish_does_not_create_split(tmp_path):
    env = setup_env(tmp_path, [episode("SPLIT_CANDIDATE", "Pizza")] * 20)
    result = food_pattern_for_user(
        user_id="the-owner",
        input_snapshot={"planned_meal": {"description": "Večeře"}},
        environment=env,
    )
    assert result["observed_dosing_behavior"]["observed_pattern"] == (
        "INSUFFICIENT_OR_UNRECOGNIZED"
    )


def test_router_source_only_attaches_to_meal_branch():
    from pathlib import Path
    script = Path("app/services/shadow_v1.py").read_text(encoding="utf-8")
    meal = script.index('if (\n        classification[\n            "action"\n        ]\n        == "RUN_MEAL_ESTIMATOR"')
    attach = script.index("result = attach_food_pattern_research(", meal)
    unlinked = script.index("estimate_unlinked_shadow_action(", meal)
    assert meal < attach < unlinked
