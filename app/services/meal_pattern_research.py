"""Research-only meal-pattern evidence. Never recommends insulin dosing or timing.

Uses historical behavior labels; it does not estimate whether split dosing is
effective, safe, or appropriate for a particular patient.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from datetime import datetime
from typing import Any

VERSION = "SHADOW_FOOD_PATTERN_RESEARCH_1"

# Exclusive categorization is intentional for interpretable denominators.
# Priority resolves mixed meals; the user's complete original text is retained.
CATEGORY_RULES = (
    ("PIZZA", r"pizz"),
    ("PASTA", r"testovin|spaget|spaghet|sunkoflek|gnocchi|gnochi|makaron"),
    ("KFC", r"\bkfc\b|twister|hot[\s-]*wings|hotwings|zinger"),
    ("MCDONALDS", r"mekac|mekaci|mekacin|mcdonald|big[\s-]*mac|mcroyal|mcmenu|mcmen"),
    ("FRIED_FOOD", r"smazen|smazak|hermelin|\brizek\b|\brizky\b"),
    ("FRIES_OR_BURGER", r"hranol|hamburger|cheeseburger|\bburger\b|nuget"),
    ("POTATO_CHIPS", r"chips|bramburk|pringles|\blays\b|\blay.?s\b"),
)

NAMES = {
    "PIZZA": "Pizza",
    "PASTA": "Těstoviny",
    "KFC": "KFC",
    "MCDONALDS": "McDonald's",
    "FRIED_FOOD": "Smažená jídla",
    "FRIES_OR_BURGER": "Hranolky / burger",
    "POTATO_CHIPS": "Brambůrky",
    "OTHER": "Ostatní / neurčeno",
}

PATTERNS = {
    "ONE_DOSE",
    "SPLIT_CANDIDATE",
    "SMALL_SECOND_DOSE_AMBIGUOUS",
    "CORRECTION_CANDIDATE_AFTER_MALO",
}


def _normalize(value: Any) -> str:
    value = unicodedata.normalize("NFKD", str(value or "").lower())
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def meal_description(planned_meal: dict | None) -> str:
    if not isinstance(planned_meal, dict):
        return ""
    chunks = [str(planned_meal.get("description") or "")]
    for item in planned_meal.get("items") or []:
        if isinstance(item, dict):
            for key in ("food_name", "preparation", "variant"):
                if item.get(key):
                    chunks.append(str(item[key]))
    return " ".join(chunks).strip()


def food_category(description: str | None) -> str:
    text = _normalize(description)
    for category, expression in CATEGORY_RULES:
        if re.search(expression, text):
            return category
    return "OTHER"


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(
            tzinfo=None
        )
    except (TypeError, ValueError):
        return None


def _trusted_history_episode(episode: dict, as_of: datetime | None) -> bool:
    if not isinstance(episode, dict) or not episode.get("structural_candidate"):
        return False
    if episode.get("quality_flags"):
        return False
    if episode.get("pattern") not in PATTERNS:
        return False
    doses = episode.get("doses") or []
    if len(doses) not in (1, 2):
        return False
    if any(dose.get("research_units") is None for dose in doses):
        return False
    if as_of is not None:
        meal_at = _parse_datetime(episode.get("meal_time"))
        if meal_at is None or meal_at >= as_of:
            return False
    return True


def _summarize(episodes: list[dict], category: str, carbs: Any = None) -> dict:
    same_type = [
        episode
        for episode in episodes
        if food_category(episode.get("meal_detail")) == category
    ]
    counts = Counter(episode["pattern"] for episode in same_type)
    total = len(same_type)
    narrow = []
    try:
        carbs = float(carbs)
    except (TypeError, ValueError):
        carbs = None
    if carbs is not None and 0 <= carbs <= 300:
        for episode in same_type:
            try:
                historical_carbs = float(episode["carbohydrates_g"])
            except (TypeError, ValueError, KeyError):
                continue
            if abs(historical_carbs - carbs) <= 25:
                narrow.append(episode)
    narrow_counts = Counter(episode["pattern"] for episode in narrow)
    return {
        "category": category,
        "food_group": NAMES[category],
        "total_reliable_cases": total,
        "single_recorded_dose": counts["ONE_DOSE"],
        "split_candidate": counts["SPLIT_CANDIDATE"],
        "small_second_dose_ambiguous": counts["SMALL_SECOND_DOSE_AMBIGUOUS"],
        "late_correction_candidate": counts["CORRECTION_CANDIDATE_AFTER_MALO"],
        "recorded_two_dose_pattern_percent": (
            round(
                100 * (
                    counts["SPLIT_CANDIDATE"]
                    + counts["SMALL_SECOND_DOSE_AMBIGUOUS"]
                    + counts["CORRECTION_CANDIDATE_AFTER_MALO"]
                ) / total,
                1,
            )
            if total else None
        ),
        "carbs_within_25g": {
            "total": len(narrow),
            "split_candidate": narrow_counts["SPLIT_CANDIDATE"],
            "small_second_dose_ambiguous": narrow_counts[
                "SMALL_SECOND_DOSE_AMBIGUOUS"
            ],
            "single_recorded_dose": narrow_counts["ONE_DOSE"],
            "late_correction_candidate": narrow_counts[
                "CORRECTION_CANDIDATE_AFTER_MALO"
            ],
        },
    }


def analyze_planned_meal(
    planned_meal: dict | None,
    history_episodes: list[dict],
    *,
    as_of: datetime | str | None = None,
) -> dict:
    """Attach observational food evidence, without producing a dose/strategy."""
    description = meal_description(planned_meal)
    category = food_category(description)
    cutoff = _parse_datetime(as_of) if as_of is not None else None
    if as_of is not None and cutoff is None:
        raise ValueError("as_of must be a valid ISO datetime")
    eligible = [
        ep for ep in history_episodes if _trusted_history_episode(ep, cutoff)
    ]
    evidence = _summarize(
        eligible, category, (planned_meal or {}).get("carbohydrates_g")
    )
    identifiable = bool(description) and category != "OTHER"
    return {
        "model_version": VERSION,
        "research_only": True,
        "food_category": category,
        "food_group": NAMES[category],
        "source_description": description,
        "delayed_response_food_pattern_flag": (
            "NEEDS_RETROSPECTIVE_REVIEW" if identifiable else "UNDETERMINED"
        ),
        "history": evidence,
        "history_cases_eligible": len(eligible),
        "interpretation": (
            "Observational historical dosing pattern; not evidence that "
            "split dosing was beneficial or safe."
        ),
        "suggested_strategy": None,
        "split_units": None,
        "split_timing_minutes": None,
        "clinical_recommendation": None,
    }
