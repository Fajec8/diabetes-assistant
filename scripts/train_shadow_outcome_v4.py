"""Train a private research-only learner and evaluate it on later cases.

Usage: python -m scripts.train_shadow_outcome_v4
Outputs are sensitive, keep ONLY in data/private/clarity; never commit.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.services.shadow_outcome_learning_v4 import (
    evaluate_and_fit, historical_rows,
)

HISTORY = "data/private/clarity/shadow_history_v2_sequence.json"
CGM = "data/private/clarity/shadow_history_v2_1_cgm.json"
MODEL = "data/private/clarity/shadow_outcome_model_v4.json"
REPORT = "shadow_outcome_v4_training_report.txt"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", default=HISTORY)
    parser.add_argument("--cgm", default=CGM)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--report", default=REPORT)
    args = parser.parse_args()
    history_path = Path(args.history)
    cgm_path = Path(args.cgm)
    if not history_path.is_file():
        raise FileNotFoundError(history_path)
    history = json.loads(history_path.read_text(encoding="utf-8-sig"))
    cgm = (
        json.loads(cgm_path.read_text(encoding="utf-8-sig"))
        if cgm_path.is_file() else None
    )
    rows, rejected = historical_rows(history, cgm)
    model = evaluate_and_fit(rows)
    model_path = Path(args.model)
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "SHADOW OUTCOME LEARNING V4 – CHRONOLOGICKY TEST",
        "=" * 58,
        "Vyzkumne! Nejde o schvaleny model davkovani.",
        f"Celkem pouzitelnych ucicich prikladu: {model['case_count']}",
        f"Drivejsi trenovaci pripady: {model['training_cases']}",
        f"Pozdejsi testovaci pripady: {model['heldout_cases']}",
        f"Pocatek testovaci casti: {model['training_before']}",
        f"Log loss nauceneho modelu: {model['heldout_logloss']}",
        f"Log loss zakladni predpovedi: {model['baseline_logloss']}",
        f"Lepsi nez zaklad: {model['outperforms_baseline']}",
        f"Overeni: {model['validation_status']}",
        "",
        "Vysledek je pouze predikce historickeho uzivatelskeho",
        "hodnoceni MALO/AKORAT/MOC. Vysledky nejsou klinicky",
        "overenym zaverem o adekvatnosti davky.",
        "Pri neuspechu na pozdejsich datech model nebude",
        "v aplikaci poskytovat ani vyzkumne pravdepodobnosti.",
        "Zadne jednotky inzulinu se automaticky nemeni.",
        "",
        "Vyrazeni zaznamu:",
        *(f"  {key}: {value}" for key, value in sorted(rejected.items())),
        "",
        f"Soukromy model: {model_path}",
    ]
    Path(args.report).write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:16]))


if __name__ == "__main__":
    main()
