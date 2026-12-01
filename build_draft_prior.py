#!/usr/bin/env python3
"""Turn draft_report.json into the small pair table the drafter reads.

The full report is too large to open on a 15-second draft clock. This keeps
each species and each pair's games and win rate.

    python build_draft_prior.py
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "draft_report.json"
OUTPUT = ROOT / "draft_prior.json"


def fold(value: object) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def record(row: dict) -> dict | None:
    games = int(row.get("games") or 0)
    wins = int(row.get("wins") or 0)
    losses = int(row.get("losses") or 0)
    decided = wins + losses
    if games <= 0 or decided <= 0:
        return None
    win_rate = row.get("win_rate")
    if win_rate is None:
        win_rate = wins / decided
    return {"games": games, "wins": wins, "losses": losses, "win_rate": float(win_rate)}


def pair_key(row: dict) -> str:
    names = [fold(name) for name in (row.get("pokemon") or []) if name]
    return "|".join(sorted(names))


def matchups(rows: list[dict], key_of) -> dict:
    """Win rates of our group when the opponent's preview contained that species.

    Only matchups with at least 8 games and a win rate of 50% or better are kept.
    """
    table = {}
    for row in rows:
        packed = {}
        for item in ((row.get("threats") or {}).get("pokemon")) or []:
            games = int(item.get("games") or 0)
            wins = int(item.get("wins") or 0)
            losses = int(item.get("losses") or 0)
            win_rate = item.get("win_rate")
            if win_rate is None and wins + losses:
                win_rate = wins / (wins + losses)
            if games < 8 or win_rate is None or float(win_rate) < 0.5:
                continue
            name = str(item.get("name") or "")
            if not name:
                continue
            packed[fold(name)] = {
                "name": name,
                "games": games,
                "wins": wins,
                "losses": losses,
                "win_rate": float(win_rate),
            }
        key = key_of(row)
        if key and packed:
            table[key] = packed
    return table


def main() -> None:
    report = json.loads(SOURCE.read_text(encoding="utf-8"))
    pokemon = {}
    for row in report.get("pokemon") or []:
        name = row.get("name")
        packed = record(row)
        if name and packed:
            pokemon[fold(name)] = {"name": name, **packed}
    pairs = {}
    for row in report.get("pairs") or []:
        names = [str(name) for name in (row.get("pokemon") or []) if name]
        packed = record(row)
        if len(names) != 2 or packed is None:
            continue
        key = "|".join(sorted(fold(name) for name in names))
        pairs[key] = {"pokemon": names, **packed}
    into = matchups(report.get("pokemon") or [], lambda row: fold(row.get("name")))
    pair_into = matchups(report.get("pairs") or [], pair_key)
    payload = {
        "source": SOURCE.name,
        "pokemon": pokemon,
        "pairs": pairs,
        "into": into,
        "pair_into": pair_into,
        "formula": "games / (1 - (win_rate - 0.1))",
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(
        f"Wrote {OUTPUT.name}: {len(pokemon)} species, {len(pairs)} pairs, "
        f"{sum(len(rows) for rows in into.values())} species matchups, "
        f"{sum(len(rows) for rows in pair_into.values())} duo matchups."
    )


if __name__ == "__main__":
    main()
