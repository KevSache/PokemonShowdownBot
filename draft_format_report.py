#!/usr/bin/env python3
"""Summarize public battles for Pokemon Showdown 4v4 Doubles Draft.

The format is challenge-only. Pokemon Showdown does not put it on the ladder,
and Smogon does not publish monthly usage stats for it. Public replay logs are
the record of what people register and how those squads do.

A snake draft itself happens outside the battle, and the replay does not
record pick order. Each replay shows the squad registered for that game
(usually six Pokemon) and then each player brings four. The script rebuilds
the pool from those squads and compares it with the Gen 9 Pokedex.

Examples
--------
  python draft_format_report.py
  python draft_format_report.py --format gen9champions4v4doublesdraft
  python draft_format_report.py --max-replays 500 --json draft_report.json

Formats
-------
  gen94v4doublesdraft
      [Gen 9] 4v4 Doubles Draft. Level 50, register 6 and bring 4, item
      clause, Tera Type Preview. Scarlet and Violet dex, including legends.
  gen9champions4v4doublesdraft
      [Gen 9 Champions] 4v4 Doubles Draft. Champions rules, including Megas.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import sys
import textwrap
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path

SEARCH_URL = "https://replay.pokemonshowdown.com/search.json"
REPLAY_URL = "https://replay.pokemonshowdown.com/{replay_id}.json"
WATCH_URL = "https://replay.pokemonshowdown.com/{replay_id}"
POKEDEX_URL = "https://play.pokemonshowdown.com/data/pokedex.json"
USER_AGENT = "414Final-draft-format-report/1.0 (class project; public replay summary)"

KNOWN_FORMATS = {
    "gen94v4doublesdraft": "[Gen 9] 4v4 Doubles Draft",
    "gen9champions4v4doublesdraft": "[Gen 9 Champions] 4v4 Doubles Draft",
}

SCRIPT_DIR = Path(__file__).resolve().parent
SIDES = ("p1", "p2")
SLOTS = ("p1a", "p1b", "p2a", "p2b")
MEGA_SUFFIXES = ("-Mega-X", "-Mega-Y", "-Mega", "-Primal")
EXCLUDED_NONSTANDARD = {"Past", "CAP", "Future", "Custom", "LGPE", "Unobtainable", "Gigantamax"}
TYPE_ORDER = (
    "Normal",
    "Fire",
    "Water",
    "Electric",
    "Grass",
    "Ice",
    "Fighting",
    "Poison",
    "Ground",
    "Flying",
    "Psychic",
    "Bug",
    "Rock",
    "Ghost",
    "Dragon",
    "Dark",
    "Steel",
    "Fairy",
    "Unknown",
)


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def fold(name: str) -> str:
    """Pokemon Showdown id, with accents folded so Flabébé matches flabebe."""
    decomposed = unicodedata.normalize("NFKD", name)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", ascii_text.lower())


def pre_mega(species: str) -> str:
    for suffix in MEGA_SUFFIXES:
        if species.endswith(suffix):
            return species[: -len(suffix)]
    return species


def match_preview(species: str, preview: list[str]) -> str:
    """Map a switched-in forme back to the species named at team preview."""
    if species in preview:
        return species
    base = pre_mega(species)
    if base in preview:
        return base
    candidates = [name for name in preview if species.startswith(name + "-")]
    if candidates:
        return max(candidates, key=len)
    return species


def parse_ident(ident: str) -> tuple[str, str] | None:
    """Split 'p1a: Nick Name' into ('p1', 'Nick Name'). Nicknames may contain colons."""
    if len(ident) >= 5 and ident[:3] in SLOTS and ident[3:5] == ": ":
        return ident[:2], ident[5:]
    return None


def _tag(parts: list[str], prefix: str) -> str | None:
    """The text after a protocol tag such as '[of] ' or '[from] ', if present."""
    for part in parts:
        if part.startswith(prefix):
            return part[len(prefix):].strip()
    return None


# An item that arrives this way was another Pokémon's at Team Preview.
_TAKEN_ITEM_SOURCES = ("move: ", "ability: Pickpocket", "ability: Magician", "ability: Pickup")


def _taken_item(tags: list[str]) -> bool:
    source = _tag(tags, "[from] ")
    return source is not None and source.startswith(_TAKEN_ITEM_SOURCES)


def level_50_speed(base: int, ev: int, positive: bool | None) -> int:
    """Level 50 speed with 31 IVs.

    positive True is a boosting nature, False is a lowering nature, None is neutral.
    """
    inner = (2 * base + 31 + ev // 4) * 50 // 100 + 5
    if positive is True:
        return inner * 11 // 10
    if positive is False:
        return inner * 9 // 10
    return inner


def wilson_lower(wins: int, decided: int, z: float = 1.96) -> float:
    """Lower bound of a 95% Wilson interval for a win rate."""
    if decided <= 0:
        return 0.0
    p = wins / decided
    z2 = z * z
    denom = 1 + z2 / decided
    centre = p + z2 / (2 * decided)
    margin = z * math.sqrt((p * (1 - p) + z2 / (4 * decided)) / decided)
    return (centre - margin) / denom


def fetch_bytes(url: str, timeout: float = 45.0) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    delay = 1.0
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
        except urllib.error.URLError as exc:
            last_error = exc
            if attempt == 3:
                raise
        time.sleep(delay)
        delay *= 2
    raise RuntimeError(f"failed to fetch {url}") from last_error


def fetch_json(url: str) -> object:
    return json.loads(fetch_bytes(url).decode("utf-8"))


def search_replays(format_id: str, max_replays: int) -> list[dict]:
    """Newest public replays for a format. The search API pages with `before`."""
    found: list[dict] = []
    seen: set[str] = set()
    before: int | None = None
    while len(found) < max_replays:
        params = {"format": format_id}
        if before is not None:
            params["before"] = str(before)
        url = SEARCH_URL + "?" + urllib.parse.urlencode(params)
        page = fetch_json(url)
        if not isinstance(page, list) or not page:
            break
        added = 0
        for row in page:
            replay_id = row.get("id")
            if not isinstance(replay_id, str) or replay_id in seen:
                continue
            if re.fullmatch(r"[A-Za-z0-9_-]+", replay_id) is None:
                continue
            seen.add(replay_id)
            found.append(row)
            added += 1
            if len(found) >= max_replays:
                break
        if added == 0:
            break
        before = int(page[-1]["uploadtime"])
    return found


@dataclass
class Side:
    player: str
    preview: list[str]
    teras: list[str | None]
    moves: dict[str, set[str]] = field(default_factory=dict)
    items: dict[str, set[str]] = field(default_factory=dict)
    abilities: dict[str, set[str]] = field(default_factory=dict)
    tera_clicked: dict[str, str] = field(default_factory=dict)


@dataclass
class Game:
    replay_id: str
    uploadtime: int
    format_name: str
    rules: tuple[str, ...]
    best_of_three: bool
    pick_size: int | None
    brought: dict[str, int]
    winner_side: str | None
    tie: bool
    sides: dict[str, Side]


def parse_log(log: str) -> dict | None:
    """Parse a replay protocol log into one game.

    Returns None when the log has no finished battle with two team previews.
    Pokemon are keyed by the team-preview species, so Mega and Terastal formes
    stay attached to the Pokemon that was registered.
    """
    players: dict[str, str] = {}
    previews: dict[str, list[str]] = {side: [] for side in SIDES}
    tera_by_player: dict[str, list[tuple[str, str]]] = defaultdict(list)
    rules: list[str] = []
    best_of_three = False
    pick_size: int | None = None
    brought: dict[str, int] = {}
    winner_name: str | None = None
    tie = False
    nick_to_species: dict[tuple[str, str], str] = {}
    moves: dict[str, dict[str, set[str]]] = {side: defaultdict(set) for side in SIDES}
    items: dict[str, dict[str, set[str]]] = {side: defaultdict(set) for side in SIDES}
    abilities: dict[str, dict[str, set[str]]] = {side: defaultdict(set) for side in SIDES}
    tera_clicked: dict[str, dict[str, str]] = {side: {} for side in SIDES}

    def species_for(side: str, nickname: str) -> str | None:
        return nick_to_species.get((side, nickname))

    def remember(side: str, nickname: str, raw_species: str, replace: bool) -> None:
        # Team preview hides some formes as "Dudunsparce-*". The switch line
        # has the real forme, so swap that placeholder before attributing moves.
        revealed = pre_mega(raw_species.split(",")[0])
        for index, name in enumerate(previews[side]):
            if not name.endswith("-*"):
                continue
            base = name[:-2]
            if revealed == base or revealed.startswith(base + "-"):
                previews[side][index] = revealed
                break
        species = match_preview(revealed, previews[side])
        key = (side, nickname)
        if replace or key not in nick_to_species:
            nick_to_species[key] = species

    for raw_line in log.splitlines():
        line = raw_line.rstrip("\r")
        if not line.startswith("|"):
            continue
        if line.startswith("|raw|") and "'s Tera Types:" in line:
            body = html.unescape(line[5:])
            player_name, _, rest = body.partition("'s Tera Types:")
            icons = re.findall(r'<psicon (pokemon|type)="([^"]*)"\s*/?>', rest)
            pairs: list[tuple[str, str]] = []
            index = 0
            while index + 1 < len(icons):
                kind, value = icons[index]
                next_kind, next_value = icons[index + 1]
                if kind == "pokemon" and next_kind == "type":
                    pairs.append((value, next_value))
                    index += 2
                else:
                    index += 1
            tera_by_player[player_name.strip()] = pairs
            continue

        parts = line.split("|")[1:]
        if not parts:
            continue
        cmd = parts[0]
        if cmd == "player" and len(parts) >= 3 and parts[1] in SIDES and parts[1] not in players:
            players[parts[1]] = parts[2]
        elif cmd == "poke" and len(parts) >= 3 and parts[1] in SIDES:
            previews[parts[1]].append(parts[2].split(",")[0])
        elif cmd == "rule" and len(parts) >= 2:
            rules.append(parts[1])
        elif cmd == "uhtml" and len(parts) >= 2 and parts[1] == "bestof":
            best_of_three = True
        elif cmd == "teampreview" and len(parts) >= 2 and parts[1].isdigit():
            pick_size = int(parts[1])
        elif cmd == "teamsize" and len(parts) >= 3 and parts[1] in SIDES and parts[2].isdigit():
            brought[parts[1]] = int(parts[2])
        elif cmd == "win" and len(parts) >= 2:
            winner_name = parts[1]
            tie = False
        elif cmd == "tie":
            tie = True
            winner_name = None
        elif cmd in ("switch", "drag", "replace") and len(parts) >= 3:
            ident = parse_ident(parts[1])
            if ident is not None:
                remember(ident[0], ident[1], parts[2], replace=cmd == "replace")
        elif cmd == "move" and len(parts) >= 3:
            ident = parse_ident(parts[1])
            if ident is not None:
                species = species_for(*ident)
                if species:
                    moves[ident[0]][species].add(parts[2])
        elif cmd == "-ability" and len(parts) >= 3:
            ident = parse_ident(parts[1])
            source = _tag(parts[3:], "[from] ")
            if ident is not None and source is None:
                species = species_for(*ident)
                if species:
                    abilities[ident[0]][species].add(parts[2])
            elif ident is not None and source.startswith("ability: "):
                # Trace and its relatives: the user has the copier, and the
                # shown ability belongs to the [of] Pokémon.
                species = species_for(*ident)
                if species:
                    abilities[ident[0]][species].add(source[9:].strip())
                owner = parse_ident(_tag(parts[3:], "[of] ") or "")
                owner_species = species_for(*owner) if owner else None
                if owner_species:
                    abilities[owner[0]][owner_species].add(parts[2])
        elif cmd == "-terastallize" and len(parts) >= 3:
            ident = parse_ident(parts[1])
            if ident is not None:
                species = species_for(*ident)
                if species:
                    tera_clicked[ident[0]][species] = parts[2]
        elif cmd in ("-item", "-enditem", "item") and len(parts) >= 3:
            ident = parse_ident(parts[1])
            if ident is not None and not (cmd == "-item" and _taken_item(parts[3:])):
                species = species_for(*ident)
                if species:
                    items[ident[0]][species].add(parts[2])
        elif cmd == "-mega" and len(parts) >= 4:
            ident = parse_ident(parts[1])
            if ident is not None:
                species = species_for(*ident)
                if species:
                    items[ident[0]][species].add(parts[3])
        if cmd in ("-damage", "-heal", "-activate", "-item", "-enditem", "item", "-status"):
            ident = parse_ident(parts[1]) if len(parts) >= 2 else None
            if ident is None:
                continue
            species = species_for(*ident)
            if not species:
                continue
            for part in parts[2:]:
                if part.startswith("item: "):
                    items[ident[0]][species].add(part[6:].strip())
                elif "[from] item: " in part:
                    # Rocky Helmet, Jaboca Berry and the like name their holder
                    # in [of]. The line's own Pokémon is the one that was hurt.
                    holder = ident
                    tagged = _tag(parts[2:], "[of] ")
                    if tagged is not None:
                        holder = parse_ident(tagged)
                    holder_species = species_for(*holder) if holder else None
                    if holder_species:
                        items[holder[0]][holder_species].add(part.split("[from] item: ", 1)[1].strip())
                elif part.startswith("ability: "):
                    abilities[ident[0]][species].add(part[9:].strip())

    for side in SIDES:
        previews[side] = [name[:-2] if name.endswith("-*") else name for name in previews[side]]

    if not previews["p1"] or not previews["p2"]:
        return None
    if winner_name is None and not tie:
        return None

    winner_side = None
    for side, name in players.items():
        if name == winner_name:
            winner_side = side
            break
    if winner_name and winner_side is None:
        return None

    sides: dict[str, dict] = {}
    for side in SIDES:
        player = players.get(side)
        if not player:
            return None
        by_id = {fold(name): name for name in previews[side]}
        tera_found: dict[str, str] = {}
        tera_pairs = tera_by_player.get(player)
        if not tera_pairs:
            folded_players = {key.casefold(): value for key, value in tera_by_player.items()}
            tera_pairs = folded_players.get(player.casefold(), [])
        for pokemon_id, tera_type in tera_pairs:
            species = by_id.get(fold(pokemon_id))
            if species:
                tera_found[species] = tera_type
        sides[side] = {
            "player": player,
            "preview": previews[side],
            "teras": [tera_found.get(species) for species in previews[side]],
            "moves": {species: set(values) for species, values in moves[side].items()},
            "items": {species: set(values) for species, values in items[side].items()},
            "abilities": {species: set(values) for species, values in abilities[side].items()},
            "tera_clicked": dict(tera_clicked[side]),
        }
    return {
        "rules": tuple(rules),
        "best_of_three": best_of_three,
        "pick_size": pick_size,
        "brought": brought,
        "winner_side": winner_side,
        "tie": tie,
        "sides": sides,
    }


class Pokedex:
    def __init__(self, data: dict):
        self.by_name: dict[str, dict] = {}
        self.by_id: dict[str, dict] = {}
        for species_id, entry in data.items():
            if not isinstance(entry, dict) or "name" not in entry:
                continue
            self.by_id[species_id] = entry
            self.by_name[entry["name"]] = entry

    def lookup(self, species: str) -> dict | None:
        if species.endswith("-*"):
            species = species[:-2]
        if species in self.by_name:
            return self.by_name[species]
        folded = fold(species)
        if folded in self.by_id:
            return self.by_id[folded]
        parts = species.split("-")
        while len(parts) > 1:
            parts.pop()
            base = "-".join(parts)
            if base in self.by_name:
                return self.by_name[base]
            folded = fold(base)
            if folded in self.by_id:
                return self.by_id[folded]
        return None

    def legal_entries(self) -> list[dict]:
        """Gen 9 species and formes that can be named on a team preview.

        Battle-only transformations (Megas, Palafin-Hero, Terapagos-Stellar)
        are excluded. Plate and mask formes stay, because team preview lists
        them as their own name.
        """
        entries = []
        for entry in self.by_name.values():
            if not isinstance(entry.get("num"), int) or entry["num"] <= 0:
                continue
            if entry.get("isNonstandard") in EXCLUDED_NONSTANDARD:
                continue
            if entry.get("battleOnly") or entry.get("cosmeticForme"):
                continue
            name = entry["name"]
            if name.endswith(("-Gmax", "-Mega", "-Mega-X", "-Mega-Y", "-Primal")):
                continue
            entries.append(entry)
        entries.sort(key=lambda entry: entry["name"])
        return entries


def load_pokedex(cache_dir: Path, refresh: bool) -> Pokedex | None:
    path = cache_dir / "pokedex.json"
    try:
        if path.exists() and not refresh:
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            print("Downloading the Pokemon Showdown Pokedex...", file=sys.stderr)
            data = fetch_json(POKEDEX_URL)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
    except (OSError, urllib.error.URLError, json.JSONDecodeError, UnicodeError) as exc:
        print(f"Pokedex unavailable ({exc}). Types and speed benchmarks will be omitted.", file=sys.stderr)
        return None
    if not isinstance(data, dict):
        print("Pokedex response was not an object. Types and speed benchmarks will be omitted.", file=sys.stderr)
        return None
    return Pokedex(data)


def load_replay(replay_id: str, cache_dir: Path, refresh: bool) -> dict:
    path = cache_dir / "replays" / f"{replay_id}.json"
    if path.exists() and not refresh:
        return json.loads(path.read_text(encoding="utf-8"))
    data = fetch_json(REPLAY_URL.format(replay_id=replay_id))
    if not isinstance(data, dict):
        raise ValueError("replay response was not an object")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def game_from_replay(replay_id: str, data: dict) -> Game | None:
    parsed = parse_log(data.get("log") or "")
    if parsed is None:
        return None
    sides = {}
    for side, payload in parsed["sides"].items():
        sides[side] = Side(
            player=payload["player"],
            preview=payload["preview"],
            teras=payload["teras"],
            moves=payload["moves"],
            items=payload["items"],
            abilities=payload["abilities"],
            tera_clicked=payload["tera_clicked"],
        )
    return Game(
        replay_id=replay_id,
        uploadtime=int(data.get("uploadtime") or 0),
        format_name=str(data.get("format") or ""),
        rules=parsed["rules"],
        best_of_three=parsed["best_of_three"],
        pick_size=parsed["pick_size"],
        brought=parsed["brought"],
        winner_side=parsed["winner_side"],
        tie=parsed["tie"],
        sides=sides,
    )


def counter_rows(counter: Counter) -> list[dict]:
    return [{"name": name, "count": count} for name, count in counter.most_common()]


def rate(wins: int, decided: int) -> float | None:
    if decided <= 0:
        return None
    return wins / decided


def _new_threat() -> dict:
    return {
        "opp_games": Counter(),
        "opp_wins": Counter(),
        "squad_games": Counter(),
        "squad_wins": Counter(),
    }


def _add_threat(bucket: dict, opponents: list[str], won: bool) -> None:
    squad = tuple(sorted(opponents))
    bucket["squad_games"][squad] += 1
    if won:
        bucket["squad_wins"][squad] += 1
    for name in opponents:
        bucket["opp_games"][name] += 1
        if won:
            bucket["opp_wins"][name] += 1


def _pack_threats(bucket: dict, min_squad_games: int) -> dict:
    opponents = []
    for name, games in bucket["opp_games"].items():
        wins = bucket["opp_wins"][name]
        opponents.append(
            {
                "name": name,
                "games": games,
                "wins": wins,
                "losses": games - wins,
                "win_rate": rate(wins, games),
            }
        )
    opponents.sort(key=lambda row: (row["win_rate"], -row["losses"], -row["games"], row["name"]))
    squads = []
    for squad, games in bucket["squad_games"].items():
        if games < min_squad_games:
            continue
        wins = bucket["squad_wins"][squad]
        losses = games - wins
        squads.append(
            {
                "pokemon": list(squad),
                "games": games,
                "wins": wins,
                "losses": losses,
                "win_rate": rate(wins, games),
            }
        )
    squads.sort(key=lambda row: (row["win_rate"] if row["win_rate"] is not None else 1, -row["games"]))
    return {"pokemon": opponents, "squads": squads[:15]}


def _attach_counterplay(
    games: list[Game],
    pokemon_rows: list[dict],
    pair_rows: list[dict],
    trio_rows: list[dict],
    team_rows: list[dict],
    min_games: int,
    min_players: int,
    min_meetings: int,
) -> None:
    """Record what each strong group faced, and how often that side won."""
    group_games = max(4, min_games // 2)
    pokemon_keys = {
        row["name"]
        for row in pokemon_rows
        if (row["wins"] + row["losses"]) >= min_games and row["players"] >= min_players
    }
    pair_keys = {
        tuple(row["pokemon"])
        for row in pair_rows
        if (row["wins"] + row["losses"]) >= group_games and row["players"] >= 2
    }
    trio_keys = {
        tuple(row["pokemon"])
        for row in trio_rows
        if (row["wins"] + row["losses"]) >= group_games and row["players"] >= 2
    }
    squad_keys = {tuple(row["pokemon"]) for row in team_rows if row["games"] >= 2}
    stores = {
        "pokemon": defaultdict(_new_threat),
        "pairs": defaultdict(_new_threat),
        "trios": defaultdict(_new_threat),
        "squads": defaultdict(_new_threat),
    }
    for game in games:
        if game.winner_side not in SIDES:
            continue
        rosters = {
            side_key: list(dict.fromkeys(side.preview))
            for side_key, side in game.sides.items()
        }
        for side_key, roster in rosters.items():
            other = "p2" if side_key == "p1" else "p1"
            opponents = rosters.get(other) or []
            if not opponents:
                continue
            won = game.winner_side == side_key
            ordered = sorted(roster)
            present = {
                "pokemon": [name for name in ordered if name in pokemon_keys],
                "pairs": [pair for pair in combinations(ordered, 2) if pair in pair_keys],
                "trios": [trio for trio in combinations(ordered, 3) if trio in trio_keys] if len(ordered) <= 8 else [],
                "squads": [tuple(ordered)] if tuple(ordered) in squad_keys else [],
            }
            for kind, keys in present.items():
                for key in keys:
                    _add_threat(stores[kind][key], opponents, won)

    for row in pokemon_rows:
        bucket = stores["pokemon"].get(row["name"])
        if bucket is not None:
            row["threats"] = _pack_threats(bucket, min_meetings)
    for rows, kind in ((pair_rows, "pairs"), (trio_rows, "trios"), (team_rows, "squads")):
        for row in rows:
            bucket = stores[kind].get(tuple(row["pokemon"]))
            if bucket is not None:
                row["threats"] = _pack_threats(bucket, min_meetings)


def _draft_pool(games: list[Game], pokemon_rows: list[dict], dex: Pokedex | None) -> dict:
    observed_names = {row["name"] for row in pokemon_rows}
    legal_rows = []
    legal_names: set[str] = set()
    legal_types: Counter = Counter()
    base_species: set[str] = set()
    if dex is not None:
        for entry in dex.legal_entries():
            name = entry["name"]
            types = list(entry.get("types") or [])
            base = entry.get("baseSpecies") or name
            legal_names.add(name)
            base_species.add(base)
            legal_types.update(types)
            legal_rows.append(
                {
                    "name": name,
                    "types": types,
                    "base_species": base,
                    "seen": name in observed_names,
                }
            )
    observed_types: Counter = Counter()
    observed_rows = []
    for row in pokemon_rows:
        types = list(row["types"] or [])
        observed_types.update(types or ["Unknown"])
        observed_rows.append(
            {
                "name": row["name"],
                "types": types,
                "players": row["players"],
                "games": row["games"],
                "usage": row["usage"],
                "in_legal_pool": (row["name"] in legal_names) if dex is not None else None,
            }
        )
    sheets = []
    by_player: dict[str, Counter] = defaultdict(Counter)
    player_games: Counter = Counter()
    for game in games:
        for side in game.sides.values():
            player_games[side.player] += 1
            for species in dict.fromkeys(side.preview):
                by_player[side.player][species] += 1
    for player, games_played in player_games.most_common():
        species_counts = by_player[player]
        sheets.append(
            {
                "player": player,
                "games": games_played,
                "species": [{"name": name, "games": count} for name, count in species_counts.most_common()],
            }
        )
    type_names = list(TYPE_ORDER)
    for type_name in list(legal_types) + list(observed_types):
        if type_name not in type_names:
            type_names.append(type_name)
    by_type = []
    for type_name in type_names:
        observed_count = observed_types.get(type_name, 0)
        legal_count = legal_types.get(type_name, 0)
        if observed_count or legal_count:
            by_type.append({"name": type_name, "observed": observed_count, "legal": legal_count})
    outside = sorted(name for name in observed_names if dex is not None and name not in legal_names)
    return {
        "pick_order_available": False,
        "pick_order_note": (
            "Pokemon Showdown replays do not include the snake draft. "
            "There is no public feed of which species were still available at each pick, or the order they were taken. "
            "The observed pool is every species that was registered at team preview. "
            "A player sheet is every species that player registered across their games."
        ),
        "legal_source": (
            "Gen 9 Pokedex entries from play.pokemonshowdown.com, excluding Past, CAP, Future, "
            "Custom, LGPE, and battle-only formes such as Megas."
        ),
        "legal_count": len(legal_rows),
        "legal_base_species": len(base_species),
        "observed_count": len(observed_rows),
        "observed_in_legal_pool": sum(1 for row in observed_rows if row["in_legal_pool"]),
        "observed_outside_legal": outside,
        "by_type": by_type,
        "observed": observed_rows,
        "legal": legal_rows,
        "player_sheets": sheets,
    }


def select_modal_ruleset(games: list[Game]) -> tuple[list[Game], dict]:
    """Keep the games that share the most common rule list.

    Rule order is ignored. A challenge that adds or drops a rule, such as a
    Little Cup match, is a different ruleset and is left out of the totals.
    """
    info = {
        "rules": [],
        "rules_game_count": 0,
        "games_parsed_total": len(games),
        "games_excluded_other_rules": 0,
        "other_rulesets": [],
    }
    if not games:
        return games, info
    counts: Counter[frozenset[str]] = Counter(frozenset(game.rules) for game in games)
    modal_key, _ = counts.most_common(1)[0]
    kept = [game for game in games if frozenset(game.rules) == modal_key]
    display = Counter(game.rules for game in kept).most_common(1)[0][0]
    others = []
    for key, count in counts.most_common():
        if key == modal_key:
            continue
        others.append(
            {
                "games": count,
                "extra": sorted(key - modal_key),
                "missing": sorted(modal_key - key),
            }
        )
        if len(others) == 3:
            break
    info.update(
        {
            "rules": list(display),
            "rules_game_count": len(kept),
            "games_excluded_other_rules": len(games) - len(kept),
            "other_rulesets": others,
        }
    )
    return kept, info


def build_summary(
    format_id: str,
    games: list[Game],
    dex: Pokedex | None,
    requested: int,
    skipped: Counter,
    min_games: int = 8,
    min_players: int = 4,
    min_meetings: int = 8,
) -> dict:
    games, rules_info = select_modal_ruleset(games)
    pokemon: dict[str, dict] = {}

    def slot(name: str) -> dict:
        rec = pokemon.get(name)
        if rec is None:
            rec = {
                "games": 0,
                "wins": 0,
                "losses": 0,
                "ties": 0,
                "players": set(),
                "tera": Counter(),
                "tera_known": 0,
                "tera_clicked": Counter(),
                "moves": Counter(),
                "items": Counter(),
                "abilities": Counter(),
                "partners": Counter(),
                "partner_players": defaultdict(set),
            }
            pokemon[name] = rec
        return rec

    pair_games: Counter = Counter()
    pair_wins: Counter = Counter()
    pair_decided: Counter = Counter()
    pair_players: dict[tuple[str, str], set] = defaultdict(set)
    trio_games: Counter = Counter()
    trio_wins: Counter = Counter()
    trio_decided: Counter = Counter()
    trio_players: dict[tuple[str, str, str], set] = defaultdict(set)
    team_games: Counter = Counter()
    team_wins: Counter = Counter()
    team_decided: Counter = Counter()
    team_players: dict[tuple[str, ...], set] = defaultdict(set)
    move_teams: Counter = Counter()
    item_teams: Counter = Counter()
    ability_teams: Counter = Counter()
    type_teams: Counter = Counter()
    preview_sizes: Counter = Counter()
    pick_sizes: Counter = Counter()
    brought_sizes: Counter = Counter()

    total_previews = 0
    for game in games:
        if game.pick_size is not None:
            pick_sizes[game.pick_size] += 1
        for side_key, side in game.sides.items():
            total_previews += 1
            roster = list(dict.fromkeys(side.preview))
            preview_sizes[len(side.preview)] += 1
            if side_key in game.brought:
                brought_sizes[game.brought[side_key]] += 1
            won = game.winner_side == side_key
            lost = game.winner_side is not None and not won
            tied = bool(game.tie and game.winner_side is None)
            for species in roster:
                rec = slot(species)
                rec["games"] += 1
                rec["players"].add(side.player)
                if won:
                    rec["wins"] += 1
                elif lost:
                    rec["losses"] += 1
                elif tied:
                    rec["ties"] += 1
            for species, tera_type in zip(side.preview, side.teras):
                if tera_type:
                    rec = slot(species)
                    rec["tera"][tera_type] += 1
                    rec["tera_known"] += 1
            roster_set = set(roster)
            for species, tera_type in side.tera_clicked.items():
                if species in roster_set:
                    slot(species)["tera_clicked"][tera_type] += 1
            for species, values in side.moves.items():
                if species in roster_set:
                    slot(species)["moves"].update(values)
            for species, values in side.items.items():
                if species in roster_set:
                    slot(species)["items"].update(values)
            for species, values in side.abilities.items():
                if species in roster_set:
                    slot(species)["abilities"].update(values)

            ordered = sorted(roster)
            for left, right in combinations(ordered, 2):
                key = (left, right)
                pair_games[key] += 1
                if won:
                    pair_wins[key] += 1
                if won or lost:
                    pair_decided[key] += 1
                pair_players[key].add(side.player)
                slot(left)["partners"][right] += 1
                slot(right)["partners"][left] += 1
                slot(left)["partner_players"][right].add(side.player)
                slot(right)["partner_players"][left].add(side.player)
            if len(ordered) <= 8:
                for trio in combinations(ordered, 3):
                    trio_games[trio] += 1
                    if won:
                        trio_wins[trio] += 1
                    if won or lost:
                        trio_decided[trio] += 1
                    trio_players[trio].add(side.player)
            team_key = tuple(ordered)
            team_games[team_key] += 1
            if won:
                team_wins[team_key] += 1
            if won or lost:
                team_decided[team_key] += 1
            team_players[team_key].add(side.player)

            revealed_moves: set[str] = set()
            revealed_items: set[str] = set()
            revealed_abilities: set[str] = set()
            for values in side.moves.values():
                revealed_moves.update(values)
            for values in side.items.values():
                revealed_items.update(values)
            for values in side.abilities.values():
                revealed_abilities.update(values)
            move_teams.update(revealed_moves)
            item_teams.update(revealed_items)
            ability_teams.update(revealed_abilities)

            present_types: set[str] = set()
            if dex is not None:
                for species in roster:
                    entry = dex.lookup(species)
                    if entry:
                        present_types.update(entry.get("types") or [])
            type_teams.update(present_types)

    pokemon_rows = []
    for name, rec in pokemon.items():
        decided = rec["wins"] + rec["losses"]
        entry = dex.lookup(name) if dex is not None else None
        base_speed = None
        speed = None
        types: list[str] = []
        if entry:
            types = list(entry.get("types") or [])
            base_stats = entry.get("baseStats") or {}
            if isinstance(base_stats.get("spe"), int):
                base_speed = base_stats["spe"]
                speed = {
                    "neutral_0ev": level_50_speed(base_speed, 0, None),
                    "plus_252": level_50_speed(base_speed, 252, True),
                    "minus_252": level_50_speed(base_speed, 252, False),
                }
        pokemon_rows.append(
            {
                "name": name,
                "games": rec["games"],
                "players": len(rec["players"]),
                "wins": rec["wins"],
                "losses": rec["losses"],
                "ties": rec["ties"],
                "usage": rec["games"] / total_previews if total_previews else 0.0,
                "win_rate": rate(rec["wins"], decided),
                "wilson_lower": wilson_lower(rec["wins"], decided) if decided else 0.0,
                "types": types,
                "base_speed": base_speed,
                "speed_level_50": speed,
                "tera_known": rec["tera_known"],
                "tera": counter_rows(rec["tera"]),
                "tera_clicked": counter_rows(rec["tera_clicked"]),
                "moves": counter_rows(rec["moves"]),
                "items": counter_rows(rec["items"]),
                "abilities": counter_rows(rec["abilities"]),
                "partners": [
                    {
                        "name": other,
                        "games": count,
                        "players": len(rec["partner_players"][other]),
                    }
                    for other, count in rec["partners"].most_common()
                ],
            }
        )
    pokemon_rows.sort(key=lambda row: (-row["players"], -row["games"], row["name"]))

    def group_rows(games_counter, wins_counter, decided_counter, players_map, label_key):
        rows = []
        for key, count in games_counter.items():
            decided = decided_counter[key]
            wins = wins_counter[key]
            rows.append(
                {
                    label_key: list(key),
                    "games": count,
                    "players": len(players_map[key]),
                    "wins": wins,
                    "losses": decided - wins,
                    "ties": count - decided,
                    "win_rate": rate(wins, decided),
                    "wilson_lower": wilson_lower(wins, decided) if decided else 0.0,
                }
            )
        rows.sort(key=lambda row: (-row["players"], -row["games"], -row["wins"], row[label_key]))
        return rows

    dated = [game for game in games if game.uploadtime]
    earliest = min(dated, key=lambda game: game.uploadtime) if dated else None
    latest = max(dated, key=lambda game: game.uploadtime) if dated else None
    upload_times = [game.uploadtime for game in dated]
    format_names = Counter(game.format_name for game in games if game.format_name)
    format_name = format_names.most_common(1)[0][0] if format_names else KNOWN_FORMATS.get(format_id, format_id)
    unique_players = {side.player for game in games for side in game.sides.values()}
    tera_known = sum(row["tera_known"] for row in pokemon_rows)
    tera_slots = sum(row["games"] for row in pokemon_rows)

    game_rows = []
    for game in games:
        winner = None
        if game.winner_side and game.winner_side in game.sides:
            winner = game.sides[game.winner_side].player
        side_rows = []
        for side_key in SIDES:
            side = game.sides[side_key]
            revealed = {}
            species_names = set(side.preview)
            species_names.update(side.moves)
            species_names.update(side.items)
            species_names.update(side.abilities)
            species_names.update(side.tera_clicked)
            for species in sorted(species_names):
                revealed[species] = {
                    "moves": sorted(side.moves.get(species, ())),
                    "items": sorted(side.items.get(species, ())),
                    "abilities": sorted(side.abilities.get(species, ())),
                    "tera_clicked": side.tera_clicked.get(species),
                }
            side_rows.append(
                {
                    "player": side.player,
                    "won": game.winner_side == side_key,
                    "preview": side.preview,
                    "tera": side.teras,
                    "brought": game.brought.get(side_key),
                    "revealed": revealed,
                }
            )
        game_rows.append(
            {
                "id": game.replay_id,
                "url": WATCH_URL.format(replay_id=game.replay_id),
                "uploadtime": game.uploadtime,
                "best_of_three": game.best_of_three,
                "winner": winner,
                "tie": game.tie and game.winner_side is None,
                "sides": side_rows,
            }
        )

    pair_rows = group_rows(pair_games, pair_wins, pair_decided, pair_players, "pokemon")
    trio_rows = group_rows(trio_games, trio_wins, trio_decided, trio_players, "pokemon")
    team_rows = group_rows(team_games, team_wins, team_decided, team_players, "pokemon")
    _attach_counterplay(
        games, pokemon_rows, pair_rows, trio_rows, team_rows, min_games, min_players, min_meetings
    )
    draft_pool = _draft_pool(games, pokemon_rows, dex)

    return {
        "meta": {
            "format_id": format_id,
            "format_name": format_name,
            "source": SEARCH_URL,
            "replay_source": "https://replay.pokemonshowdown.com/",
            "pokedex_source": POKEDEX_URL,
            "replays_requested": requested,
            "games_parsed": len(games),
            "games_parsed_total": rules_info["games_parsed_total"],
            "games_excluded_other_rules": rules_info["games_excluded_other_rules"],
            "skipped": dict(skipped),
            "team_previews": total_previews,
            "unique_players": len(unique_players),
            "best_of_three_games": sum(1 for game in games if game.best_of_three),
            "upload_time_min": earliest.uploadtime if earliest else None,
            "upload_time_max": latest.uploadtime if latest else None,
            "upload_time_min_text": format_upload(earliest.uploadtime) if earliest else None,
            "upload_time_max_text": format_upload(latest.uploadtime) if latest else None,
            "upload_time_min_replay": earliest.replay_id if earliest else None,
            "upload_time_max_replay": latest.replay_id if latest else None,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "preview_sizes": {str(key): value for key, value in sorted(preview_sizes.items())},
            "pick_sizes": {str(key): value for key, value in sorted(pick_sizes.items())},
            "brought_sizes": {str(key): value for key, value in sorted(brought_sizes.items())},
            "rules": rules_info["rules"],
            "rules_game_count": rules_info["rules_game_count"],
            "other_rulesets": rules_info["other_rulesets"],
            "tera_coverage": (tera_known / tera_slots) if tera_slots else 0.0,
            "notes": [
                "Public replays are voluntary uploads of unrated challenge battles.",
                "A best-of-3 is stored as one replay per game.",
                "usage is the share of team previews that registered the Pokemon.",
                "team win rate counts the whole registered squad, including Pokemon that never switched in.",
                "Forfeits count as wins for the named winner.",
                "Moves, items, and abilities are recorded only when the log reveals them.",
                "Tera types are taken from team preview when the battle shows them.",
                "Speed figures are level-50 benchmarks with 31 IVs, not the spreads used in the games.",
                "Counts, win rates, sheets, and counterplay use only games with the most common ruleset.",
                "The match range is the upload time Pokemon Showdown stored on each replay used.",
                "Snake-draft pick order is not in the replay. Player sheets are the species each player registered.",
                "A counterplay record is this side's wins and losses when the opponent's squad contained that Pokemon or was that exact squad.",
            ],
        },
        "pokemon": pokemon_rows,
        "pairs": pair_rows,
        "trios": trio_rows,
        "teams": team_rows,
        "draft_pool": draft_pool,
        "moves": [
            {"name": name, "teams": count, "share": count / total_previews if total_previews else 0.0}
            for name, count in move_teams.most_common()
        ],
        "items": [
            {"name": name, "teams": count, "share": count / total_previews if total_previews else 0.0}
            for name, count in item_teams.most_common()
        ],
        "abilities": [
            {"name": name, "teams": count, "share": count / total_previews if total_previews else 0.0}
            for name, count in ability_teams.most_common()
        ],
        "types": [
            {"name": name, "teams": count, "share": count / total_previews if total_previews else 0.0}
            for name, count in type_teams.most_common()
        ],
        "games": game_rows,
    }


def format_upload(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def pct(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{100 * value:.1f}%"


def record(wins: int, losses: int) -> str:
    return f"{wins}-{losses}"


def render_table(headers: list[str], rows: list[list[object]], right: set[int] | None = None) -> list[str]:
    right = right or set()
    text_rows = [[str(cell) for cell in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in text_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def paint(row: list[str]) -> str:
        cells = []
        for index, cell in enumerate(row):
            if index in right:
                cells.append(cell.rjust(widths[index]))
            else:
                cells.append(cell.ljust(widths[index]))
        return "  ".join(cells).rstrip()

    lines = [paint(headers), paint(["-" * width for width in widths])]
    lines.extend(paint(row) for row in text_rows)
    return lines


def top_share(entries: list[dict], known: int) -> str:
    if not entries or known <= 0:
        return "-"
    best = entries[0]
    return f"{best['name']} {100 * best['count'] / known:.0f}%"


def mode_text(counts: dict, noun: str) -> str:
    if not counts:
        return "unknown"
    ranked = sorted(((int(key), value) for key, value in counts.items()), key=lambda item: (-item[1], item[0]))
    size, count = ranked[0]
    total = sum(value for _, value in ranked)
    return f"{size} on {count} of {total} {noun}"


def section(lines: list[str], title: str) -> None:
    lines.append("")
    lines.append(title)
    lines.append("-" * len(title))


def _type_names(types: list[str]) -> str:
    return "/".join(types) if types else "Unknown"


def render_draft_pool(lines: list[str], summary: dict, min_usage: float) -> None:
    pool = summary.get("draft_pool") or {}
    if not pool:
        return
    section(lines, "Draft pool")
    lines.append(textwrap.fill(pool["pick_order_note"], width=88))
    lines.append("")
    if pool["legal_count"]:
        lines.append(
            f"Legal ceiling: {pool['legal_count']} species and formes "
            f"({pool['legal_base_species']} base species) can be named on a Gen 9 team preview."
        )
        lines.append(textwrap.fill(pool["legal_source"], width=88))
        seen = pool["observed_in_legal_pool"]
        lines.append(
            f"Observed in these games: {pool['observed_count']} species, "
            f"{seen} of them inside that legal list."
        )
    else:
        lines.append(f"Observed in these games: {pool['observed_count']} species.")
        lines.append("The Pokedex was unavailable, so the legal ceiling is omitted.")
    outside = pool.get("observed_outside_legal") or []
    if outside:
        lines.append(
            "Registered names outside that legal list: "
            + ", ".join(outside[:12])
            + ("..." if len(outside) > 12 else "")
        )
    if pool.get("by_type"):
        lines.append("")
        lines.append("Counts are species that carry the type. A dual-type species counts twice.")
        rows = [
            [row["name"], str(row["observed"]), str(row["legal"]) if pool["legal_count"] else "-"]
            for row in pool["by_type"]
            if row["observed"] or row["legal"]
        ]
        lines.extend(render_table(["Type", "Seen", "Legal"], rows, {1, 2}))

    observed = pool.get("observed") or []
    usage_min = min_usage / 100.0
    if usage_min > 0:
        observed = [row for row in observed if row.get("usage", 0.0) >= usage_min]
    grouped: dict[str, list[str]] = defaultdict(list)
    for row in sorted(observed, key=lambda item: item["name"]):
        primary = (row["types"] or ["Unknown"])[0]
        grouped[primary].append(row["name"])
    section(lines, "Species that were registered")
    if usage_min > 0:
        lines.append(
            f"Grouped by primary type. Names here are the species at or above {_usage_label(min_usage)} usage. "
            "The counts above still include every species that was registered."
        )
    else:
        lines.append("Grouped by primary type. This is the pool people actually brought, not a draft board.")
    for type_name in list(TYPE_ORDER) + sorted(set(grouped) - set(TYPE_ORDER)):
        names = grouped.get(type_name)
        if not names:
            continue
        lines.append("")
        lines.append(f"{type_name} ({len(names)})")
        lines.append(
            textwrap.fill(
                ", ".join(names),
                width=88,
                initial_indent="  ",
                subsequent_indent="  ",
                break_on_hyphens=False,
            )
        )

    sheets = [sheet for sheet in pool.get("player_sheets") or [] if sheet["games"] >= 4]
    section(lines, "Player sheets")
    lines.append(
        "Species each player registered at team preview, with how many of that player's games included it. "
        "Pick order is unknown. Showing players with at least 4 games."
    )
    if not sheets:
        lines.append("No player has 4 games in this sample.")
        return
    for sheet in sheets[:25]:
        lines.append("")
        lines.append(f"{sheet['player']}  ({sheet['games']} games, {len(sheet['species'])} species)")
        parts = [f"{entry['name']} {entry['games']}" for entry in sheet["species"]]
        lines.append(
            textwrap.fill(
                ", ".join(parts),
                width=88,
                initial_indent="  ",
                subsequent_indent="  ",
                break_on_hyphens=False,
            )
        )
    hidden = len(sheets) - 25
    if hidden > 0:
        lines.append("")
        lines.append(f"{hidden} more players with at least 4 games are included in the JSON.")


def _usage_label(percent: float) -> str:
    return f"{percent:g}%"


def _meets_usage(names: list[str], usage_by_name: dict[str, float], minimum: float) -> bool:
    if minimum <= 0:
        return True
    return all(usage_by_name.get(name, 0.0) >= minimum for name in names)


def render_counterplay(
    lines: list[str],
    summary: dict,
    top: int,
    min_games: int,
    min_players: int,
    min_meetings: int,
    min_usage: float,
) -> None:
    section(lines, "Counterplay")
    usage_min = min_usage / 100.0
    usage_by_name = {row["name"]: row.get("usage", 0.0) for row in summary["pokemon"]}
    usage_clause = ""
    if usage_min > 0:
        usage_clause = (
            f" The group and the opposing Pokemon both need at least {_usage_label(min_usage)} usage."
        )
    lines.append(
        textwrap.fill(
            "Each record is how the group on the left did when the opponent's registered squad "
            "contained that Pokemon, or was that exact squad. Wins are this side's wins. "
            f"A matchup is listed only after {min_meetings} games, so a one-off loss does not get a win rate. "
            "A low win rate is a matchup this group loses."
            + usage_clause,
            width=88,
        )
    )
    def allowed(names: list[str]) -> bool:
        return _meets_usage(names, usage_by_name, usage_min)

    blocks = (
        (
            "Highest-win-rate Pokemon",
            [
                row
                for row in summary["pokemon"]
                if (row["wins"] + row["losses"]) >= min_games
                and row["players"] >= min_players
                and row.get("threats")
                and allowed([row["name"]])
            ],
            min(10, top),
            "name",
        ),
        (
            "Highest-win-rate duos",
            [
                row
                for row in summary["pairs"]
                if (row["wins"] + row["losses"]) >= min_games
                and row["players"] >= 2
                and row.get("threats")
                and allowed(row["pokemon"])
            ],
            min(8, top),
            "pokemon",
        ),
        (
            "Highest-win-rate trios",
            [
                row
                for row in summary["trios"]
                if (row["wins"] + row["losses"]) >= min_games
                and row["players"] >= 2
                and row.get("threats")
                and allowed(row["pokemon"])
            ],
            min(5, top),
            "pokemon",
        ),
        (
            "Highest-win-rate squads",
            [
                row
                for row in summary["teams"]
                if (row["wins"] + row["losses"]) >= min_games
                and row.get("threats")
                and allowed(row["pokemon"])
            ],
            min(5, top),
            "pokemon",
        ),
    )
    any_block = False
    for title, rows, limit, label_key in blocks:
        rows = sorted(rows, key=lambda row: (-row.get("wilson_lower", 0), -row["wins"], row.get("name") or row["pokemon"]))
        rows = rows[:limit]
        if not rows:
            continue
        any_block = True
        lines.append("")
        lines.append(title)
        for row in rows:
            label = row["name"] if label_key == "name" else " + ".join(row["pokemon"])
            lines.append("")
            lines.append(f"{label}  {record(row['wins'], row['losses'])}  {pct(row['win_rate'])}")
            threats = row.get("threats") or {}
            opponents = [
                item
                for item in threats.get("pokemon") or []
                if item["games"] >= min_meetings and allowed([item["name"]])
            ]
            losing = [item for item in opponents if item["losses"] > item["wins"]]
            if losing:
                lines.append("  Opposing Pokemon this group loses to:")
                shown = losing[:5]
            elif opponents:
                lines.append("  No losing matchup has enough games. Closest records:")
                shown = opponents[:3]
            else:
                shown = []
                lines.append(
                    f"  No opposing Pokemon above the usage floor was faced {min_meetings} times."
                )
            if shown:
                table = [
                    [
                        item["name"],
                        record(item["wins"], item["losses"]),
                        pct(item["win_rate"]),
                        str(item["games"]),
                    ]
                    for item in shown
                ]
                for painted in render_table(["Opponent", "W-L", "Win%", "Meetings"], table, {1, 2, 3}):
                    lines.append("  " + painted)
            squads = [
                squad
                for squad in (threats.get("squads") or [])
                if squad["games"] >= min_meetings and allowed(squad["pokemon"]) and squad["losses"] > squad["wins"]
            ]
            if not squads:
                squads = [
                    squad
                    for squad in (threats.get("squads") or [])
                    if squad["games"] >= min_meetings and allowed(squad["pokemon"])
                ]
                squad_label = "  No losing squad has enough games. Closest squads:"
            else:
                squad_label = "  Opposing squads, most of their wins first:"
            if squads:
                lines.append(squad_label)
                for squad in squads[:3]:
                    lines.append(
                        f"    {record(squad['wins'], squad['losses'])}  {pct(squad['win_rate'])}  "
                        f"({squad['games']} games)  " + ", ".join(squad["pokemon"])
                    )
            else:
                lines.append(
                    f"  No opposing squad of Pokemon above the usage floor was faced {min_meetings} times."
                )
    if not any_block:
        lines.append("No group cleared the sample floor, so there is no counterplay table yet.")


def render(summary: dict, top: int, min_games: int, min_players: int, min_meetings: int, min_usage: float) -> str:
    meta = summary["meta"]
    lines: list[str] = []
    lines.append(meta["format_name"])
    lines.append(f"format id: {meta['format_id']}")
    skipped = sum(meta["skipped"].values())
    lines.append(
        f"Parsed {meta['games_parsed_total']} completed games from the {meta['replays_requested']} newest public replays"
        f" ({skipped} skipped)."
    )
    if meta["games_excluded_other_rules"]:
        lines.append(
            f"Statistics use {meta['games_parsed']} games with the most common ruleset. "
            f"{meta['games_excluded_other_rules']} games with other rules were excluded."
        )
    if meta.get("upload_time_min_text") and meta.get("upload_time_max_text"):
        lines.append(
            f"Games used were uploaded from {meta['upload_time_min_text']} "
            f"through {meta['upload_time_max_text']}."
        )
        lines.append(
            f"Earliest replay: {meta['upload_time_min_replay']}. "
            f"Latest replay: {meta['upload_time_max_replay']}."
        )
    lines.append(
        f"{meta['unique_players']} distinct players, {meta['team_previews']} team previews, "
        f"{meta['best_of_three_games']} games marked as part of a best-of-3."
    )
    lines.append(
        f"Registered squad size: {mode_text(meta['preview_sizes'], 'squads')}. "
        f"Brought into the battle: {mode_text(meta['brought_sizes'], 'squads')}."
    )
    if meta["rules"]:
        lines.append("")
        lines.append("Rules used for every number below:")
        for rule in meta["rules"]:
            lines.append(f"  {rule}")
        lines.append(
            f"  This ruleset is {meta['rules_game_count']} of {meta['games_parsed_total']} parsed games."
        )
        for other in meta.get("other_rulesets") or []:
            parts = []
            if other["extra"]:
                parts.append("adds " + "; ".join(other["extra"]))
            if other["missing"]:
                parts.append("missing " + "; ".join(other["missing"]))
            detail = "; ".join(parts) if parts else "a different rule list"
            lines.append(f"  Excluded {other['games']} games ({detail}).")

    lines.append("")
    wrapped = textwrap.fill(
        " ".join(meta["notes"]),
        width=88,
        subsequent_indent="",
    )
    lines.append(wrapped)
    render_draft_pool(lines, summary, min_usage)

    pokemon = summary["pokemon"]
    show_tera = meta["tera_coverage"] >= 0.5
    usage_min = min_usage / 100.0
    usage_by_name = {row["name"]: row["usage"] for row in pokemon}
    usage_label = _usage_label(min_usage)
    usage_note = ""
    if usage_min > 0:
        usage_note = f" Pokemon under {usage_label} usage are left out."

    def allowed(names: list[str]) -> bool:
        return _meets_usage(names, usage_by_name, usage_min)

    featured = [row for row in pokemon if allowed([row["name"]])]
    headers = ["#", "Pokemon", "Players", "Games", "Usage", "W-L", "Win%"]
    right = {0, 2, 3, 4, 5, 6}
    if show_tera:
        headers.append("Top tera")
    section(lines, "Most registered Pokemon")
    lines.append(
        "Ranked by how many different players put the Pokemon on a squad, then by games." + usage_note
    )
    table_rows = []
    for index, row in enumerate(featured[:top], start=1):
        types = "/".join(row["types"]) if row["types"] else "-"
        cells = [
            str(index),
            row["name"],
            str(row["players"]),
            str(row["games"]),
            pct(row["usage"]),
            record(row["wins"], row["losses"]),
            pct(row["win_rate"]),
        ]
        if show_tera:
            cells.append(top_share(row["tera"], row["tera_known"]))
        cells.append(types)
        table_rows.append(cells)
    headers.append("Types")
    if table_rows:
        lines.extend(render_table(headers, table_rows, right))
    else:
        lines.append("No Pokemon cleared the usage floor.")

    qualified = [
        row
        for row in pokemon
        if (row["wins"] + row["losses"]) >= min_games
        and row["players"] >= min_players
        and allowed([row["name"]])
    ]
    qualified.sort(key=lambda row: (-row["wilson_lower"], -row["players"], row["name"]))
    section(lines, "Steadiest squad win rates")
    floor = f"Pokemon on at least {min_games} decided games and {min_players} players"
    if usage_min > 0:
        floor += f", with at least {usage_label} usage"
    lines.append(
        floor + ". "
        "Sorted by the lower bound of a 95% Wilson interval, so a short winning streak "
        "stays behind a larger sample."
    )
    if qualified:
        rows = []
        for index, row in enumerate(qualified[:top], start=1):
            rows.append(
                [
                    str(index),
                    row["name"],
                    str(row["players"]),
                    str(row["games"]),
                    pct(row["usage"]),
                    record(row["wins"], row["losses"]),
                    pct(row["win_rate"]),
                    pct(row["wilson_lower"]),
                ]
            )
        lines.extend(
            render_table(
                ["#", "Pokemon", "Players", "Games", "Usage", "W-L", "Win%", "Wilson low"],
                rows,
                {0, 2, 3, 4, 5, 6, 7},
            )
        )
    else:
        lines.append(
            "None of the Pokemon cleared those sample floors. "
            "Lower --min-games or --min-usage, or fetch more replays."
        )

    repeated = [
        row
        for row in summary["teams"]
        if (row["wins"] + row["losses"]) >= min_games and allowed(row["pokemon"])
    ]
    section(lines, "Squads that showed up more than once")
    lines.append(
        "A squad is the exact set of Pokemon registered at team preview, ignoring order. "
        f"Listed after {min_games} decided games."
        + usage_note
    )
    if repeated:
        rows = []
        for row in repeated[:top]:
            rows.append(
                [
                    str(row["players"]),
                    str(row["games"]),
                    record(row["wins"], row["losses"]),
                    pct(row["win_rate"]),
                    ", ".join(row["pokemon"]),
                ]
            )
        lines.extend(render_table(["Players", "Games", "W-L", "Win%", "Squad"], rows, {0, 1, 2, 3}))
    else:
        lines.append(
            "No exact squad of Pokemon above the usage floor has that many decided games. "
            "Draft pools barely overlap, so the Pokemon table is the useful board."
        )

    section(lines, "Pokemon that share a squad")
    lines.append(
        "Pairs are ranked by distinct players. Win% is how often that side won the game. "
        f"A pair needs {min_games} decided games."
        + usage_note
    )
    pair_rows = [
        row
        for row in summary["pairs"]
        if row["players"] >= 2 and (row["wins"] + row["losses"]) >= min_games and allowed(row["pokemon"])
    ][:top]
    if pair_rows:
        rows = []
        for row in pair_rows:
            rows.append(
                [
                    str(row["players"]),
                    str(row["games"]),
                    record(row["wins"], row["losses"]),
                    pct(row["win_rate"]),
                    " + ".join(row["pokemon"]),
                ]
            )
        lines.extend(render_table(["Players", "Games", "W-L", "Win%", "Pair"], rows, {0, 1, 2, 3}))
    else:
        lines.append("No pair cleared the usage and sample floors.")

    trio_rows = [
        row
        for row in summary["trios"]
        if row["players"] >= 3 and (row["wins"] + row["losses"]) >= min_games and allowed(row["pokemon"])
    ][: max(10, top // 2)]
    if trio_rows:
        section(lines, "Trios that share a squad")
        lines.append(
            f"Trios registered by at least three different players, on at least {min_games} decided games."
            + usage_note
        )
        rows = []
        for row in trio_rows:
            rows.append(
                [
                    str(row["players"]),
                    str(row["games"]),
                    record(row["wins"], row["losses"]),
                    pct(row["win_rate"]),
                    " + ".join(row["pokemon"]),
                ]
            )
        lines.extend(render_table(["Players", "Games", "W-L", "Win%", "Trio"], rows, {0, 1, 2, 3}))

    render_counterplay(lines, summary, top, min_games, min_players, min_meetings, min_usage)

    section(lines, "Revealed moves, items, and abilities")
    lines.append("Counted once per squad when any registered Pokemon revealed them during the game.")
    for title, key in (("Moves", "moves"), ("Items", "items"), ("Abilities", "abilities")):
        lines.append("")
        lines.append(title)
        entries = summary[key][:12]
        if not entries:
            lines.append("  none")
            continue
        rows = [[row["name"], str(row["teams"]), pct(row["share"])] for row in entries]
        lines.extend(render_table(["Name", "Squads", "Share"], rows, {1, 2}))

    set_count = min(12, top)
    section(lines, f"Sets on the {set_count} most registered Pokemon")
    lines.append(
        "Percents are the share of that Pokemon's squad appearances in which the log revealed the set detail."
        + usage_note
    )
    if show_tera:
        lines.append("Tera percents use team preview, so they cover the appearances where a Tera type was shown.")
    for row in featured[:set_count]:
        lines.append("")
        lines.append(
            f"{row['name']}  ({row['players']} players, {row['games']} games, {pct(row['win_rate'])} squad win rate)"
        )
        if show_tera and row["tera"]:
            tera_text = ", ".join(
                f"{entry['name']} {100 * entry['count'] / row['tera_known']:.0f}%"
                for entry in row["tera"][:4]
                if row["tera_known"]
            )
            lines.append(f"  Tera: {tera_text}")
        clicked = row["tera_clicked"]
        if clicked:
            clicks = sum(entry["count"] for entry in clicked)
            clicked_text = ", ".join(f"{entry['name']} {entry['count']}" for entry in clicked[:3])
            lines.append(f"  Terastallized in {clicks} of {row['games']} games: {clicked_text}")
        for label, entries in (("Moves", row["moves"]), ("Items", row["items"]), ("Abilities", row["abilities"])):
            if not entries or row["games"] <= 0:
                continue
            shown = ", ".join(f"{entry['name']} {100 * entry['count'] / row['games']:.0f}%" for entry in entries[:5])
            lines.append(f"  {label}: {shown}")
        if row["partners"]:
            partners = ", ".join(
                f"{entry['name']} ({entry['players']} {'player' if entry['players'] == 1 else 'players'})"
                for entry in row["partners"][:8]
                if allowed([entry["name"]])
            )
            if partners:
                lines.append(f"  Partners: {partners}")

    if any(row["speed_level_50"] for row in featured[:top]):
        section(lines, "Level 50 speed benchmarks")
        lines.append("31 IVs. neutral is 0 Speed EVs. plus and minus are 252 Speed EVs with a raising or lowering nature.")
        rows = []
        for row in featured[:top]:
            speed = row["speed_level_50"]
            if not speed:
                continue
            rows.append(
                [
                    row["name"],
                    str(row["base_speed"]),
                    str(speed["neutral_0ev"]),
                    str(speed["plus_252"]),
                    str(speed["minus_252"]),
                ]
            )
        lines.extend(render_table(["Pokemon", "Base", "Neutral", "Plus", "Minus"], rows, {1, 2, 3, 4}))

    if summary["types"]:
        section(lines, "Types present on a squad")
        lines.append("A dual-type Pokemon counts its squad toward both types.")
        rows = [[row["name"], str(row["teams"]), pct(row["share"])] for row in summary["types"]]
        lines.extend(render_table(["Type", "Squads", "Share"], rows, {1, 2}))

    lines.append("")
    return "\n".join(lines)


def collect(format_id: str, max_replays: int, workers: int, cache_dir: Path, refresh: bool) -> tuple[list[Game], Counter, int]:
    print(f"Searching public replays for {format_id}...", file=sys.stderr)
    rows = search_replays(format_id, max_replays)
    if not rows:
        known = ", ".join(KNOWN_FORMATS)
        raise SystemExit(
            f"No public replays found for {format_id}. "
            f"Format ids for 4v4 doubles draft: {known}."
        )
    print(f"Found {len(rows)} replays. Downloading logs...", file=sys.stderr)
    skipped: Counter = Counter()
    games: list[Game] = []
    progress = 0
    lock = threading.Lock()

    def load_one(row: dict) -> tuple[Game | None, str | None]:
        replay_id = row["id"]
        try:
            data = load_replay(replay_id, cache_dir, refresh)
        except (OSError, urllib.error.URLError, json.JSONDecodeError, UnicodeError, ValueError) as exc:
            return None, f"download: {exc}"
        formatid = data.get("formatid")
        if formatid and formatid != format_id:
            return None, "other-format"
        try:
            game = game_from_replay(replay_id, data)
        except (KeyError, TypeError, ValueError) as exc:
            return None, f"parse: {exc}"
        if game is None:
            return None, "incomplete"
        return game, None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(load_one, row) for row in rows]
        for future in as_completed(futures):
            game, reason = future.result()
            with lock:
                progress += 1
                if game is None:
                    label = (reason or "skipped").split(":", 1)[0]
                    skipped[label] += 1
                    if skipped[label] <= 3 and reason and reason.startswith(("download", "parse")):
                        print(f"Skipped a replay ({reason}).", file=sys.stderr)
                else:
                    games.append(game)
                if progress == len(rows) or progress % 25 == 0:
                    print(f"Loaded {progress}/{len(rows)} replays.", file=sys.stderr)

    games.sort(key=lambda game: game.uploadtime, reverse=True)
    return games, skipped, len(rows)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Show what people bring in public Pokemon Showdown 4v4 Doubles Draft games.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """\
            Formats
              gen94v4doublesdraft
                  [Gen 9] 4v4 Doubles Draft. Level 50, register 6 and bring 4,
                  item clause, Tera Type Preview.
              gen9champions4v4doublesdraft
                  [Gen 9 Champions] 4v4 Doubles Draft. Champions rules, including Megas.

            Examples
              python draft_format_report.py
              python draft_format_report.py --format gen9champions4v4doublesdraft
              python draft_format_report.py --max-replays 500 --json draft_report.json
            """
        ),
    )
    parser.add_argument(
        "--format",
        default="gen94v4doublesdraft",
        help="Pokemon Showdown format id (default: gen94v4doublesdraft)",
    )
    parser.add_argument(
        "--max-replays",
        type=int,
        default=300,
        help="How many of the newest public replays to read (default: 300)",
    )
    parser.add_argument("--top", type=int, default=25, help="How many rows to print in the main tables (default: 25)")
    parser.add_argument(
        "--min-games",
        type=int,
        default=8,
        help="Minimum decided games for the steadiest-win-rate table (default: 8)",
    )
    parser.add_argument(
        "--min-players",
        type=int,
        default=4,
        help="Minimum distinct players for the steadiest-win-rate table (default: 4)",
    )
    parser.add_argument(
        "--min-meetings",
        type=int,
        default=8,
        help=(
            "Minimum games in a matchup before its win rate is shown. "
            "Applies to opposing Pokemon and opposing squads (default: 8)."
        ),
    )
    parser.add_argument(
        "--min-usage",
        type=float,
        default=1,
        help=(
            "Minimum usage percent for the registered, steadiest, pair, trio, squad, set, and counterplay tables. "
            "A group or matchup is left out when any Pokemon in it is under this share of team previews. "
            "The legal draft ceiling and player sheets still list everything (default: 1). Use 0 to turn the floor off."
        ),
    )
    parser.add_argument("--workers", type=int, default=6, help="Parallel replay downloads (default: 6)")
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=SCRIPT_DIR / "cache",
        help="Where to cache replay logs and the Pokedex (default: ./cache)",
    )
    parser.add_argument("--refresh", action="store_true", help="Ignore cached replays and download them again")
    parser.add_argument("--json", type=Path, help="Also write the full summary, including every parsed game, as JSON")
    args = parser.parse_args(argv)
    if args.max_replays < 1:
        parser.error("--max-replays must be at least 1")
    if args.top < 1:
        parser.error("--top must be at least 1")
    if args.min_games < 1 or args.min_players < 1 or args.min_meetings < 1:
        parser.error("--min-games, --min-players, and --min-meetings must be at least 1")
    if args.min_usage < 0:
        parser.error("--min-usage must be 0 or higher")
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = parse_args(sys.argv[1:] if argv is None else argv)
    cache_dir = args.cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    try:
        games, skipped, requested = collect(
            args.format,
            args.max_replays,
            args.workers,
            cache_dir,
            args.refresh,
        )
    except urllib.error.URLError as exc:
        print(f"Could not reach Pokemon Showdown: {exc}", file=sys.stderr)
        return 1
    if not games:
        print("Reached Pokemon Showdown, and none of the replays contained a finished battle.", file=sys.stderr)
        return 1
    dex = load_pokedex(cache_dir, args.refresh)
    summary = build_summary(
        args.format,
        games,
        dex,
        requested,
        skipped,
        args.min_games,
        args.min_players,
        args.min_meetings,
    )
    print(render(summary, args.top, args.min_games, args.min_players, args.min_meetings, args.min_usage))
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Wrote {args.json}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
