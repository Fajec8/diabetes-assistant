"""Build a PRIVATE aggregate of archival meal strategies and CGM observations.

Run as: python -m scripts.build_shadow_adaptive_archive_v2

Inputs stay local. Output contains no episode IDs, timestamps of individual
events, detailed meals, dose units, free-text notes or exact glucose values.
It is still health data: upload as a Render Secret File only; do not git-add.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from app.services.meal_pattern_research import (
    NAMES, _trusted_history_episode, food_category,
)
from app.services.shadow_adaptive_archive_v2 import (
    OUTCOMES, PATTERNS, SUMMARY_VERSION, carbs_band, glucose_band,
)

DEFAULT_HISTORY = "data/private/clarity/shadow_history_v2_sequence.json"
DEFAULT_CGM = "data/private/clarity/shadow_history_v2_1_cgm.json"
DEFAULT_OUTPUT = "data/private/clarity/shadow_adaptive_archive_summary_v2.json"


def _number(value: Any) -> float | None:
    try:
        if value is None:
            return None
        v = float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _empty_group() -> dict:
    return {"total": 0, "patterns": {
        p: {k: 0 for k in OUTCOMES} for p in PATTERNS
    }}


def _add(group: dict, pattern: str, cgm: dict | None, feedback: str | None) -> None:
    group["total"] += 1
    row = group["patterns"][pattern]
    row["cases"] += 1

    if feedback in ("MALO", "AKORAT", "MOC"):
        row["feedback_" + feedback.lower()] += 1

    if cgm is None:
        return
    reading = cgm.get("cgm")
    if not isinstance(reading, dict):
        return
    baseline = _number(reading.get("baseline"))
    plus180 = _number(reading.get("plus_180"))
    timeline = reading.get("trace")
    coverage = reading.get("coverage_points")
    if (
        baseline is None or plus180 is None
        or not isinstance(timeline, dict)
        or not isinstance(coverage, int) or coverage < 10
    ):
        return
    values = []
    for point in timeline.values():
        if isinstance(point, dict):
            glc = _number(point.get("glucose"))
            if glc is not None and 0 < glc < 40:
                values.append(glc)
    if not values:
        return
    row["cgm_followup"] += 1
    if min(values) < 3.9:
        row["low_cgm_observed"] += 1
    if min(values) < 3.0:
        row["very_low_cgm_observed"] += 1
    if plus180 > 10:
        row["high_cgm_at_180"] += 1


def build_summary(history: dict, cgm_history: dict) -> dict:
    if (
        history.get("version") != "SHADOW_HISTORY_V2_SEQUENCE"
        or not isinstance(history.get("episodes"), list)
    ):
        raise ValueError("Expected SHADOW_HISTORY_V2_SEQUENCE")
    if (
        cgm_history.get("version") != "SHADOW_HISTORY_V2_1_CGM"
        or not isinstance(cgm_history.get("episodes"), list)
    ):
        raise ValueError("Expected SHADOW_HISTORY_V2_1_CGM")

    cgm_index = {
        row["episode_id"]: row
        for row in cgm_history["episodes"]
        if isinstance(row, dict) and isinstance(row.get("episode_id"), str)
        and isinstance(row.get("cgm"), dict)
        and row.get("research_only") is True
    }
    groups = {
        category: {
            "all": _empty_group(),
            "by_carbs": defaultdict(_empty_group),
            "by_carbs_and_glucose": defaultdict(_empty_group),
        }
        for category in NAMES
    }

    most_recent = None
    trusted = 0
    linked_cgm = 0
    for ep in history["episodes"]:
        if not isinstance(ep, dict):
            continue
        try:
            stamp = datetime.fromisoformat(
                str(ep.get("meal_time", "")).replace("Z", "+00:00")
            ).replace(tzinfo=None)
            if most_recent is None or stamp > most_recent:
                most_recent = stamp
        except ValueError:
            pass

        if not _trusted_history_episode(ep, as_of=None):
            continue
        trusted += 1
        category = food_category(ep.get("meal_detail"))
        pattern = ep["pattern"]
        carb = carbs_band(ep.get("carbohydrates_g"))
        cgm = cgm_index.get(ep.get("id"))
        glc_band = glucose_band((cgm or {}).get("cgm", {}).get("baseline"))

        # All feedback labels are observational and may be unreliable.
        feedback_labels = {
            note.get("feedback")
            for note in (ep.get("feedback_history") or [])
            if isinstance(note, dict)
            and note.get("feedback") in ("MALO", "AKORAT", "MOC")
        }
        feedback = next(iter(feedback_labels)) if len(feedback_labels) == 1 else None
        if cgm is not None:
            linked_cgm += 1

        source = groups[category]
        _add(source["all"], pattern, cgm, feedback)
        if carb is not None:
            _add(source["by_carbs"][carb], pattern, cgm, feedback)
            if glc_band is not None:
                _add(
                    source["by_carbs_and_glucose"][carb + "|" + glc_band],
                    pattern,
                    cgm,
                    feedback,
                )

    if most_recent is None:
        raise ValueError("No valid archive dates")
    result_groups = {}
    for category, data in groups.items():
        result_groups[category] = {
            "all": data["all"],
            "by_carbs": dict(data["by_carbs"]),
            "by_carbs_and_glucose": dict(data["by_carbs_and_glucose"]),
        }
    return {
        "version": SUMMARY_VERSION,
        "aggregate_only": True,
        "research_only": True,
        "not_for_insulin_dosing": True,
        "latest_meal_date": most_recent.date().isoformat(),
        "eligible_episodes": trusted,
        "cgm_linked_episodes": linked_cgm,
        "groups": result_groups,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", default=DEFAULT_HISTORY)
    parser.add_argument("--cgm", default=DEFAULT_CGM)
    parser.add_argument("--output", default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    source = Path(args.history)
    cgm_path = Path(args.cgm)
    output = Path(args.output)
    if not source.is_file():
        raise FileNotFoundError(f"Chybi chronologicka historie: {source}")
    if not cgm_path.is_file():
        raise FileNotFoundError(f"Chybi CGM historie V2.1: {cgm_path}")
    doc = json.loads(source.read_text(encoding="utf-8-sig"))
    cgm = json.loads(cgm_path.read_text(encoding="utf-8-sig"))
    summary = build_summary(doc, cgm)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(summary, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print("SOUHRN V2 VYTVOREN:", output)
    print("Strukturne pouzitelnych jidel:", summary["eligible_episodes"])
    print("Jidel sparovanych s CGM:", summary["cgm_linked_episodes"])
    print("POZOR: Citliva zdravotni data. NEPOSILAT DO GITU.")


if __name__ == "__main__":
    main()
