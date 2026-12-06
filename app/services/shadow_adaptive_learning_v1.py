"""Adaptive retrospective evidence for completed Shadow sessions.

Research-only: this module never recommends insulin units, SINGLE/SPLIT,
injection timing, corrections, or changes any computed plan field.

Only the exact configured owner may use their historical decisions. Future
information is excluded; output is aggregated without IDs or raw CGM traces.
"""
from __future__ import annotations

import math
import os
from collections import Counter
from datetime import datetime
from typing import Any, Mapping

from app.services.meal_pattern_research import food_category, meal_description

VERSION = "SHADOW_ADAPTIVE_RESEARCH_V1"
ENABLED_KEY = "SHADOW_ADAPTIVE_RESEARCH_ENABLED"
OWNER_KEY = "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID"
MAX_HISTORY = 500
MAX_COMPARABLE = 80


def _number(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _context(snapshot: Mapping[str, Any]) -> dict:
    planned = snapshot.get("planned_meal")
    glucose = snapshot.get("glucose") or {}
    if not isinstance(glucose, dict):
        glucose = {}

    is_meal = isinstance(planned, dict)
    food = food_category(meal_description(planned)) if is_meal else None

    return {
        "context": "PLANNED_MEAL" if is_meal else "NO_PLANNED_MEAL",
        "food_group": food,
        "carbs": _number(planned.get("carbohydrates_g")) if is_meal else None,
        "glucose": _number(glucose.get("current")),
        "delta_30m": _number(glucose.get("delta_30m")),
    }


def _comparable(current: dict, previous: dict) -> bool:
    if current["context"] != previous["context"]:
        return False

    current_glucose = current["glucose"]
    older_glucose = previous["glucose"]
    if current_glucose is None or older_glucose is None:
        return False
    if abs(current_glucose - older_glucose) > 2.0:
        return False

    if current["context"] == "PLANNED_MEAL":
        # OTHER is too broad: do not claim that unrelated foods are alike.
        if current["food_group"] in (None, "OTHER"):
            return False
        if current["food_group"] != previous["food_group"]:
            return False
        if current["carbs"] is None or previous["carbs"] is None:
            return False
        if abs(current["carbs"] - previous["carbs"]) > 25.0:
            return False

    a, b = current["delta_30m"], previous["delta_30m"]
    if a is not None and b is not None and abs(a - b) > 1.5:
        return False

    return True


def summarize_matches(
    current_snapshot: dict,
    histories: list[dict],
) -> dict:
    """Summarize prior completed cases; never output dosing instructions.

    Expected historical row: {input_snapshot, strategy, outcome}.
    Strategies refer to *recorded plans*, not verified injections.
    """
    now_context = _context(current_snapshot)
    cases = []
    for row in histories:
        snap = row.get("input_snapshot")
        if not isinstance(snap, dict) or not _comparable(now_context, _context(snap)):
            continue
        outcome = row.get("outcome")
        if not isinstance(outcome, dict):
            continue
        cases.append(row)
        if len(cases) >= MAX_COMPARABLE:
            break

    if not cases:
        return {
            "version": VERSION,
            "research_only": True,
            "not_a_dosing_recommendation": True,
            "context": now_context["context"],
            "food_group": now_context["food_group"],
            "status": "NO_COMPARABLE_OUTCOMES",
            "comparable_cases": 0,
            "observed_plan_strategies": {"SINGLE": 0, "SPLIT": 0, "OTHER_OR_UNKNOWN": 0},
            "observed_outcomes": {
                "low_recorded": 0, "high_recorded": 0,
                "neither_flagged_with_followup": 0, "insufficient_followup": 0
            },
            "action": None,
            "recommended_units": None,
            "recommended_timing_minutes": None,
        }

    strategies = Counter()
    observations = Counter()
    for row in cases:
        strategy = row.get("strategy")
        strategies[strategy if strategy in ("SINGLE", "SPLIT") else "OTHER_OR_UNKNOWN"] += 1
        out = row["outcome"]
        followup = (
            _number(out.get("glucose_120m")) is not None
            or _number(out.get("glucose_180m")) is not None
        )
        if not followup:
            observations["insufficient_followup"] += 1
        elif out.get("low_detected") is True:
            observations["low_recorded"] += 1
        elif out.get("high_detected") is True:
            observations["high_recorded"] += 1
        else:
            # NOT a claim that glucose control was optimal.
            observations["neither_flagged_with_followup"] += 1

    return {
        "version": VERSION,
        "research_only": True,
        "not_a_dosing_recommendation": True,
        "context": now_context["context"],
        "food_group": now_context["food_group"],
        "status": "COMPARABLE_OUTCOMES_AVAILABLE",
        "comparable_cases": len(cases),
        "observed_plan_strategies": {
            name: strategies[name] for name in ("SINGLE", "SPLIT", "OTHER_OR_UNKNOWN")
        },
        "observed_outcomes": {
            name: observations[name] for name in (
                "low_recorded", "high_recorded",
                "neither_flagged_with_followup", "insufficient_followup"
            )
        },
        "limitations": [
            "High glucose alone does not establish inadequate insulin.",
            "Recorded plans are not verified administered injections.",
            "Matching is coarse; activity, active insulin and basal status may differ.",
            "Not validated for therapy decisions."
        ],
        "action": None,
        "recommended_units": None,
        "recommended_timing_minutes": None,
    }


def attach_adaptive_research(
    *,
    db,
    result: dict,
    user_id,
    decision_at: datetime,
    input_snapshot: dict,
    environment: Mapping[str, str] | None = None,
) -> dict:
    """Attach private retrospective metadata; preserve the estimator output.

    Fail closed if disabled, wrong user, database failure or missing outcomes.
    """
    env = os.environ if environment is None else environment
    if str(env.get(ENABLED_KEY, "")).strip().lower() not in ("1", "true", "yes"):
        return result

    owner = str(env.get(OWNER_KEY, "")).strip().lower()
    if not owner or str(user_id).strip().lower() != owner:
        return result

    try:
        from sqlalchemy import and_, select
        from app.models.action_plan import ActionPlan
        from app.models.decision_outcome import DecisionOutcome
        from app.models.decision_session import DecisionSession

        rows = db.execute(
            select(DecisionSession, DecisionOutcome, ActionPlan)
            .join(
                DecisionOutcome,
                DecisionOutcome.session_id == DecisionSession.id,
            )
            .outerjoin(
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
            )
            .order_by(DecisionSession.decision_at.desc())
            .limit(MAX_HISTORY)
        ).all()
        historical = []
        for prior, outcome, plan in rows:
            historical.append({
                "input_snapshot": prior.input_snapshot,
                "strategy": plan.strategy if plan is not None else None,
                "outcome": {
                    "glucose_120m": outcome.glucose_120m,
                    "glucose_180m": outcome.glucose_180m,
                    "low_detected": outcome.low_detected,
                    "high_detected": outcome.high_detected,
                },
            })

        evidence = summarize_matches(input_snapshot, historical)
        updated = dict(result)
        snapshot = updated.get("evidence_snapshot")
        snapshot = dict(snapshot) if isinstance(snapshot, dict) else {}
        snapshot["adaptive_learning_research"] = evidence
        updated["evidence_snapshot"] = snapshot
        return updated
    except Exception:
        # Research annotations must not affect core Shadow plan availability.
        return result
