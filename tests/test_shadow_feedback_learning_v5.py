from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

from app.services.shadow_feedback_learning_v5 import (
    ARCHIVE_VERSION, FEATURE_COUNT, LABELS, VERSION,
    _label, _snapshot_features, _utc, attach_feedback_learning_v5,
    feedback_example, infer, replay_feedback,
)

UTC = timezone.utc
D0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
SNAP = {
    "planned_meal": {"description": "Pizza", "carbohydrates_g": 68},
    "glucose": {"current": 8.5, "delta_30m": 0.4},
    "recent_novorapid": [],
}
PLAN = {
    "status": "PLAN", "strategy": "SINGLE",
    "first_dose_units": 4.0, "total_novorapid_units": 4.0,
}
MODEL = {
    "version": ARCHIVE_VERSION,
    "feature_count": FEATURE_COUNT,
    "labels": list(LABELS),
    "weights": [[0.0] * FEATURE_COUNT for _ in LABELS],
    "outperforms_baseline": True,
    "latest_training_date": "2026-10-26",
    "case_count": 531,
}


def example(label="MALO", when=D0):
    return feedback_example(
        input_snapshot=SNAP, user_plan=PLAN,
        outcome_snapshot={"user_insulin_feedback": label},
        decision_at=when,
        evaluated_at=when + timedelta(hours=3),
        recorded_at=when + timedelta(hours=3, minutes=10),
        prediction_at=when + timedelta(days=1),
        archive_cutoff="2026-10-26",
    )


def test_label_explicit_and_unambiguous():
    assert _label("MALO") == LABELS.index("MALO")
    assert _label("MOC") == LABELS.index("MOC")
    assert _label("unlabelled") is None
    assert _label(None) is None


def test_new_label_becomes_training_case():
    a = example()
    assert a["y"] == 0
    assert a["context"] == "MEAL"
    assert len(a["x"]) == FEATURE_COUNT
    assert "Pizza" not in repr(a)
    assert a["when"].startswith("2026-")


def test_refuse_current_future_and_same_day_archive_overlap():
    assert feedback_example(
        input_snapshot=SNAP, user_plan=PLAN,
        outcome_snapshot={"user_insulin_feedback": "MALO"},
        decision_at=D0, evaluated_at=D0 + timedelta(hours=3),
        recorded_at=D0 + timedelta(hours=4),
        prediction_at=D0 + timedelta(hours=3, minutes=30),
    ) is None
    assert example(when=datetime(2026, 10, 26, 12, tzinfo=UTC)) is None


def test_missing_unverified_plan_or_feedback_is_not_training():
    for plan, feedback in [
        ({**PLAN, "status": "ABSTAIN"}, "MALO"),
        ({**PLAN, "first_dose_units": None}, "MALO"),
        (PLAN, None),
        ({**PLAN, "strategy": "NONE"}, "AKORAT"),
    ]:
        assert feedback_example(
            input_snapshot=SNAP, user_plan=plan,
            outcome_snapshot={"user_insulin_feedback": feedback},
            decision_at=D0, evaluated_at=D0 + timedelta(hours=2),
            recorded_at=D0 + timedelta(hours=2),
            prediction_at=D0 + timedelta(days=1),
        ) is None


def test_incremental_replay_changes_weights_and_next_forecast():
    a = example()
    base = infer(SNAP, 4.0, MODEL, [])
    updated = infer(SNAP, 4.0, MODEL, [a])
    assert base["new_feedback_cases"] == 0
    assert updated["new_feedback_cases"] == 1
    assert updated["predicted_user_feedback"]["MALO"] > base["predicted_user_feedback"]["MALO"]
    assert abs(sum(updated["predicted_user_feedback"].values()) - 1) < 0.0002


def test_order_independent_of_db_query_order():
    rows = [example("MALO", D0), example("MOC", D0 + timedelta(days=1))]
    a = replay_feedback(rows, MODEL, "MEAL")
    b = replay_feedback(rows[::-1], MODEL, "MEAL")
    assert a == b
    assert a["replayed_cases"] == 2
    assert a["prequential_logloss_adaptive"] is not None


def test_no_meal_feedback_uses_separate_model():
    s = {"planned_meal": None, "glucose": {"current": 11.0}}
    row = feedback_example(
        input_snapshot=s, user_plan=PLAN,
        outcome_snapshot={"user_insulin_feedback": "AKORAT"},
        decision_at=D0, evaluated_at=D0 + timedelta(hours=2),
        recorded_at=D0 + timedelta(hours=2),
        prediction_at=D0 + timedelta(days=1),
    )
    assert row["context"] == "NO_MEAL"
    result = infer(s, 4.0, MODEL, [row])
    assert result["status"] == "NOT_ENOUGH_NO_MEAL_FEEDBACK"
    assert result["replayed_cases"] == 1


def test_wrong_user_or_flag_off_leaves_original(monkeypatch):
    plan = {"status": "ESTIMATED", "estimated_units": 4, "evidence_snapshot": {}}
    res = attach_feedback_learning_v5(
        db=None, result=plan, user_id="user-x", decision_at=D0,
        input_snapshot=SNAP,
        environment={"SHADOW_FEEDBACK_V5_ENABLED": "1",
                     "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "user-y"},
    )
    assert res is plan


def test_attaching_model_does_not_change_any_dose_strategy_or_status(monkeypatch):
    import app.services.shadow_feedback_learning_v5 as lib
    monkeypatch.setattr(lib, "load_archive_model", lambda env: MODEL)
    monkeypatch.setattr(lib, "_get_past_feedback",
                        lambda db, user_id, decision_at, cutoff: [example()])
    plan = {
        "status": "ESTIMATED", "estimated_units": 4.0,
        "strategy": "SINGLE", "evidence_snapshot": {"preexisting": 1},
    }
    clone = copy.deepcopy(plan)
    answer = attach_feedback_learning_v5(
        db=None, result=plan, user_id="owner",
        decision_at=D0 + timedelta(days=4), input_snapshot=SNAP,
        environment={"SHADOW_FEEDBACK_V5_ENABLED": "1",
                     "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "owner"},
    )
    assert plan == clone
    assert answer["estimated_units"] == plan["estimated_units"]
    assert answer["strategy"] == plan["strategy"]
    assert answer["status"] == plan["status"]
    assert answer["evidence_snapshot"]["preexisting"] == 1
    assert answer["evidence_snapshot"]["feedback_learning_v5_research"]["status"] == "RESEARCH_PREDICTION_AVAILABLE"
