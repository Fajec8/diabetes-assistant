"""One-shot local research check. Does not connect to DB or API."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.shadow_food_research_integration import (
    ENABLED_ENV,
    HISTORY_ENV,
    OWNER_ENV,
    food_pattern_for_user,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Research-only Shadow food signal")
    parser.add_argument("--description", required=True, help="Name/type of new meal")
    parser.add_argument("--carbs", type=float, default=None, help="Carbohydrates in g")
    parser.add_argument("--user-id", default="research-demo-user")
    parser.add_argument(
        "--history",
        default="data/private/clarity/shadow_history_v2_sequence.json",
        help="Local private V2 history JSON, never commit it",
    )
    parser.add_argument("--decision-at", help="For historical replay (ISO 8601)")
    args = parser.parse_args()
    file_path = Path(args.history)
    if not file_path.is_file():
        raise SystemExit(
            "Historicky JSON nebyl nalezen. Zkontroluj --history."
        )

    snapshot = {
        "planned_meal": {
            "description": args.description,
            "carbohydrates_g": args.carbs,
        }
    }
    if args.decision_at:
        snapshot["decision_at"] = args.decision_at
    environment = {
        ENABLED_ENV: "1",
        OWNER_ENV: args.user_id,
        HISTORY_ENV: str(file_path.resolve()),
    }
    outcome = food_pattern_for_user(
        user_id=args.user_id,
        input_snapshot=snapshot,
        environment=environment,
    )
    if outcome is None:
        raise SystemExit("Neni k dispozici vysledek.")

    # Show only grouped counts, no original sensitive episodes.
    display = {
        "status": outcome["data_status"],
        "food_group": outcome.get("food_group"),
        "observed_dosing_behavior": outcome.get("observed_dosing_behavior"),
        "not_a_dosing_recommendation": True,
    }
    print(json.dumps(display, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
