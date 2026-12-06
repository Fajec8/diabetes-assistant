from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta

from app.services.shadow_outcome_learning_v4 import (
    LABELS, FEATURE_COUNT, VERSION, attach_learned_outcome_research,
    evaluate_and_fit, fit, historical_rows, loss,
    predict_model, probs, vector,
)


def fake_history():
    start = datetime(2025, 1, 1)
    episodes = []
    cgm = []
    for i in range(120):
        t = start + timedelta(days=i)
        label = ("MALO", "AKORAT", "MOC")[i % 3]
        episodes.append({
            "id": f"MEAL_{i}",
            "meal_time": t.isoformat(),
            "meal_detail": "Testoviny" if i % 2 else "Pizza",
            "carbohydrates_g": 55 + i % 5,
            "doses": [{
                "datetime": t.isoformat(),
                "research_units": float(3 + i % 4),
            }],
            "pattern": "ONE_DOSE",
            "structural_candidate": True,
            "feedback_history": [{
                "datetime": (t + timedelta(minutes=180)).isoformat(),
                "feedback": label,
            }],
        })
        cgm.append({
            "episode_id": f"MEAL_{i}",
            "research_only": True,
            "cgm": {"baseline": 7.5},
        })
    return (
        {"version": "SHADOW_HISTORY_V2_SEQUENCE", "episodes": episodes},
        {"version": "SHADOW_HISTORY_V2_1_CGM", "episodes": cgm},
    )


def test_trains_on_old_cases_only_and_returns_private_weights():
    h, g = fake_history()
    rows, _ = historical_rows(h, g)
    assert len(rows) == 120
    model = evaluate_and_fit(rows)
    assert model["training_cases"] == 96
    assert model["heldout_cases"] == 24
    assert model["training_before"] == rows[96]["when"]
    assert model["feature_count"] == FEATURE_COUNT
    assert len(model["weights"]) == len(LABELS)
    assert "MEAL_" not in json.dumps(model)
    assert "Testoviny" not in json.dumps(model)


def test_weights_learn_from_labels():
    h, g = fake_history()
    rows, _ = historical_rows(h, g)
    before = [[0.0] * FEATURE_COUNT for _ in LABELS]
    after = fit(rows)
    assert after != before
    assert abs(sum(probs(after, rows[0]["x"])) - 1) < 1e-10
    assert loss(rows, after) is not None


def test_rejects_unverified_and_ambiguous():
    h, g = fake_history()
    h["episodes"][0]["doses"][0]["research_units"] = None
    h["episodes"][1]["feedback_history"].append({
        "datetime": "2025-01-03T19:00:00", "feedback": "MOC",
    })
    rows, rejected = historical_rows(h, g)
    assert len(rows) == 118
    assert rejected["unverified_first_dose"] == 1
    assert rejected["missing_or_ambiguous_feedback"] == 1


def test_no_predictions_when_holdout_fails_or_when_history_is_future():
    h, g = fake_history()
    rows, _ = historical_rows(h, g)
    model = evaluate_and_fit(rows)
    x = rows[0]["x"]
    blocked = dict(model, outperforms_baseline=False)
    assert predict_model(blocked, x)["status"] == "MODEL_NOT_VALIDATED"
    approved = dict(model, outperforms_baseline=True)
    assert predict_model(approved, x, datetime(2025, 1, 1))["status"] == "FUTURE_INFORMATION_GUARD"
    answer = predict_model(approved, x, datetime(2026, 12, 6))
    assert answer["status"] == "RESEARCH_PREDICTION_AVAILABLE"
    assert abs(sum(answer["observed_feedback_probabilities"].values()) - 1) < 0.0002
    assert "recommended_units" not in answer


def test_research_annotation_never_changes_plan(tmp_path):
    h, g = fake_history()
    rows, _ = historical_rows(h, g)
    model = dict(evaluate_and_fit(rows), outperforms_baseline=True)
    filename = tmp_path / "model.json"
    filename.write_text(json.dumps(model))
    plan = {
        "status": "ESTIMATED",
        "estimated_units": 5.0,
        "evidence_snapshot": {"already": True},
    }
    clone = copy.deepcopy(plan)
    input_data = {
        "planned_meal": {"description": "Pizza", "carbohydrates_g": 60},
        "glucose": {"current": 8.0},
    }
    env = {
        "SHADOW_OUTCOME_RESEARCH_ENABLED": "1",
        "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "right-user",
        "SHADOW_OUTCOME_MODEL_FILE": str(filename),
    }
    assert attach_learned_outcome_research(
        result=plan, user_id="wrong-user",
        decision_at=datetime(2026, 12, 6),
        input_snapshot=input_data, environment=env,
    ) is plan
    enriched = attach_learned_outcome_research(
        result=plan, user_id="right-user",
        decision_at=datetime(2026, 12, 6),
        input_snapshot=input_data, environment=env,
    )
    assert plan == clone
    assert enriched["estimated_units"] == plan["estimated_units"]
    assert enriched["status"] == plan["status"]
    assert enriched["evidence_snapshot"]["already"] is True
    assert enriched["evidence_snapshot"]["outcome_learning_v4_research"]["status"] == "RESEARCH_PREDICTION_AVAILABLE"


def test_invalid_model_file_fails_closed(tmp_path):
    p = tmp_path / "model.json"
    p.write_text("{}")
    plan = {"status": "ABSTAIN", "abstain_reason": "no_data"}
    ret = attach_learned_outcome_research(
        result=plan, user_id="owner",
        decision_at=datetime(2026, 12, 6),
        input_snapshot={"planned_meal": {"description": "Pizza", "carbohydrates_g": 50}},
        environment={
            "SHADOW_OUTCOME_RESEARCH_ENABLED": "1",
            "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID": "owner",
            "SHADOW_OUTCOME_MODEL_FILE": str(p),
        },
    )
    assert ret["status"] == "ABSTAIN"
    assert ret["evidence_snapshot"]["outcome_learning_v4_research"]["status"] == "NO_ESTIMATED_PLAN"
