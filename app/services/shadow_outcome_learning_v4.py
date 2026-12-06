"""Research-only supervised learning from historical meal feedback.

Predicts *recorded retrospective feedback labels* (MALO / AKORAT / MOC).
Labels are subjective and observational, NOT clinically verified dose adequacy.
No treatment recommendations, insulin quantities, split schedules or corrections.
"""
from __future__ import annotations

import json
import math
import os
from collections import Counter
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from app.services.meal_pattern_research import NAMES, food_category, meal_description

VERSION = "SHADOW_OUTCOME_FEEDBACK_LEARNING_V4"
LABELS = ("MALO", "AKORAT", "MOC")
FOODS = tuple(sorted(NAMES))
FEATURE_COUNT = 8 + len(FOODS)
ENABLED = "SHADOW_OUTCOME_RESEARCH_ENABLED"
OWNER = "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID"
MODEL_FILE = "SHADOW_OUTCOME_MODEL_FILE"


def number(value):
    try:
        if value is None or value == "" or isinstance(value, bool):
            return None
        val = float(value)
        return val if math.isfinite(val) else None
    except (ValueError, TypeError):
        return None


def bounded(value, scale, limit):
    v = number(value)
    return 0.0 if v is None else max(-limit, min(limit, v / scale))


def vector(*, food, carbs, first_units, glucose=None, delta=None, two_doses=False):
    """Features known by the time of the *first* historical injection.

    two_doses is retrospective behavior and must not be interpreted as a
    prospective strategy recommendation. Used ONLY to describe old records.
    """
    category = food_category(food)
    result = [
        1.0,
        bounded(carbs, 50, 5),
        bounded(first_units, 5, 6),
        bounded(glucose, 10, 4),
        1.0 if number(glucose) is None else 0.0,
        bounded(delta, 2, 4),
        1.0 if number(delta) is None else 0.0,
        1.0 if two_doses else 0.0,
    ]
    return result + [1.0 if category == name else 0.0 for name in FOODS]


