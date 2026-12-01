#!/usr/bin/env python3
"""Build the species set prior the battle agent reads.

Public 4v4 Doubles Draft replays do not list a full set at team preview.
A move, ability, or item is counted only in games where the log revealed it.
The prior is limited to the most common ruleset, the same filter the report uses,
so a Little Cup challenge does not supply the sets.

The output is ``set_dataset.json`` next to this file. Rebuild it after the
replay cache grows:

    python build_set_dataset.py
"""

from __future__ import annotations

import json
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from draft_format_report import parse_log

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "cache" / "replays"
MOVES_CACHE = ROOT / "cache" / "moves.json"
OUTPUT = ROOT / "set_dataset.json"
MOVES_URL = "https://play.pokemonshowdown.com/data/moves.json"
MIN_GAMES = 20
TOP = 4


def fold(value: object) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def load_moves() -> dict[str, dict]:
    if not MOVES_CACHE.exists():
        MOVES_CACHE.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(MOVES_URL, headers={"User-Agent": "414Final-set-dataset/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response:
            MOVES_CACHE.write_bytes(response.read())
    raw = json.loads(MOVES_CACHE.read_text(encoding="utf-8"))
    catalog = {}
    for move_id, entry in raw.items():
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        accuracy = entry.get("accuracy")
        if accuracy is True or accuracy is None:
            accuracy = 1.0
        else:
            accuracy = float(accuracy)
            if accuracy > 1:
                accuracy /= 100.0
        catalog[fold(move_id)] = {
            "id": fold(move_id),
            "name": entry["name"],
            "type": str(entry.get("type") or "").lower(),
            "category": str(entry.get("category") or "").lower(),
            "base_power": int(entry.get("basePower") or 0),
            "priority": int(entry.get("priority") or 0),
            "accuracy": accuracy,
        }
        catalog.setdefault(fold(entry["name"]), catalog[fold(move_id)])
    return catalog


def ranked(counter: Counter, revealed: int, catalog: dict[str, dict] | None = None) -> list[dict]:
    rows = []
    for name, count in counter.most_common(TOP):
        if count < 8 or revealed <= 0:
            continue
        row = {"name": name, "id": fold(name), "count": count, "share": round(count / revealed, 4)}
        if catalog is not None:
            known = catalog.get(fold(name))
            if known:
                row.update({
                    "type": known["type"],
                    "category": known["category"],
                    "base_power": known["base_power"],
                    "priority": known["priority"],
                    "accuracy": known["accuracy"],
                })
        if row["share"] >= 0.08:
            rows.append(row)
    return rows


def main() -> None:
    parsed = []
    files = 0
    for path in CACHE.glob("gen94v4doublesdraft-*.json"):
        files += 1
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        game = parse_log(data.get("log") or "")
        if game is not None:
            parsed.append(game)
    if not parsed:
        raise SystemExit(
            f"No finished games in {CACHE} ({files} replay files). "
            "Download replays with draft_format_report.py first; set_dataset.json was not changed."
        )
    counts: Counter[frozenset[str]] = Counter(frozenset(game["rules"]) for game in parsed)
    modal, modal_games = counts.most_common(1)[0]
    kept = [game for game in parsed if frozenset(game["rules"]) == modal]
    moves_catalog = load_moves()

    appearances: Counter[str] = Counter()
    names: dict[str, str] = {}
    move_counts: dict[str, Counter] = defaultdict(Counter)
    ability_counts: dict[str, Counter] = defaultdict(Counter)
    item_counts: dict[str, Counter] = defaultdict(Counter)
    move_revealed: Counter[str] = Counter()
    ability_revealed: Counter[str] = Counter()
    item_revealed: Counter[str] = Counter()

    for game in kept:
        for side in game["sides"].values():
            for species in dict.fromkeys(side["preview"]):
                key = fold(species)
                names[key] = species
                appearances[key] += 1
                seen_moves = side["moves"].get(species) or set()
                seen_abilities = side["abilities"].get(species) or set()
                seen_items = side["items"].get(species) or set()
                if seen_moves:
                    move_revealed[key] += 1
                    move_counts[key].update(seen_moves)
                if seen_abilities:
                    ability_revealed[key] += 1
                    ability_counts[key].update(seen_abilities)
                if seen_items:
                    item_revealed[key] += 1
                    item_counts[key].update(seen_items)

    species = {}
    used_moves: dict[str, dict] = {}
    for key, games in appearances.most_common():
        if games < MIN_GAMES:
            continue
        move_rows = ranked(move_counts[key], move_revealed[key], moves_catalog)
        ability_rows = ranked(ability_counts[key], ability_revealed[key])
        item_rows = ranked(item_counts[key], item_revealed[key])
        if not move_rows and not ability_rows and not item_rows:
            continue
        for row in move_rows:
            known = moves_catalog.get(row["id"])
            if known:
                used_moves[row["id"]] = known
        species[key] = {
            "name": names[key],
            "games": games,
            "move_reveals": move_revealed[key],
            "ability_reveals": ability_revealed[key],
            "item_reveals": item_revealed[key],
            "moves": move_rows,
            "abilities": ability_rows,
            "items": item_rows,
        }

    payload = {
        "format_id": "gen94v4doublesdraft",
        "games_parsed": len(parsed),
        "games_used": len(kept),
        "replay_files": files,
        "min_games": MIN_GAMES,
        "note": (
            "Shares are the fraction of games in which that slot was revealed, "
            "not the fraction of all appearances. A move the log never shows is absent."
        ),
        "moves": used_moves,
        "species": species,
    }
    OUTPUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"Wrote {OUTPUT.name}: {len(species)} species from {len(kept)} "
        f"of {len(parsed)} parsed games ({files} files)."
    )


if __name__ == "__main__":
    main()
