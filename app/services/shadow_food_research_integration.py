"""Privacy-scoped, retrospective food-pattern metadata for Shadow.

This module MUST NOT propose treatment strategy, insulin units, or dose timing.
It annotates a completed Shadow result without changing its clinical/action fields.

Disabled unless explicitly enabled and bound to the exact authenticated user ID.
The history file is an optional local research artifact, not a shared app dataset.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from app.services.meal_pattern_research import (
    NAMES,
    PATTERNS,
    analyze_planned_meal,
    meal_description,
    food_category,
)


VERSION = "SHADOW_FOOD_RESEARCH_INTEGRATION_1"
ENABLED_ENV = "SHADOW_FOOD_RESEARCH_ENABLED"
OWNER_ENV = "SHADOW_FOOD_RESEARCH_OWNER_USER_ID"
HISTORY_ENV = "SHADOW_FOOD_RESEARCH_HISTORY_FILE"
SUMMARY_ENV = "SHADOW_FOOD_RESEARCH_SUMMARY_FILE"
SUMMARY_VERSION = "SHADOW_FOOD_AGGREGATE_V1"
MIN_PROFILE_CASES = 8
MIN_REPEATED_CASES = 5


def _is_enabled(environment: Mapping[str, str]) -> bool:
    return str(environment.get(ENABLED_ENV, "")).lower().strip() in (
        "1", "true", "yes"
    )


def _owner_matches(user_id: Any, environment: Mapping[str, str]) -> bool:
    configured = str(environment.get(OWNER_ENV, "")).strip().lower()
    return bool(configured) and configured == str(user_id).strip().lower()


@lru_cache(maxsize=3)
def _load_episodes_cached(
    file_path: str, modified_ns: int, file_size: int
) -> tuple[dict, ...]:
    # The mtime and size are part of the cache key so replacing the file
    # invalidates cached episodes without background polling.
    del modified_ns, file_size
    with Path(file_path).open("r", encoding="utf-8-sig") as stream:
        parsed = json.load(stream)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("episodes"), list):
        raise ValueError("Expected historical JSON object with episodes array")
    if len(parsed["episodes"]) > 500_000:
        raise ValueError("Unexpectedly large history")
    if not all(isinstance(item, dict) for item in parsed["episodes"]):
        raise ValueError("Invalid history episode")
    return tuple(parsed["episodes"])


def _observed_behavior(history: dict, food_category: str) -> dict:
    """Describe *recorded behavior*, not treatment utility/probabilities."""
    local = history["carbs_within_25g"]
    if local["total"] >= MIN_PROFILE_CASES:
        source = local
        scope = "SAME_FOOD_AND_SIMILAR_CARBS"
    else:
        source = history
        scope = "SAME_FOOD_CATEGORY"

    total = source.get("total", source.get("total_reliable_cases", 0))
    single = int(source["single_recorded_dose"])
    candidate_split = int(source["split_candidate"])
    ambiguous = int(source["small_second_dose_ambiguous"])
    correction = int(source["late_correction_candidate"])

    # Do NOT count later corrections as evidence of planned split.
    early_two_dose = candidate_split + ambiguous
    comparable = single + early_two_dose
    if food_category == "OTHER" or comparable < MIN_PROFILE_CASES:
        label = "INSUFFICIENT_OR_UNRECOGNIZED"
    elif (
        candidate_split >= MIN_REPEATED_CASES
        and candidate_split > single
        and candidate_split > ambiguous
    ):
        label = "SPLIT_CANDIDATES_RECUR_IN_HISTORY"
    elif (
        early_two_dose >= MIN_REPEATED_CASES
        and early_two_dose > single
    ):
        label = "EARLY_SECOND_DOSE_RECURS_IN_HISTORY"
    elif (
        single >= MIN_REPEATED_CASES
        and single > early_two_dose
    ):
        label = "SINGLE_RECORDED_DOSE_MORE_COMMON"
    else:
        label = "MIXED_OR_UNCERTAIN_HISTORY"

    return {
        "observed_pattern": label,
        "scope": scope,
        "eligible_category_cases": int(total),
        "comparable_cases": comparable,
        "single_recorded_dose_cases": single,
        "candidate_split_cases": candidate_split,
        "small_second_dose_ambiguous_cases": ambiguous,
        "late_correction_candidate_cases_not_counted_as_split": correction,
        "early_two_dose_recorded_fraction": (
            round(early_two_dose / comparable, 3) if comparable else None
        ),
        "evidence_type": "RETROSPECTIVE_BEHAVIOR_ONLY",
        "treatment_strategy": None,
        "recommended_dose_units": None,
        "recommended_dose_timing": None,
    }



@lru_cache(maxsize=3)
def _load_summary_cached(
    file_path: str, modified_ns: int, file_size: int
) -> dict:
    del modified_ns, file_size
    with Path(file_path).open("r", encoding="utf-8-sig") as stream:
        parsed = json.load(stream)
    if (
        not isinstance(parsed, dict)
        or parsed.get("version") != SUMMARY_VERSION
        or parsed.get("aggregate_only") is not True
        or not isinstance(parsed.get("category_statistics"), dict)
    ):
        raise ValueError("Invalid food aggregate")
    return parsed


def _summary_analysis(planned_meal: dict, summary: dict) -> dict:
    """Same observational count schema, without reconstructing individual events."""
    import math
    from datetime import datetime

    desc = meal_description(planned_meal)
    cat = food_category(desc)
    source = summary["category_statistics"].get(cat)
    if not isinstance(source, dict):
        raise ValueError("Missing summary category")

    counts = source.get("patterns")
    histogram = source.get("carb_histogram")
    if not isinstance(counts, dict) or not isinstance(histogram, list):
        raise ValueError("Invalid food histogram")
    if any(v not in PATTERNS for v in counts):
        raise ValueError("Unexpected pattern")

    def get_count(name):
        n = counts.get(name, 0)
        if not isinstance(n, int) or n < 0:
            raise ValueError("Invalid count")
        return n

    single = get_count("ONE_DOSE")
    split = get_count("SPLIT_CANDIDATE")
    ambiguous = get_count("SMALL_SECOND_DOSE_AMBIGUOUS")
    correction = get_count("CORRECTION_CANDIDATE_AFTER_MALO")
    total = single + split + ambiguous + correction
    if total != source.get("total_reliable_cases"):
        raise ValueError("Inconsistent aggregate")
    try:
        carbs = float(planned_meal.get("carbohydrates_g"))
        if not math.isfinite(carbs) or not 0 <= carbs <= 300:
            carbs = None
    except (TypeError, ValueError):
        carbs = None

    narrow = [0, 0, 0, 0]
    if carbs is not None:
        for row in histogram:
            if (
                not isinstance(row, list)
                or len(row) != 5
                or not isinstance(row[0], (int, float))
                or any(not isinstance(v, int) or v < 0 for v in row[1:])
            ):
                raise ValueError("Malformed histogram row")
            if abs(float(row[0]) - carbs) <= 25:
                for i, n in enumerate(row[1:]):
                    narrow[i] += n

    history = {
        "category": cat,
        "food_group": NAMES[cat],
        "total_reliable_cases": total,
        "single_recorded_dose": single,
        "split_candidate": split,
        "small_second_dose_ambiguous": ambiguous,
        "late_correction_candidate": correction,
        "recorded_two_dose_pattern_percent": (
            round(100 * (split + ambiguous + correction) / total, 1)
            if total else None
        ),
        "carbs_within_25g": {
            "total": sum(narrow),
            "single_recorded_dose": narrow[0],
            "split_candidate": narrow[1],
            "small_second_dose_ambiguous": narrow[2],
            "late_correction_candidate": narrow[3],
        },
    }
    return {
        "model_version": "SHADOW_FOOD_PATTERN_RESEARCH_1",
        "research_only": True,
        "food_category": cat,
        "food_group": NAMES[cat],
        "source_description": desc,
        "delayed_response_food_pattern_flag": (
            "NEEDS_RETROSPECTIVE_REVIEW"
            if bool(desc) and cat != "OTHER" else "UNDETERMINED"
        ),
        "history": history,
        "history_cases_eligible": summary["eligible_episodes"],
        "interpretation": (
            "Observational historical dosing pattern; not evidence that "
            "split dosing was beneficial or safe."
        ),
        "suggested_strategy": None,
        "split_units": None,
        "split_timing_minutes": None,
        "clinical_recommendation": None,
    }


def _from_private_summary(
    *,
    summary_path: str,
    planned_meal: dict,
    decision_at: str | None,
) -> dict:
    try:
        path = Path(summary_path).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.lower() != ".json":
            raise ValueError("Summary file must be JSON")
        stat = path.stat()
        summary = _load_summary_cached(str(path), stat.st_mtime_ns, stat.st_size)
        if decision_at is not None:
            from datetime import datetime
            check_time = datetime.fromisoformat(
                str(decision_at).replace("Z", "+00:00")
            ).replace(tzinfo=None)
            end_time = datetime.fromisoformat(
                summary["history_max_meal_time"]
            ).replace(tzinfo=None)
            if check_time <= end_time:
                return {
                    "integration_version": VERSION,
                    "research_only": True,
                    "data_status": "HISTORY_CONTAINS_FUTURE_RECORDS",
                }
        analysis = _summary_analysis(planned_meal, summary)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return {
            "integration_version": VERSION,
            "research_only": True,
            "data_status": "HISTORY_UNAVAILABLE",
        }

    analysis["integration_version"] = VERSION
    analysis["data_status"] = "HISTORY_AVAILABLE"
    analysis["history_source"] = "PRIVATE_AGGREGATE"
    analysis["observed_dosing_behavior"] = _observed_behavior(
        analysis["history"], analysis["food_category"]
    )
    analysis["treatment_recommendation"] = None
    return analysis

def food_pattern_for_user(
    *,
    user_id: Any,
    input_snapshot: dict,
    environment: Mapping[str, str] | None = None,
) -> dict | None:
    """Return user-isolated research metadata, or None when disabled/mismatched.

    The caller MUST pass user_id from authenticated DecisionSession, not
    arbitrary request payloads. Missing/broken history does not affect dosing.
    """
    env = os.environ if environment is None else environment
    if not _is_enabled(env) or not _owner_matches(user_id, env):
        return None

    planned_meal = input_snapshot.get("planned_meal")
    if not isinstance(planned_meal, dict):
        return None

    summary_path = str(env.get(SUMMARY_ENV, "")).strip()
    if summary_path:
        return _from_private_summary(
            summary_path=summary_path,
            planned_meal=planned_meal,
            decision_at=input_snapshot.get("decision_at"),
        )

    # Never deploy the raw individual-level history file to Render.
    if env.get("RENDER") or env.get("RENDER_SERVICE_ID"):
        return {
            "integration_version": VERSION,
            "research_only": True,
            "data_status": "SUMMARY_NOT_CONFIGURED",
        }

    raw_path = str(env.get(HISTORY_ENV, "")).strip()
    if not raw_path:
        return {
            "integration_version": VERSION,
            "research_only": True,
            "data_status": "HISTORY_NOT_CONFIGURED",
        }

    try:
        path = Path(raw_path).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.lower() != ".json":
            raise ValueError("History path must be a JSON file")
        stat = path.stat()
        history = _load_episodes_cached(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError, json.JSONDecodeError):
        return {
            "integration_version": VERSION,
            "research_only": True,
            "data_status": "HISTORY_UNAVAILABLE",
        }

    # For chronological replay, the decision timestamp MUST precede all
    # reference episodes. In ordinary sessions this key may be absent.
    as_of = input_snapshot.get("decision_at")
    try:
        analysis = analyze_planned_meal(
            planned_meal, history, as_of=as_of
        )
    except (ValueError, TypeError):
        return {
            "integration_version": VERSION,
            "research_only": True,
            "data_status": "INVALID_DECISION_TIMESTAMP",
        }

    analysis["integration_version"] = VERSION
    analysis["data_status"] = "HISTORY_AVAILABLE"
    analysis["observed_dosing_behavior"] = _observed_behavior(
        analysis["history"], analysis["food_category"]
    )
    analysis["treatment_recommendation"] = None
    return analysis


def attach_food_pattern_research(
    *,
    result: dict,
    user_id: Any,
    input_snapshot: dict,
    environment: Mapping[str, str] | None = None,
) -> dict:
    """Preserve every estimator output; add *only* evidence_snapshot metadata."""
    metadata = food_pattern_for_user(
        user_id=user_id,
        input_snapshot=input_snapshot,
        environment=environment,
    )
    if metadata is None:
        return result

    copy = dict(result)
    prior_evidence = result.get("evidence_snapshot")
    evidence = dict(prior_evidence) if isinstance(prior_evidence, dict) else {}
    evidence["food_pattern_research"] = metadata
    copy["evidence_snapshot"] = evidence
    return copy
