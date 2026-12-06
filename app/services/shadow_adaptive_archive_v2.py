"""Private, aggregated retrospective research from the Dexcom history.

No treatment instruction, insulin-unit adjustment, SINGLE/SPLIT selection,
correction amount, or timing leaves this module. The archive is supplementary
to the existing completed-session learning in V1.

Only the original owner may access its aggregates. Neither raw episodes nor
individual CGM values are needed on the Render service.
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from app.services.meal_pattern_research import NAMES, food_category, meal_description

VERSION = "SHADOW_ADAPTIVE_ARCHIVE_RESEARCH_V2"
SUMMARY_VERSION = "SHADOW_ADAPTIVE_ARCHIVE_AGGREGATE_V2"
ENABLED_KEY = "SHADOW_ADAPTIVE_ARCHIVE_ENABLED"
OWNER_KEY = "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID"
SUMMARY_KEY = "SHADOW_ADAPTIVE_ARCHIVE_SUMMARY_FILE"
MIN_GROUP_SIZE = 8

PATTERNS = (
    "ONE_DOSE",
    "SPLIT_CANDIDATE",
    "SMALL_SECOND_DOSE_AMBIGUOUS",
    "CORRECTION_CANDIDATE_AFTER_MALO",
)
OUTCOMES = (
    "cases",
    "cgm_followup",
    "low_cgm_observed",
    "very_low_cgm_observed",
    "high_cgm_at_180",
    "feedback_malo",
    "feedback_akorat",
    "feedback_moc",
)


def _number(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        value = float(value)
        if math.isfinite(value):
            return value
    except (ValueError, TypeError):
        pass
    return None


def carbs_band(value: Any) -> str | None:
    value = _number(value)
    if value is None or value < 0 or value > 300:
        return None
    if value < 25:
        return "00-24"
    if value < 50:
        return "25-49"
    if value < 75:
        return "50-74"
    if value < 100:
        return "75-99"
    return "100+"


def glucose_band(value: Any) -> str | None:
    value = _number(value)
    if value is None or value <= 0 or value >= 40:
        return None
    if value < 6:
        return "<6"
    if value < 10:
        return "6-9.9"
    return "10+"


def _validate_stats(group: Any) -> bool:
    if not isinstance(group, dict):
        return False
    if not isinstance(group.get("total"), int) or group["total"] < 0:
        return False
    strategies = group.get("patterns")
    if not isinstance(strategies, dict) or set(strategies) != set(PATTERNS):
        return False
    count = 0
    for name in PATTERNS:
        row = strategies[name]
        if not isinstance(row, dict) or set(row) != set(OUTCOMES):
            return False
        if any(not isinstance(row[k], int) or isinstance(row[k], bool) or row[k] < 0
               for k in OUTCOMES):
            return False
        if any(row[k] > row["cases"] for k in OUTCOMES if k != "cases"):
            return False
        if row["very_low_cgm_observed"] > row["low_cgm_observed"]:
            return False
        if row["low_cgm_observed"] > row["cgm_followup"]:
            return False
        if row["high_cgm_at_180"] > row["cgm_followup"]:
            return False
        count += row["cases"]
    return count == group["total"]


@lru_cache(maxsize=3)
def _load_summary(path_str: str, mtime_ns: int, size: int) -> dict:
    del mtime_ns, size
    p = Path(path_str)
    document = json.loads(p.read_text(encoding="utf-8-sig"))
    if (
        not isinstance(document, dict)
        or document.get("version") != SUMMARY_VERSION
        or document.get("aggregate_only") is not True
        or document.get("research_only") is not True
        or document.get("not_for_insulin_dosing") is not True
        or not isinstance(document.get("latest_meal_date"), str)
        or not isinstance(document.get("groups"), dict)
    ):
        raise ValueError("Invalid archive aggregate")
    # Validate all rows, not just the current category.
    for category, grouping in document["groups"].items():
        if category not in NAMES or not isinstance(grouping, dict):
            raise ValueError("Unexpected category")
        if not _validate_stats(grouping.get("all")):
            raise ValueError("Invalid total group")
        for key in ("by_carbs", "by_carbs_and_glucose"):
            groups = grouping.get(key)
            if not isinstance(groups, dict):
                raise ValueError("Missing groups")
            if not all(isinstance(k, str) and _validate_stats(v)
                       for k, v in groups.items()):
                raise ValueError("Invalid subgroup")
    datetime.fromisoformat(document["latest_meal_date"])
    return document


def summarize_archive(snapshot: dict, aggregate: dict, decision_at: datetime) -> dict:
    """Choose best supported aggregate; never infer or prescribe a dose."""
    planned = snapshot.get("planned_meal")
    result = {
        "version": VERSION,
        "research_only": True,
        "not_a_dosing_recommendation": True,
        "status": "NOT_APPLICABLE",
        "context": "PLANNED_MEAL" if isinstance(planned, dict) else "NO_PLANNED_MEAL",
        "food_group": None,
        "scope": None,
        "comparable_cases": 0,
        "observed_plan_patterns": None,
        "observed_outcomes_by_pattern": None,
        "suggested_strategy": None,
        "recommended_units": None,
        "recommended_timing_minutes": None,
    }
    # The archived dataset is meal-linked; no-meal corrections are instead
    # handled by completed-session research in Adaptive V1.
    if not isinstance(planned, dict):
        result["status"] = "NO_MEAL_ARCHIVE_NOT_APPLICABLE"
        return result

    category = food_category(meal_description(planned))
    result["food_group"] = NAMES.get(category)
    if category == "OTHER":
        result["status"] = "UNRECOGNIZED_FOOD"
        return result

    try:
        latest = datetime.fromisoformat(aggregate["latest_meal_date"]).date()
    except (TypeError, ValueError):
        result["status"] = "INVALID_ARCHIVE"
        return result
    moment = decision_at.date() if isinstance(decision_at, datetime) else None
    if moment is None or moment <= latest:
        result["status"] = "ARCHIVE_HAS_NONPRIOR_DATA"
        return result

    groups = aggregate.get("groups", {}).get(category)
    if not isinstance(groups, dict):
        result["status"] = "NO_DATA"
        return result

    carb = carbs_band(planned.get("carbohydrates_g"))
    glc = snapshot.get("glucose")
    glc = glc if isinstance(glc, dict) else {}
    glucose = glucose_band(glc.get("current"))

    candidates = []
    if carb is not None and glucose is not None:
        candidates.append((
            "SAME_FOOD_CARB_BAND_GLUCOSE_BAND",
            groups.get("by_carbs_and_glucose", {}).get(carb + "|" + glucose),
        ))
    if carb is not None:
        candidates.append((
            "SAME_FOOD_CARB_BAND",
            groups.get("by_carbs", {}).get(carb),
        ))
    candidates.append(("SAME_FOOD_CATEGORY", groups.get("all")))
    chosen = next(
        ((scope, group) for scope, group in candidates
         if _validate_stats(group) and group["total"] >= MIN_GROUP_SIZE),
        None,
    )
    if chosen is None:
        result["status"] = "INSUFFICIENT_COMPARABLE_CASES"
        return result

    scope, group = chosen
    result.update({
        "status": "ARCHIVE_EVIDENCE_AVAILABLE",
        "scope": scope,
        "comparable_cases": group["total"],
        "observed_plan_patterns": {
            name: group["patterns"][name]["cases"] for name in PATTERNS
        },
        "observed_outcomes_by_pattern": {
            name: {
                k: group["patterns"][name][k]
                for k in OUTCOMES if k != "cases"
            }
            for name in PATTERNS
        },
        "cgm_outcome_coverage": sum(
            group["patterns"][p]["cgm_followup"] for p in PATTERNS
        ),
        "limitations": [
            "The records reflect historical behavior, not an optimal treatment.",
            "A second injection may have been a correction, not a planned split.",
            "A low CGM value is a recorded observation, not a confirmed diagnosis.",
            "An elevated +180 min CGM value does not prove underdosing.",
            "Groups are observational and may differ in active insulin, activity, and basal insulin.",
            "Sparse groups use broader matching; there is no causal comparison.",
        ],
    })
    return result


def attach_archive_outcome_research(
    *,
    result: dict,
    user_id: Any,
    decision_at: datetime,
    input_snapshot: dict,
    environment: Mapping[str, str] | None = None,
) -> dict:
    """Augment only evidence_snapshot, fail closed; never alter dosing output."""
    env = os.environ if environment is None else environment
    enabled = str(env.get(ENABLED_KEY, "")).lower().strip() in {"1", "true", "yes"}
    owner = str(env.get(OWNER_KEY, "")).lower().strip()
    if not enabled or not owner or owner != str(user_id).lower().strip():
        return result

    summary_path = str(env.get(SUMMARY_KEY, "")).strip()
    if not summary_path:
        finding = {
            "version": VERSION,
            "research_only": True,
            "status": "SUMMARY_NOT_CONFIGURED",
            "suggested_strategy": None,
            "recommended_units": None,
        }
    else:
        try:
            path = Path(summary_path).expanduser().resolve(strict=True)
            if path.suffix.lower() != ".json" or not path.is_file():
                raise ValueError("Not a JSON file")
            stat = path.stat()
            if stat.st_size > 2_000_000:
                raise ValueError("Unexpectedly large aggregate")
            aggregate = _load_summary(str(path), stat.st_mtime_ns, stat.st_size)
            finding = summarize_archive(input_snapshot, aggregate, decision_at)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            finding = {
                "version": VERSION,
                "research_only": True,
                "status": "ARCHIVE_UNAVAILABLE",
                "suggested_strategy": None,
                "recommended_units": None,
            }

    updated = dict(result)
    evidence = updated.get("evidence_snapshot")
    evidence = dict(evidence) if isinstance(evidence, dict) else {}
    evidence["adaptive_archive_research"] = finding
    updated["evidence_snapshot"] = evidence
    return updated