def parse_date(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except (ValueError, TypeError):
        return None


def historical_rows(history, cgm_history=None):
    """Construct de-identified labelled cases with no free text in outputs.

    Reject unverified insulin amounts, non-unique feedback, missing carbs,
    and notes without a post-meal timestamp. Require all events to be
    chronologically consistent to minimize label leakage.
    """
    if history.get("version") != "SHADOW_HISTORY_V2_SEQUENCE":
        raise ValueError("Unexpected history version")
    cgm_index = {}
    if cgm_history is not None:
        if cgm_history.get("version") != "SHADOW_HISTORY_V2_1_CGM":
            raise ValueError("Unexpected CGM history version")
        cgm_index = {
            row["episode_id"]: row.get("cgm")
            for row in cgm_history.get("episodes", [])
            if isinstance(row, dict) and isinstance(row.get("episode_id"), str)
            and row.get("research_only") is True
            and isinstance(row.get("cgm"), dict)
        }
    rows = []
    rejected = Counter()
    for ep in history.get("episodes", []):
        if not isinstance(ep, dict) or ep.get("structural_candidate") is not True:
            rejected["untrusted"] += 1
            continue
        if ep.get("pattern") not in {"ONE_DOSE", "SPLIT_CANDIDATE"}:
            rejected["ambiguous_strategy"] += 1
            continue
        date = parse_date(ep.get("meal_time"))
        carbs = number(ep.get("carbohydrates_g"))
        doses = ep.get("doses") or []
        if date is None or carbs is None or not 0 < carbs <= 300 or not doses:
            rejected["missing_input"] += 1
            continue
        first = doses[0]
        if not isinstance(first, dict):
            rejected["invalid_dose"] += 1
            continue
        units = number(first.get("research_units"))
        first_at = parse_date(first.get("datetime"))
        if units is None or units <= 0 or units > 50 or first_at is None:
            rejected["unverified_first_dose"] += 1
            continue
        if abs((date - first_at).total_seconds()) > 60 * 45:
            rejected["first_dose_not_at_meal"] += 1
            continue
        feedback = ep.get("feedback_history") or []
        labels = {
            entry.get("feedback")
            for entry in feedback
            if isinstance(entry, dict)
            and entry.get("feedback") in LABELS
            and (when := parse_date(entry.get("datetime"))) is not None
            and when > date
        }
        if len(labels) != 1:
            rejected["missing_or_ambiguous_feedback"] += 1
            continue
        cgm = cgm_index.get(ep.get("id")) or {}
        glucose = number(cgm.get("baseline"))
        row = {
            "when": date.isoformat(),
            "x": vector(
                food=ep.get("meal_detail") or "",
                carbs=carbs,
                first_units=units,
                glucose=glucose,
                delta=None,
                two_doses=ep.get("pattern") == "SPLIT_CANDIDATE",
            ),
            "y": LABELS.index(next(iter(labels))),
        }
        rows.append(row)
    rows.sort(key=lambda r: r["when"])
    return rows, dict(rejected)


def probs(weights, features):
    scores = [sum(w * x for w, x in zip(row, features)) for row in weights]
    maximum = max(scores)
    exps = [math.exp(s - maximum) for s in scores]
    total = sum(exps)
    return [v / total for v in exps]


def fit(rows, epochs=160, learning_rate=0.015, reg=0.01):
    """Simple deterministic multinomial logistic learner, no external packages."""
    if not rows:
        raise ValueError("No learning cases")
    weights = [[0.0] * FEATURE_COUNT for _ in LABELS]
    # Do not let training order imply access to validation cases.
    for _ in range(epochs):
        gradients = [[0.0] * FEATURE_COUNT for _ in LABELS]
        for row in rows:
            x = row["x"]
            p = probs(weights, x)
            for k in range(len(LABELS)):
                residual = p[k] - (1 if row["y"] == k else 0)
                for j in range(FEATURE_COUNT):
                    gradients[k][j] += residual * x[j]
        scale = 1.0 / len(rows)
        for k in range(len(LABELS)):
            for j in range(FEATURE_COUNT):
                penalty = 0 if j == 0 else reg * weights[k][j]
                weights[k][j] -= learning_rate * (
                    gradients[k][j] * scale + penalty
                )
    return weights


def loss(rows, weights=None, baseline=None):
    if not rows:
        return None
    score = 0.0
    for row in rows:
        p = probs(weights, row["x"]) if weights is not None else baseline
        score -= math.log(max(1e-12, p[row["y"]]))
    return round(score / len(rows), 6)


def evaluate_and_fit(rows):
    if len(rows) < 80:
        raise ValueError("Not enough labelled cases")
    pivot = int(len(rows) * 0.8)
    train, test = rows[:pivot], rows[pivot:]
    weights = fit(train)
    counts = Counter(row["y"] for row in train)
    # Smoothed empirical probabilities are a meaningful baseline.
    prior = [(counts[i] + 1) / (len(train) + len(LABELS)) for i in range(len(LABELS))]
    trained_loss = loss(test, weights=weights)
    baseline_loss = loss(test, baseline=prior)
    return {
        "version": VERSION,
        "research_only": True,
        "not_for_insulin_dosing": True,
        "label_meaning": "subjective_historical_feedback_not_clinical_outcome",
        "case_count": len(rows),
        "training_cases": len(train),
        "heldout_cases": len(test),
        "training_before": test[0]["when"],
        "latest_training_date": rows[-1]["when"][:10],
        "heldout_logloss": trained_loss,
        "baseline_logloss": baseline_loss,
        "outperforms_baseline": trained_loss < baseline_loss,
        "validation_status": (
            "PRELIMINARY_HOLDOUT_BETTER_THAN_BASELINE"
            if trained_loss < baseline_loss
            else "NO_DEMONSTRATED_IMPROVEMENT"
        ),
        # Train final weights on all labelled historical cases for *future* studies.
        "weights": fit(rows),
        "feature_count": FEATURE_COUNT,
        "labels": list(LABELS),
    }


def predict_model(model, features, decision_at=None):
    """Return research probabilities only if heldout results beat baseline."""
    if not isinstance(model, dict) or model.get("version") != VERSION:
        return {"status": "MODEL_UNAVAILABLE"}
    if model.get("outperforms_baseline") is not True:
        return {"status": "MODEL_NOT_VALIDATED"}
    if model.get("labels") != list(LABELS) or model.get("feature_count") != FEATURE_COUNT:
        return {"status": "MODEL_UNAVAILABLE"}
    if decision_at is not None:
        cutoff = parse_date(model.get("latest_training_date"))
        if cutoff is None or parse_date(decision_at) is None or parse_date(decision_at) <= cutoff:
            return {"status": "FUTURE_INFORMATION_GUARD"}
    try:
        w = model["weights"]
        if len(w) != len(LABELS) or any(
            len(item) != FEATURE_COUNT or
            any(number(value) is None or abs(float(value)) > 1e4 for value in item)
            for item in w
        ):
            raise ValueError("Invalid weights")
        p = probs(w, features)
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"status": "MODEL_UNAVAILABLE"}
    return {
        "status": "RESEARCH_PREDICTION_AVAILABLE",
        "observed_feedback_probabilities": {
            name: round(p[i], 4) for i, name in enumerate(LABELS)
        },
        "interpretation": (
            "Predicted self-reported historical feedback for an observed "
            "pattern; not physiological dose adequacy and not a treatment decision."
        ),
    }


