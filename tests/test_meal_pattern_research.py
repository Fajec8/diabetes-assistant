from __future__ import annotations

from app.services.meal_pattern_research import (
    analyze_planned_meal,
    food_category,
    meal_description,
)


def episode(pattern, name, carbs=60, valid=True, date="2026-01-01T12:00:00"):
    doses = [{"research_units": 4.0}]
    if pattern != "ONE_DOSE":
        doses.append({"research_units": 3.0})
    return {
        "meal_detail": name,
        "carbohydrates_g": carbs,
        "meal_time": date,
        "pattern": pattern,
        "structural_candidate": valid,
        "quality_flags": [] if valid else ["UNVERIFIED_RAPID_UNITS"],
        "doses": doses,
    }


def test_food_normalization_and_nested_items():
    assert food_category("Těstoviny") == "PASTA"
    assert food_category("Mekáč") == "MCDONALDS"
    assert food_category("KFC HotWings + hranolky") == "KFC"
    assert food_category("Pizza s hranolkami") == "PIZZA"
    assert food_category("Smažený sýr a hranolky") == "FRIED_FOOD"
    planned = {"items": [{"food_name": "Těstoviny", "preparation": "vařené"}]}
    assert food_category(meal_description(planned)) == "PASTA"


def test_reliable_observational_counts_and_no_dosing():
    episodes = [
        episode("ONE_DOSE", "Pizza"),
        episode("SPLIT_CANDIDATE", "Pizza"),
        episode("SMALL_SECOND_DOSE_AMBIGUOUS", "Pizza"),
        episode("SPLIT_CANDIDATE", "Pizza", valid=False),
        episode("ONE_DOSE", "Těstoviny"),
    ]
    got = analyze_planned_meal(
        {"description": "Pizza margherita", "carbohydrates_g": 60},
        episodes,
    )
    assert got["food_category"] == "PIZZA"
    assert got["history"]["total_reliable_cases"] == 3
    assert got["history"]["split_candidate"] == 1
    assert got["history"]["small_second_dose_ambiguous"] == 1
    assert got["history"]["recorded_two_dose_pattern_percent"] == 66.7
    assert got["suggested_strategy"] is None
    assert got["split_units"] is None
    assert got["split_timing_minutes"] is None
    assert got["clinical_recommendation"] is None


def test_prevent_future_data_leakage():
    episodes = [
        episode("ONE_DOSE", "Pizza", date="2026-01-01T12:00:00"),
        episode("SPLIT_CANDIDATE", "Pizza", date="2026-02-01T12:00:00"),
    ]
    got = analyze_planned_meal(
        {"description": "Pizza"}, episodes, as_of="2026-01-10T12:00:00"
    )
    assert got["history"]["total_reliable_cases"] == 1
    assert got["history"]["split_candidate"] == 0


def test_unknown_food_stays_undetermined():
    got = analyze_planned_meal({"description": "Moje večeře"}, [])
    assert got["delayed_response_food_pattern_flag"] == "UNDETERMINED"
    assert got["suggested_strategy"] is None
