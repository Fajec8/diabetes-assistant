"""Export only aggregate, de-identified food-pattern counts for Render secret file.

This script DOES NOT copy raw medical events, dates, doses, glucose, descriptions,
notes, identifiers or user ids into the generated summary.
The aggregate itself is still potentially sensitive health data and must be
uploaded as a Render secret file, never committed to a repository.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from app.services.meal_pattern_research import (
    NAMES,
    PATTERNS,
    _trusted_history_episode,
    food_category,
)

VERSION = "SHADOW_FOOD_AGGREGATE_V1"
PATTERN_ORDER = (
    "ONE_DOSE",
    "SPLIT_CANDIDATE",
    "SMALL_SECOND_DOSE_AMBIGUOUS",
    "CORRECTION_CANDIDATE_AFTER_MALO",
)


def make_summary(history: dict) -> dict:
    episodes = history.get("episodes", None)
    if not isinstance(episodes, list):
        raise ValueError("Chybi pole episodes v historii.")

    # For chronological replay we record a single max timestamp, not per-event timestamps.
    latest = None
    aggregated: dict[str, dict[float, Counter]] = defaultdict(
        lambda: defaultdict(Counter)
    )
    categories = defaultdict(Counter)
    included = 0

    for ep in episodes:
        if not isinstance(ep, dict):
            continue
        dt = ep.get("meal_time")
        try:
            when = datetime.fromisoformat(str(dt).replace("Z", "+00:00"))
            when = when.replace(tzinfo=None)
            if latest is None or when > latest:
                latest = when
        except (ValueError, TypeError):
            pass

        if not _trusted_history_episode(ep, as_of=None):
            continue

        pattern = ep["pattern"]
        category = food_category(ep.get("meal_detail"))
        included += 1
        categories[category][pattern] += 1

        try:
            carbs = float(ep.get("carbohydrates_g"))
        except (ValueError, TypeError):
            continue
        if not 0 <= carbs <= 300:
            continue
        # The source records carbohydrates at <=0.1g granularity.
        # Avoid printing individual raw input strings.
        carbs = round(carbs, 1)
        aggregated[category][carbs][pattern] += 1

    output = {}
    for category in NAMES:
        output[category] = {
            "total_reliable_cases": sum(categories[category].values()),
            "patterns": {
                p: categories[category][p] for p in PATTERN_ORDER
            },
            # Compact count histogram: one row per distinct carb value,
            # NEVER per patient event.
            "carb_histogram": [
                [carbs] + [counter[p] for p in PATTERN_ORDER]
                for carbs, counter in sorted(aggregated[category].items())
            ],
        }
    return {
        "version": VERSION,
        "aggregate_only": True,
        "research_only": True,
        "not_for_dosing": True,
        "history_max_meal_time": latest.isoformat() if latest else None,
        "eligible_episodes": included,
        "category_statistics": output,
        "categories": list(NAMES),
        "pattern_order": list(PATTERN_ORDER),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--history",
        default="data/private/clarity/shadow_history_v2_sequence.json",
    )
    parser.add_argument(
        "--output",
        default="data/private/clarity/shadow_food_summary_render.json",
    )
    args = parser.parse_args()
    source = Path(args.history)
    target = Path(args.output)
    if not source.is_file():
        raise FileNotFoundError(source)

    document = json.loads(source.read_text(encoding="utf-8-sig"))
    summary = make_summary(document)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(summary, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print("Hotovo:", target)
    print("Velikost:", target.stat().st_size, "B")
    print("Historickych pripadu v souhrnu:", summary["eligible_episodes"])
    print("Soubor obsahuje souhrnna zdravotni data. NEPOSILEJ do Gitu.")


if __name__ == "__main__":
    main()