@lru_cache(maxsize=3)
def _load_model(path, stamp, size):
    del stamp, size
    doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(doc, dict):
        raise ValueError("Not a model document")
    return doc


def attach_learned_outcome_research(
    *, result, user_id, decision_at, input_snapshot, environment=None,
):
    """Fail closed: add evidence only, never modify doses or strategy."""
    env = os.environ if environment is None else environment
    if str(env.get(ENABLED, "")).lower().strip() not in ("1", "true", "yes"):
        return result
    owner = str(env.get(OWNER, "")).lower().strip()
    if not owner or str(user_id).lower().strip() != owner:
        return result
    path = str(env.get(MODEL_FILE, "")).strip()
    finding = {"status": "MODEL_UNAVAILABLE"}
    planned = input_snapshot.get("planned_meal")
    if isinstance(planned, dict) and path:
        try:
            file = Path(path).expanduser().resolve(strict=True)
            stat = file.stat()
            if stat.st_size > 100_000 or file.suffix != ".json":
                raise ValueError("Invalid model file")
            model = _load_model(str(file), stat.st_mtime_ns, stat.st_size)
            # Original Shadow estimator result is used only as a candidate
            # input variable. This layer can NEVER alter that estimate.
            units = number(result.get("estimated_units"))
            current_glucose = input_snapshot.get("glucose") or {}
            current_glucose = current_glucose if isinstance(current_glucose, dict) else {}
            if units is None or units <= 0:
                finding = {"status": "NO_ESTIMATED_PLAN"}
            else:
                x = vector(
                    food=meal_description(planned),
                    carbs=planned.get("carbohydrates_g"),
                    first_units=units,
                    glucose=current_glucose.get("current"),
                    delta=None,
                    two_doses=False,
                )
                finding = predict_model(model, x, decision_at)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            finding = {"status": "MODEL_UNAVAILABLE"}
    elif not isinstance(planned, dict):
        finding = {"status": "NO_MEAL_NOT_SUPPORTED"}
    updated = dict(result)
    evidence = dict(updated.get("evidence_snapshot") or {})
    evidence["outcome_learning_v4_research"] = {
        "version": VERSION,
        "research_only": True,
        "not_a_dosing_recommendation": True,
        **finding,
    }
    updated["evidence_snapshot"] = evidence
    return updated
