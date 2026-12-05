from __future__ import annotations

import json

from app.services.shadow_food_research_integration import food_pattern_for_user
from scripts.build_shadow_food_summary import make_summary


def episode(pattern, name, carbs, date="2026-01-01T10:00:00", good=True):
    doses = [{"research_units": 3.0}]
    if pattern != "ONE_DOSE":
        doses.append({"research_units": 3.0})
    return {
        "meal_detail": name,
        "carbohydrates_g": carbs,
        "meal_time": date,
        "pattern": pattern,
        "structural_candidate": good,
        "quality_flags": [] if good else ["UNVERIFIED_RAPID_UNITS"],
        "doses": doses,
        "notes": [{"text": "PRIVATE PHRASE NEVER EXPORTED"}],
        "id": "PRIVATE-ID-123",
    }


def test_summary_hides_individual_events_and_matches_patterns(tmp_path):
    summary = make_summary({
        "episodes": [
            episode("SPLIT_CANDIDATE", "Těstoviny", 70),
            episode("SMALL_SECOND_DOSE_AMBIGUOUS", "Těstoviny", 65),
            episode("ONE_DOSE", "Těstoviny", 70),
            episode("ONE_DOSE", "Pizza", 50),
            episode("SPLIT_CANDIDATE", "Těstoviny", 65, good=False),
        ],
    })
    path = tmp_path / "summary.json"
    payload = json.dumps(summary, ensure_ascii=False)
    path.write_text(payload, encoding="utf-8")
    assert "PRIVATE-ID-123" not in payload
    assert "PRIVATE PHRASE NEVER EXPORTED" not in payload
    assert "Těstoviny" not in payload
    assert len(summary["category_statistics"]["PASTA"]["carb_histogram"]) == 2

    env = {
        "SHADOW_FOOD_RESEARCH_ENABLED": "1",
        "SHADOW_FOOD_RESEARCH_OWNER_USER_ID": "the-owner",
        "SHADOW_FOOD_RESEARCH_SUMMARY_FILE": str(path),
        "RENDER": "true",
    }
    result = food_pattern_for_user(
        user_id="the-owner",
        input_snapshot={
            "decision_at": "2026-12-05T13:00:00+01:00",
            "planned_meal": {"description": "Těstoviny", "carbohydrates_g": 70},
        },
        environment=env,
    )
    assert result["data_status"] == "HISTORY_AVAILABLE"
    counts = result["history"]
    assert counts["total_reliable_cases"] == 3
    assert counts["split_candidate"] == 1
    assert counts["small_second_dose_ambiguous"] == 1
    assert counts["single_recorded_dose"] == 1
    assert result["suggested_strategy"] is None
    assert result["treatment_recommendation"] is None
    assert result["observed_dosing_behavior"]["treatment_strategy"] is None

    assert food_pattern_for_user(
        user_id="other",
        input_snapshot={"planned_meal": {"description": "Těstoviny"}},
        environment=env,
    ) is None


def test_replay_does_not_consume_future_records(tmp_path):
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(make_summary({
        "episodes": [
            episode("SPLIT_CANDIDATE", "Pizza", 60, "2026-11-27T18:00:00")
        ]
    })), encoding="utf-8")
    env = {
        "SHADOW_FOOD_RESEARCH_ENABLED": "1",
        "SHADOW_FOOD_RESEARCH_OWNER_USER_ID": "the-owner",
        "SHADOW_FOOD_RESEARCH_SUMMARY_FILE": str(path),
        "RENDER": "true",
    }
    result = food_pattern_for_user(
        user_id="the-owner",
        input_snapshot={
            "decision_at": "2026-11-01T12:00:00",
            "planned_meal": {"description": "Pizza"},
        },
        environment=env,
    )
    assert result["data_status"] == "HISTORY_CONTAINS_FUTURE_RECORDS"
    assert result.get("observed_dosing_behavior") is None


def test_render_never_loads_raw_event_history(tmp_path):
    path = tmp_path / "raw.json"
    path.write_text(json.dumps({"episodes": [
        episode("SPLIT_CANDIDATE", "Pizza", 60)
    ]}), encoding="utf-8")
    result = food_pattern_for_user(
        user_id="the-owner",
        input_snapshot={"planned_meal": {"description": "Pizza"}},
        environment={
            "RENDER": "true",
            "SHADOW_FOOD_RESEARCH_ENABLED": "1",
            "SHADOW_FOOD_RESEARCH_OWNER_USER_ID": "the-owner",
            "SHADOW_FOOD_RESEARCH_HISTORY_FILE": str(path),
        }
    )
    assert result["data_status"] == "SUMMARY_NOT_CONFIGURED"
