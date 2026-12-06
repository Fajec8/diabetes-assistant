"""Shadow Feedback Learning V5: reproducible, on-demand incremental learning.

Purpose: predict self-reported feedback MALO/AKORAT/MOC. Does not select,
increase or alter insulin dose, correction, strategy, or injection time.

The immutable V4 archive model is the starting checkpoint (meals only).
New, explicit labels from *completed* decision sessions are replayed in
chronological order before each NEW decision. No migration or worker needed.
It is deterministic across Render restarts because the DB is the source
of truth. Historical labels that arrived AFTER a decision are never used
to predict that earlier decision.
"""
from __future__ import annotations

import json
import math
import os
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.services.meal_pattern_research import meal_description
from app.services.shadow_outcome_learning_v4 import (
    FEATURE_COUNT, LABELS, VERSION as ARCHIVE_VERSION, number, probs, vector,
)

VERSION = "SHADOW_FEEDBACK_LEARNING_V5"
ENABLED = "SHADOW_FEEDBACK_V5_ENABLED"
OWNER = "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID"
MODEL_FILE = "SHADOW_FEEDBACK_V5_ARCHIVE_MODEL_FILE"
MAX_HISTORY = 1000
MIN_EVALUATION = 20
MIN_NO_MEAL_PREDICTIONS = 25
LEARNING_RATE = 0.035
PASSES_PER_CASE = 3
LABEL_MAP = {
    "MALO": "MALO",
    "AKORAT": "AKORAT",
    "MOC": "MOC",
    # Stored in MealAssessment on other screens; no implicit join is made.
    "TOO_LITTLE": "MALO",
    "OK": "AKORAT",
    "TOO_MUCH": "MOC",
}


def _utc(value: Any) -> datetime | None:
    try:
        if isinstance(value, datetime):
            when = value
        else:
            when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if when.tzinfo is None:
            return when.replace(tzinfo=timezone.utc)
        return when.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _label(value: Any) -> int | None:
    key = str(value).strip().upper()
    return LABELS.index(LABEL_MAP[key]) if key in LABEL_MAP else None


def _valid_weights(value: Any) -> bool:
    return (
        isinstance(value, list) and len(value) == len(LABELS)
        and all(
            isinstance(row, list) and len(row) == FEATURE_COUNT
            and all(number(item) is not None and abs(float(item)) < 1000 for item in row)
            for row in value
        )
    )


@lru_cache(maxsize=3)
def _load_model(path: str, mtime_ns: int, size: int) -> dict:
    del mtime_ns, size
    doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if (
        doc.get("version") != ARCHIVE_VERSION
        or doc.get("labels") != list(LABELS)
        or doc.get("feature_count") != FEATURE_COUNT
        or doc.get("outperforms_baseline") is not True
        or not _valid_weights(doc.get("weights"))
        or _utc(doc.get("latest_training_date")) is None
    ):
        raise ValueError("Invalid / unvalidated V4 checkpoint")
    return doc


