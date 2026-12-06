from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from app.services.shadow_adaptive_learning_v1 import (
    _context,
    _comparable,
    attach_adaptive_research,
    summarize_matches,
)


def meal(name="Těstoviny", carbs=70, glucose=7, delta=0.1):
    return {
        "planned_meal": {"description": name, "carbohydrates_g": carbs},
        "glucose": {"current": glucose, "delta_30m": delta},
    }


def no_meal(glucose=9.0, delta=0):
    return {"planned_meal": None, "glucose": {"current": glucose, "delta_30m": delta}}


def history(snapshot, strategy="SINGLE", *, low=False, high=False, followup=8.1):
    return {
        "input_snapshot": snapshot,
        "strategy": strategy,
        "outcome": {
            "glucose_120m": followup,
            "glucose_180m": None,
            "low_detected": low,
            "high_detected": high,
        },
    }


def test_matches_similar_pasta_and_counts_outcomes():
    result = summarize_matches(
        meal(),
        [
            history(meal(), "SINGLE", high=True),
            history(meal(glucose=8.0), "SPLIT", low=True),
            history(meal(name="Pizza"), "SINGLE"),
        ],
    )
    assert result["status"] == "COMPARABLE_OUTCOMES_AVAILABLE"
    assert result["comparable_cases"] == 2
    assert result["observed_plan_strategies"]["SPLIT"] == 1
    assert result["observed_outcomes"]["low_recorded"] == 1
    assert result["observed_outcomes"]["high_recorded"] == 1
    assert result["action"] is None
    assert result["recommended_units"] is None
    assert result["recommended_timing_minutes"] is None


def test_no_meal_is_distinct_from_planned_meal():
    result = summarize_matches(
        no_meal(),
        [history(meal(), "SINGLE"), history(no_meal(glucose=8), "SINGLE")],
    )
    assert result["context"] == "NO_PLANNED_MEAL"
    assert result["comparable_cases"] == 1


def test_no_meal_is_not_called_a_confirmed_correction():
    assert _context(no_meal())["context"] == "NO_PLANNED_MEAL"


def test_unknown_food_does_not_match_unrelated_unknown_food():
    result = summarize_matches(
        meal("Nějaká svačina"),
        [history(meal("Úplně jiné jídlo"))],
    )
    assert result["comparable_cases"] == 0


def test_missing_followup_does_not_mean_good_result():
    result = summarize_matches(
        meal(), [history(meal(), followup=None)],
    )
    assert result["observed_outcomes"]["insufficient_followup"] == 1
    assert result["observed_outcomes"]["neither_flagged_with_followup"] == 0


def test_missing_glucose_cannot_be_compared():
    assert _comparable(_context(meal(glucose=None)), _context(meal())) is False


def test_disabled_and_wrong_owner_never_access_database():
    db = Mock()
    result = {"status": "ESTIMATED", "estimated_units": 4.0}
    kwargs = dict(
        db=db,
        result=result,
        user_id="right",
        decision_at=datetime.now(timezone.utc),
        input_snapshot=meal(),
    )
    assert attach_adaptive_research(**kwargs, environment={}) is result
    assert attach_adaptive_research(
        **kwargs,
        environment={
            "SHADOW_ADAPTIVE_RESEARCH_ENABLED": "1",
            "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "other",
        },
    ) is result
    db.execute.assert_not_called()


def test_database_failure_does_not_break_main_estimator():
    db = Mock()
    db.execute.side_effect = RuntimeError("db offline")
    original = {
        "status": "ESTIMATED",
        "estimated_units": 4.0,
        "evidence_snapshot": {"food_pattern_research": {"ok": True}},
    }
    result = attach_adaptive_research(
        db=db,
        result=original,
        user_id="owner",
        decision_at=datetime.now(timezone.utc),
        input_snapshot=meal(),
        environment={
            "SHADOW_ADAPTIVE_RESEARCH_ENABLED": "1",
            "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "owner",
        },
    )
    assert result is original
    assert original["estimated_units"] == 4.0