def load_archive_model(env: dict | Any) -> dict | None:
    name = str(env.get(MODEL_FILE, "")).strip()
    if not name:
        return None
    try:
        p = Path(name).expanduser().resolve(strict=True)
        stat = p.stat()
        if p.suffix.lower() != ".json" or not 0 < stat.st_size <= 100_000:
            return None
        return _load_model(str(p), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _snapshot_features(snapshot: dict, first_units: float, strategy: str) -> list:
    planned = snapshot.get("planned_meal")
    food = meal_description(planned) if isinstance(planned, dict) else ""
    glucose = snapshot.get("glucose") or {}
    if not isinstance(glucose, dict):
        glucose = {}
    return vector(
        food=food,
        carbs=(planned or {}).get("carbohydrates_g") if isinstance(planned, dict) else None,
        first_units=first_units,
        glucose=glucose.get("current"),
        delta=glucose.get("delta_30m"),
        two_doses=(strategy == "SPLIT"),
    )


def feedback_example(
    *,
    input_snapshot: Any,
    user_plan: Any,
    outcome_snapshot: Any,
    decision_at: Any,
    evaluated_at: Any,
    recorded_at: Any,
    prediction_at: Any,
    archive_cutoff: Any = None,
) -> dict | None:
    """Only causally available user feedback on a PRIOR, completed plan.

    The USER plan is not a verified administered dose. V5 learns reported
    satisfaction conditional on an earlier *recorded plan*, not the medical
    adequacy or the safety of a dose.
    """
    when = _utc(decision_at)
    feedback_when = _utc(evaluated_at)
    recorded = _utc(recorded_at)
    now = _utc(prediction_at)
    cutoff = _utc(archive_cutoff) if archive_cutoff is not None else None
    if (
        when is None or feedback_when is None or recorded is None or now is None
        or not (when < feedback_when < now and when < recorded < now)
        or (cutoff is not None and when.date() <= cutoff.date())
        or not isinstance(input_snapshot, dict)
        or not isinstance(outcome_snapshot, dict)
        or not isinstance(user_plan, dict)
    ):
        return None
    y = _label(outcome_snapshot.get("user_insulin_feedback"))
    if y is None:
        return None
    strategy = user_plan.get("strategy")
    units = number(user_plan.get("first_dose_units"))
    total = number(user_plan.get("total_novorapid_units"))
    if (
        user_plan.get("status") != "PLAN"
        or strategy not in ("SINGLE", "SPLIT")
        or units is None or not 0 < units <= 50
        or total is None or not 0 < total <= 100
    ):
        return None
    planned = input_snapshot.get("planned_meal")
    if isinstance(planned, dict):
        carbs = number(planned.get("carbohydrates_g"))
        if carbs is None or not 0 < carbs <= 300:
            return None
        context = "MEAL"
    elif planned is None:
        context = "NO_MEAL"
    else:
        return None
    return {
        "when": when.isoformat(),
        "available_at": max(feedback_when, recorded).isoformat(),
        "context": context,
        "x": _snapshot_features(input_snapshot, units, strategy),
        "y": y,
    }


def _softmax_loss(p: list[float], y: int) -> float:
    return -math.log(max(1e-12, p[y]))


def _learn_one(weights: list[list[float]], x: list[float], y: int) -> None:
    """Bounded multinomial online gradient update, deterministic."""
    for _ in range(PASSES_PER_CASE):
        p = probs(weights, x)
        for k in range(len(LABELS)):
            residual = (1.0 if y == k else 0.0) - p[k]
            for j in range(FEATURE_COUNT):
                weights[k][j] += LEARNING_RATE * (
                    residual * x[j] - (0.0 if j == 0 else 0.001 * weights[k][j])
                )
                weights[k][j] = max(-20.0, min(20.0, weights[k][j]))


def replay_feedback(rows: list[dict], archive_model: dict | None,
                    context: str) -> dict:
    """Replay labels in time order; evaluate EACH before learning it."""
    if context == "MEAL":
        if archive_model is None or not _valid_weights(archive_model.get("weights")):
            return {"status": "ARCHIVE_CHECKPOINT_MISSING", "replayed_cases": 0}
        original = archive_model["weights"]
        base_count = archive_model.get("case_count", 0)
    else:
        original = [[0.0] * FEATURE_COUNT for _ in LABELS]
        base_count = 0
    weights = [list(row) for row in original]
    recent = sorted(
        (row for row in rows if row.get("context") == context),
        key=lambda r: (r["available_at"], r["when"]),
    )
    counts = Counter()
    before = after = 0.0
    # Reading all previous examples and replaying allows new labels to change
    # future forecasts without storing model weights on Render's ephemeral FS.
    for row in recent:
        x, y = row["x"], row["y"]
        if len(x) != FEATURE_COUNT or y not in range(len(LABELS)):
            continue
        before += _softmax_loss(probs(original, x), y)
        after += _softmax_loss(probs(weights, x), y)  # prequential
        counts[LABELS[y]] += 1
        _learn_one(weights, x, y)
    n = sum(counts.values())
    evaluation = (
        "INSUFFICIENT_FOLLOWUP_CASES" if n < MIN_EVALUATION
        else "BETTER_THAN_FIXED_CHECKPOINT" if after < before
        else "NO_MEASURED_IMPROVEMENT"
    )
    return {
        "status": "READY",
        "weights": weights,
        "base_cases": base_count,
        "replayed_cases": n,
        "counts": {label: counts[label] for label in LABELS},
        "prequential_logloss_adaptive": round(after / n, 5) if n else None,
        "prequential_logloss_fixed": round(before / n, 5) if n else None,
        "evaluation": evaluation,
    }


def infer(snapshot: dict, estimated_units: Any,
          archive_model: dict | None, rows: list[dict]) -> dict:
    meal = isinstance(snapshot.get("planned_meal"), dict)
    context = "MEAL" if meal else "NO_MEAL"
    replay = replay_feedback(rows, archive_model, context)
    status = replay.get("status")
    if status != "READY":
        return {"status": status, "context": context, "replayed_cases": 0}
    # Without a new candidate dose we cannot compare a specific recorded
    # *plan*. Do not fabricate a counterfactual estimate.
    units = number(estimated_units)
    if units is None or not 0 < units <= 50:
        return {
            "status": "NO_ESTIMATED_PLAN",
            "context": context,
            "replayed_cases": replay["replayed_cases"],
            "learning_evaluation": replay["evaluation"],
        }
    if context == "NO_MEAL" and replay["replayed_cases"] < MIN_NO_MEAL_PREDICTIONS:
        return {
            "status": "NOT_ENOUGH_NO_MEAL_FEEDBACK",
            "context": context,
            "replayed_cases": replay["replayed_cases"],
        }
    x = _snapshot_features(snapshot, units, "SINGLE")
    p = probs(replay["weights"], x)
    return {
        "status": "RESEARCH_PREDICTION_AVAILABLE",
        "context": context,
        "archive_training_cases": replay["base_cases"],
        "new_feedback_cases": replay["replayed_cases"],
        "new_feedback_counts": replay["counts"],
        "learning_evaluation": replay["evaluation"],
        "prequential_logloss_adaptive": replay["prequential_logloss_adaptive"],
        "prequential_logloss_fixed": replay["prequential_logloss_fixed"],
        "predicted_user_feedback": {
            name: round(p[i], 4) for i, name in enumerate(LABELS)
        },
        "limit": "Prediction of reported feedback, not verified administered insulin or dosing advice.",
    }


def _get_past_feedback(db, user_id, decision_at, cutoff):
    """Query only THIS user's completed, previously evaluated sessions."""
    from sqlalchemy import and_, select
    from app.models.action_plan import ActionPlan
    from app.models.decision_outcome import DecisionOutcome
    from app.models.decision_session import DecisionSession

    # Database records are ordered newest first to cap server workload.
    query = (
        select(DecisionSession, DecisionOutcome, ActionPlan)
        .join(DecisionOutcome, DecisionOutcome.session_id == DecisionSession.id)
        .join(
            ActionPlan,
            and_(
                ActionPlan.session_id == DecisionSession.id,
                ActionPlan.source == "USER",
            ),
        )
        .where(
            DecisionSession.user_id == user_id,
            DecisionSession.status == "COMPLETED",
            DecisionSession.decision_at < decision_at,
            DecisionOutcome.evaluated_at.is_not(None),
            DecisionOutcome.evaluated_at < decision_at,
            DecisionOutcome.created_at < decision_at,
        )
        .order_by(DecisionSession.decision_at.desc())
        .limit(MAX_HISTORY)
    )
    found = db.execute(query).all()
    result = []
    for session, outcome, plan in found:
        if not (outcome.outcome_snapshot or {}).get("user_insulin_feedback"):
            continue
        item = feedback_example(
            input_snapshot=session.input_snapshot,
            user_plan={
                "status": plan.status,
                "strategy": plan.strategy,
                "first_dose_units": plan.first_dose_units,
                "total_novorapid_units": plan.total_novorapid_units,
            },
            outcome_snapshot=outcome.outcome_snapshot,
            decision_at=session.decision_at,
            evaluated_at=outcome.evaluated_at,
            recorded_at=outcome.created_at,
            prediction_at=decision_at,
            archive_cutoff=(
                cutoff if isinstance(session.input_snapshot.get("planned_meal"), dict)
                else None
            ),
        )
        if item is not None:
            result.append(item)
    return result


def attach_feedback_learning_v5(
    *, db, result: dict, user_id, decision_at, input_snapshot: dict,
    environment=None,
) -> dict:
    """Add versioned research evidence only; return original on DB errors."""
    env = os.environ if environment is None else environment
    if str(env.get(ENABLED, "")).lower().strip() not in ("1", "true", "yes"):
        return result
    owner = str(env.get(OWNER, "")).lower().strip()
    if not owner or str(user_id).lower().strip() != owner:
        return result
    model = load_archive_model(env)
    cutoff = model.get("latest_training_date") if model else None
    try:
        rows = _get_past_feedback(db, user_id, decision_at, cutoff)
        if model is None and isinstance(input_snapshot.get("planned_meal"), dict):
            finding = {"status": "ARCHIVE_CHECKPOINT_MISSING", "new_feedback_cases": len(rows)}
        else:
            finding = infer(input_snapshot, result.get("estimated_units"), model, rows)
    except Exception:
        finding = {"status": "FEEDBACK_RESEARCH_UNAVAILABLE"}
    new = dict(result)
    evidence = dict(new.get("evidence_snapshot") or {})
    evidence["feedback_learning_v5_research"] = {
        "version": VERSION,
        "research_only": True,
        "not_a_dosing_recommendation": True,
        **finding,
    }
    new["evidence_snapshot"] = evidence
    return new
