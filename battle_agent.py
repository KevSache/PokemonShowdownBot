#!/usr/bin/env python3
"""Battle decisions for the VGC doubles draft tournament.

The platform asks for two structured choices after the draft:

- Team Preview: bring 4 of the 6 drafted Pokemon and lead with 2 of those 4.
- Each doubles turn: one action for slot 0 and one for slot 1.

``battle_action`` turns a ``get_game_state`` payload into the arguments for
``play_action``. It does not connect to the server. The draft pick, the Team
Preview lineup, and each doubles turn are chosen here. The decision is
ordinary Python, so it returns well inside the draft and battle clocks.

Targets follow the platform legend. ``1`` and ``2`` are the opponent's board
positions, ``-1`` and ``-2`` are our positions, and ``0`` means the move needs
no target.

The ranking itself is described in ``BATTLE_DECISIONS.md``. A species listed in
``draft_pool.csv`` uses that card's ability, item, and moves. Types and base
stats come from ``cache/pokedex.json`` when the live Pokémon omits them.
``set_dataset.json`` fills a species the draft pool does not list.
"""

from __future__ import annotations

import csv
import json
import os
import sys
from itertools import combinations, product
from pathlib import Path

# Attack type -> defending type -> multiplier. Missing pairs are 1.
TYPE_CHART: dict[str, dict[str, float]] = {
    "normal": {"rock": 0.5, "ghost": 0, "steel": 0.5},
    "fire": {"fire": 0.5, "water": 0.5, "grass": 2, "ice": 2, "bug": 2, "rock": 0.5, "dragon": 0.5, "steel": 2},
    "water": {"fire": 2, "water": 0.5, "grass": 0.5, "ground": 2, "rock": 2, "dragon": 0.5},
    "electric": {"water": 2, "grass": 0.5, "electric": 0.5, "ground": 0, "flying": 2, "dragon": 0.5, "steel": 0.5},
    "grass": {"fire": 0.5, "water": 2, "grass": 0.5, "poison": 0.5, "ground": 2, "flying": 0.5, "bug": 0.5, "rock": 2, "dragon": 0.5, "steel": 0.5},
    "ice": {"fire": 0.5, "water": 0.5, "grass": 2, "ice": 0.5, "ground": 2, "flying": 2, "dragon": 2, "steel": 0.5},
    "fighting": {"normal": 2, "ice": 2, "poison": 0.5, "flying": 0.5, "psychic": 0.5, "bug": 0.5, "rock": 2, "ghost": 0, "dark": 2, "steel": 2, "fairy": 0.5},
    "poison": {"grass": 2, "poison": 0.5, "ground": 0.5, "rock": 0.5, "ghost": 0.5, "steel": 0, "fairy": 2},
    "ground": {"fire": 2, "electric": 2, "grass": 0.5, "poison": 2, "fighting": 2, "flying": 0, "bug": 0.5, "rock": 2, "steel": 2},
    "flying": {"electric": 0.5, "grass": 2, "fighting": 2, "bug": 2, "rock": 0.5, "steel": 0.5},
    "psychic": {"fighting": 2, "poison": 2, "psychic": 0.5, "dark": 0, "steel": 0.5},
    "bug": {"fire": 0.5, "grass": 2, "fighting": 0.5, "poison": 0.5, "flying": 0.5, "psychic": 2, "ghost": 0.5, "dark": 2, "steel": 0.5, "fairy": 0.5},
    "rock": {"fire": 2, "ice": 2, "fighting": 0.5, "ground": 0.5, "flying": 2, "bug": 2, "steel": 0.5},
    "ghost": {"normal": 0, "psychic": 2, "ghost": 2, "dark": 0.5},
    "dragon": {"dragon": 2, "steel": 0.5, "fairy": 0},
    "dark": {"fighting": 0.5, "psychic": 2, "ghost": 2, "dark": 0.5, "fairy": 0.5},
    "steel": {"fire": 0.5, "water": 0.5, "electric": 0.5, "ice": 2, "rock": 2, "steel": 0.5, "fairy": 2},
    "fairy": {"fire": 0.5, "fighting": 2, "poison": 0.5, "dragon": 2, "dark": 2, "steel": 0.5},
}

STAT_ALIASES = {
    "hp": ("hp",),
    "atk": ("atk", "attack"),
    "def": ("def", "defense"),
    "spa": ("spa", "spatk", "specialattack"),
    "spd": ("spd", "spdef", "specialdefense"),
    "spe": ("spe", "speed"),
}

# (raised stat, lowered stat). Neutral natures are omitted.
NATURES = {
    "adamant": ("atk", "spa"),
    "modest": ("spa", "atk"),
    "jolly": ("spe", "spa"),
    "timid": ("spe", "atk"),
    "bold": ("def", "atk"),
    "calm": ("spd", "atk"),
    "impish": ("def", "spa"),
    "careful": ("spd", "spa"),
    "brave": ("atk", "spe"),
    "quiet": ("spa", "spe"),
    "relaxed": ("def", "spe"),
    "sassy": ("spd", "spe"),
    "lonely": ("atk", "def"),
    "naughty": ("atk", "spd"),
    "mild": ("spa", "def"),
    "rash": ("spa", "spd"),
    "lax": ("def", "spd"),
    "naive": ("spe", "spd"),
    "hasty": ("spe", "def"),
    "gentle": ("spd", "def"),
}

PROTECT = {"protect", "detect", "spikyshield", "banefulbunker", "kingsshield", "silktrap", "burningbulwark", "obstruct"}
SPEED_CONTROL = {"tailwind", "trickroom", "thunderwave", "scaryface", "cottonspore", "stringshot", "glare"}
REDIRECT = {"followme", "ragepowder"}
HELPING = {"helpinghand", "coaching"}
# These moves fail, or do nothing useful, unless another of our Pokémon is on the field.
NEEDS_ALLY = HELPING | {"followme", "ragepowder", "afteryou", "allyswitch", "aromaticmist", "holdhands", "decorate"}
ALLY_BENEFIT = HELPING | {"pollenpuff", "healpulse", "lifedew", "junglehealing"}
# Spread moves that also hit the ally. Most other target-0 attacks hit only the two foes.
ALLY_HIT_SPREAD = {
    "earthquake", "magnitude", "bulldoze", "surf", "discharge", "sludgewave",
    "lavaplume", "boomburst", "explosion", "selfdestruct", "paraboliccharge", "clangingscales",
}
# Spread moves that hit both opposing Pokémon. A single-target move is aimed at
# one of them; these reach this slot whenever the foe acts.
SPREAD_HITS_BOTH = ALLY_HIT_SPREAD | {
    "rockslide", "dazzlinggleam", "muddywater", "heatwave", "eruption", "snarl",
    "icywind", "electroweb", "bleakwindstorm", "makeitrain", "hypervoice", "swift",
    "razorleaf", "originpulse", "precipiceblades", "expandingforce", "waterspout",
    "strugglebug", "brutalswing", "breakingswipe", "glaciallance", "astralbarrage",
}
SETUP = {"swordsdance", "nastyplot", "calmmind", "quiverdance", "dragondance", "shellsmash", "irondefense", "amnesia"}
TYPE_ITEMS = {
    "charcoal": "fire", "mysticwater": "water", "miracleseed": "grass", "magnet": "electric",
    "nevermeltice": "ice", "blackbelt": "fighting", "poisonbarb": "poison", "softsand": "ground",
    "sharpbeak": "flying", "twistedspoon": "psychic", "silverpowder": "bug", "hardstone": "rock",
    "spelltag": "ghost", "dragonfang": "dragon", "blackglasses": "dark", "metalcoat": "steel",
    "silkscarf": "normal", "fairyfeather": "fairy",
}
# Abilities that make the defender immune to that attacking type.
TYPE_IMMUNE = {
    "ground": {"levitate", "eartheater"},
    "water": {"waterabsorb", "stormdrain", "dryskin"},
    "electric": {"voltabsorb", "lightningrod", "motordrive"},
    "fire": {"flashfire", "wellbakedbody"},
    "grass": {"sapsipper"},
}


def fold_species(value: object) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


_DATASET: dict | None = None
_DATASET_LOADED = False


def use_dataset(data: dict | None) -> None:
    """Use this replay prior instead of ``set_dataset.json``. None turns it off."""
    global _DATASET, _DATASET_LOADED
    _DATASET = data
    _DATASET_LOADED = True


def _dataset() -> dict:
    global _DATASET, _DATASET_LOADED
    if not _DATASET_LOADED:
        _DATASET_LOADED = True
        path = Path(__file__).with_name("set_dataset.json")
        if path.exists():
            _DATASET = json.loads(path.read_text(encoding="utf-8"))
        else:
            _DATASET = None
    return _DATASET or {}


def _species_prior(mon: dict | None) -> dict | None:
    if not mon:
        return None
    key = fold_species(mon.get("species") or mon.get("name"))
    found = (_dataset().get("species") or {}).get(key)
    return found if isinstance(found, dict) else None


_MOVES: dict | None = None
_MOVES_LOADED = False
# Weight-based moves have no fixed power in the move table. 80 is a mid hit.
_WEIGHT_MOVES = {"lowkick": 80, "grassknot": 80}


def _showdown_moves() -> dict:
    global _MOVES, _MOVES_LOADED
    if not _MOVES_LOADED:
        _MOVES_LOADED = True
        path = Path(__file__).resolve().parent / "cache" / "moves.json"
        if path.exists():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            _MOVES = loaded if isinstance(loaded, dict) else None
        else:
            _MOVES = None
    return _MOVES or {}


def _catalog_move(name: object) -> dict | None:
    """Type, power, category, and accuracy for a move name or id."""
    key = fold_species(name)
    found = (_dataset().get("moves") or {}).get(key)
    if isinstance(found, dict):
        return dict(found)
    entry = _showdown_moves().get(key)
    if not isinstance(entry, dict):
        return None
    accuracy = entry.get("accuracy")
    if accuracy is True or accuracy is None:
        accuracy = 1.0
    else:
        accuracy = float(accuracy)
        if accuracy > 1:
            accuracy /= 100.0
    power = entry.get("basePower") or 0
    category = str(entry.get("category") or "").lower()
    if not power and category in {"physical", "special"}:
        power = _WEIGHT_MOVES.get(key, 0)
    return {
        "name": entry.get("name") or str(name),
        "id": key,
        "type": str(entry.get("type") or "").lower(),
        "category": category,
        "base_power": float(power or 0),
        "priority": int(entry.get("priority") or 0),
        "accuracy": max(0.0, min(1.0, float(accuracy))),
        "target": str(entry.get("target") or ""),
    }


_KNOWN_SETS: dict | None = None
_KNOWN_LOADED = False
_KNOWN_FROM_FILE = False
_KNOWN_MTIME: float | None = None
# These moves deal half the target's remaining HP. The move table lists them at 0 power.
PERCENT_HP_MOVES = {"ruination", "naturesmadness", "superfang"}
# Priority moves aimed at this side fail while one of these abilities is active.
PRIORITY_BLOCK = {"armortail", "queenlymajesty", "dazzling"}


def use_known_sets(data: dict | None) -> None:
    """Use these draft-pool cards instead of ``draft_pool.csv``. None turns them off."""
    global _KNOWN_SETS, _KNOWN_LOADED, _KNOWN_FROM_FILE
    _KNOWN_SETS = data
    _KNOWN_LOADED = True
    _KNOWN_FROM_FILE = False


def _known_sets() -> dict:
    """Draft-pool cards. A newer ``draft_pool.csv`` is picked up on the next decision."""
    global _KNOWN_SETS, _KNOWN_LOADED, _KNOWN_FROM_FILE, _KNOWN_MTIME
    if _KNOWN_LOADED and not _KNOWN_FROM_FILE:
        return _KNOWN_SETS or {}
    path = Path(__file__).with_name("draft_pool.csv")
    mtime = path.stat().st_mtime if path.exists() else None
    if _KNOWN_FROM_FILE and _KNOWN_MTIME == mtime:
        return _KNOWN_SETS or {}
    _KNOWN_LOADED = True
    _KNOWN_FROM_FILE = True
    _KNOWN_MTIME = mtime
    _KNOWN_SETS = _read_pool_cards(path) if path.exists() else None
    return _KNOWN_SETS or {}


def _read_pool_cards(path: Path) -> dict:
    cards: dict[str, dict] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            species = str(row.get("species") or "").strip()
            key = fold_species(species)
            if not key:
                continue
            item = str(row.get("items") or "").split("|")[0].strip()
            ability = str(row.get("abilities") or "").split("|")[0].strip()
            moveset = str(row.get("movesets") or "").split("|")[0]
            moves = [part.strip() for part in moveset.split("/") if part.strip()]
            cards[key] = {"species": species, "item": item, "ability": ability, "moves": moves}
    return cards


def _known_card(mon: dict | None) -> dict | None:
    if not mon:
        return None
    key = fold_species(mon.get("species") or mon.get("name") or mon.get("id"))
    found = _known_sets().get(key)
    return found if isinstance(found, dict) else None


def _listed_moves(raw: object) -> list[dict]:
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list) or not raw:
        return []
    found = []
    seen: set[str] = set()
    for entry in raw:
        if isinstance(entry, str):
            name = entry
        elif isinstance(entry, dict):
            name = entry.get("id") or entry.get("name") or entry.get("move") or ""
        else:
            name = ""
        record = _catalog_move(name)
        key = fold_species((record or {}).get("id") or (record or {}).get("name") or name)
        if not record or (float(record.get("base_power") or 0) <= 0 and key not in PERCENT_HP_MOVES):
            continue
        if key in seen:
            continue
        seen.add(key)
        found.append(record)
    return found


def moves_for(mon: dict | None) -> list[dict]:
    """Damaging moves to assume for this Pokemon.

    The draft-pool card is the set. A damaging move revealed on the live
    Pokémon is added when it is not already on that card. A species the pool
    does not list keeps a prior move only when it showed up in at least 12%
    of the games where this species revealed a move.
    """
    if not mon:
        return []
    live = _listed_moves(mon.get("moves") or mon.get("known_moves") or [])
    card = _known_card(mon)
    card_moves = _listed_moves((card or {}).get("moves") or [])
    if card_moves:
        seen = {fold_species(row.get("id") or row.get("name")) for row in card_moves}
        extra = [row for row in live if fold_species(row.get("id") or row.get("name")) not in seen]
        return card_moves + extra
    if live or mon.get("moves") or mon.get("known_moves"):
        return live
    rows = []
    for row in (_species_prior(mon) or {}).get("moves") or []:
        if row.get("share", 0) < 0.12 or row.get("base_power", 0) <= 0:
            continue
        rows.append(row)
        if len(rows) == 4:
            break
    return rows


def ability_of(mon: dict | None) -> str:
    if not mon:
        return ""
    revealed = _named_id(mon.get("ability"))
    if revealed:
        return revealed
    card = _known_card(mon)
    if card and card.get("ability"):
        return fold_species(card["ability"])
    abilities = (_species_prior(mon) or {}).get("abilities") or []
    if abilities and abilities[0].get("share", 0) >= 0.25:
        return str(abilities[0].get("id") or fold_species(abilities[0].get("name")))
    return ""


def _named_id(value: object) -> str:
    if isinstance(value, dict):
        return fold_species(value.get("id") or value.get("name"))
    return fold_species(value)


def item_of(mon: dict | None) -> str:
    if not mon:
        return ""
    if mon.get("item"):
        return fold_species(mon["item"])
    card = _known_card(mon)
    if card and card.get("item"):
        return fold_species(card["item"])
    items = (_species_prior(mon) or {}).get("items") or []
    if items and items[0].get("share", 0) >= 0.2:
        return str(items[0].get("id") or fold_species(items[0].get("name")))
    return ""


def _offense_item_multiplier(item: str, move_type: str, category: str, effect: float, attack_stat: str = "atk") -> float:
    if item == "lifeorb":
        return 1.3
    if item == "choiceband" and attack_stat == "atk":
        return 1.5
    if item == "choicespecs" and attack_stat == "spa":
        return 1.5
    if item == "expertbelt" and effect > 1:
        return 1.2
    if TYPE_ITEMS.get(item) == move_type:
        return 1.2
    return 1.0


def _defense_item_multiplier(item: str, category: str) -> float:
    if item == "eviolite":
        return 1.5
    if item == "assaultvest" and category == "special":
        return 1.5
    return 1.0


_POKEDEX: dict | None = None
_POKEDEX_LOADED = False


def _pokedex() -> dict:
    global _POKEDEX, _POKEDEX_LOADED
    if not _POKEDEX_LOADED:
        _POKEDEX_LOADED = True
        path = Path(__file__).resolve().parent / "cache" / "pokedex.json"
        if path.exists():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            _POKEDEX = loaded if isinstance(loaded, dict) else None
        else:
            _POKEDEX = None
    return _POKEDEX or {}


def species_types(species: object) -> list[str]:
    """Types of a species from the Showdown Pokedex. The species id is enough."""
    entry = _pokedex().get(fold_species(species))
    if not isinstance(entry, dict):
        return []
    return _type_names(entry.get("types"))


def mon_types(mon: dict | None) -> list[str]:
    if not mon:
        return []
    listed = _type_names(mon.get("types") if mon.get("types") is not None else mon.get("type"))
    if listed:
        return listed
    return species_types(mon.get("species") or mon.get("name") or mon.get("id"))


def with_known_set(mon: dict | None) -> dict | None:
    """Copy a Pokémon and fill the ability, item, moves, types, and base stats it omitted.

    The draft-pool card supplies the set. The Pokédex supplies types and base
    stats. A value already on the Pokémon is left as it is.
    """
    if not isinstance(mon, dict):
        return mon
    filled = dict(mon)
    card = _known_card(filled)
    if card:
        if not _named_id(filled.get("ability")) and card.get("ability"):
            filled["ability"] = card["ability"]
        if not filled.get("item") and card.get("item"):
            filled["item"] = card["item"]
        if not (filled.get("moves") or filled.get("known_moves")) and card.get("moves"):
            filled["moves"] = list(card["moves"])
    if not _type_names(filled.get("types") if filled.get("types") is not None else filled.get("type")):
        types = species_types(filled.get("species") or filled.get("name") or filled.get("id"))
        if types:
            filled["types"] = types
    if not (filled.get("base_stats") or filled.get("baseStats")):
        entry = _pokedex().get(fold_species(filled.get("species") or filled.get("name") or filled.get("id")))
        stats = entry.get("baseStats") if isinstance(entry, dict) else None
        if isinstance(stats, dict) and stats:
            filled["base_stats"] = {
                str(key).lower(): int(value)
                for key, value in stats.items()
                if isinstance(value, (int, float))
            }
    return filled


def _type_names(raw: object) -> list[str]:
    if isinstance(raw, str):
        raw = [part for part in raw.replace("/", " ").replace(",", " ").split() if part]
    if not isinstance(raw, list):
        return []
    return [str(typing).strip().lower() for typing in raw if str(typing).strip()]


def effectiveness(attack_type: str, defender_types: list[str]) -> float:
    if not attack_type:
        return 1.0
    chart = TYPE_CHART.get(attack_type, {})
    multiplier = 1.0
    for defending in defender_types or ["normal"]:
        multiplier *= chart.get(defending, 1.0)
    return multiplier


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(float(text))
        except ValueError:
            return None
    return None


def _lookup_number(payload: dict | None, names: tuple[str, ...]) -> int | None:
    if not isinstance(payload, dict):
        return None
    folded = {str(key).lower().replace("_", ""): value for key, value in payload.items()}
    for name in names:
        if name in payload:
            parsed = _as_int(payload[name])
            if parsed is not None:
                return parsed
        if name in folded:
            parsed = _as_int(folded[name])
            if parsed is not None:
                return parsed
    return None


def base_stat(mon: dict, stat: str) -> int:
    value = _lookup_number(mon.get("base_stats") or mon.get("baseStats"), STAT_ALIASES[stat])
    if value is not None:
        return value
    entry = _pokedex().get(fold_species(mon.get("species") or mon.get("name") or mon.get("id")))
    if isinstance(entry, dict):
        value = _lookup_number(entry.get("baseStats") or entry.get("base_stats"), STAT_ALIASES[stat])
        if value is not None:
            return value
    return 80


def ev_of(mon: dict, stat: str) -> int:
    value = _lookup_number(mon.get("evs"), STAT_ALIASES[stat])
    return value if value is not None else 0


def level_50_stat(base: int, ev: int = 0, nature: str | None = None) -> int:
    inner = (2 * base + 31 + ev // 4) * 50 // 100 + 5
    if nature == "plus":
        return inner * 11 // 10
    if nature == "minus":
        return inner * 9 // 10
    return inner


def boost_stage(mon: dict, stat: str) -> int:
    boosts = mon.get("boosts") or {}
    value = _lookup_number(boosts, STAT_ALIASES[stat])
    return max(-6, min(6, value or 0))


def stage_multiplier(stage: int) -> float:
    if stage >= 0:
        return (2 + stage) / 2
    return 2 / (2 - stage)


def _plain_stat(mon: dict, stat: str) -> float:
    raised, lowered = NATURES.get(str(mon.get("nature") or "").lower(), (None, None))
    nature = "plus" if raised == stat else "minus" if lowered == stat else None
    raw = level_50_stat(base_stat(mon, stat), ev_of(mon, stat), nature)
    return raw * stage_multiplier(boost_stage(mon, stat))


def _paradox_stat(mon: dict | None) -> str:
    """Stat boosted by Booster Energy on a Protosynthesis or Quark Drive Pokémon.

    The card holds the item, so the boost is treated as active. Ties follow
    Attack, Defense, Special Attack, Special Defense, Speed.
    """
    if not mon or item_of(mon) != "boosterenergy" or ability_of(mon) not in {"protosynthesis", "quarkdrive"}:
        return ""
    best = ""
    best_value = -1.0
    for stat in ("atk", "def", "spa", "spd", "spe"):
        value = _plain_stat(mon, stat)
        if value > best_value:
            best_value = value
            best = stat
    return best


def battle_stat(mon: dict | None, stat: str) -> float:
    if not mon:
        return float(level_50_stat(80))
    value = _plain_stat(mon, stat)
    if _paradox_stat(mon) == stat:
        value *= 1.5 if stat == "spe" else 1.3
    return value


def hp_fraction(mon: dict | None) -> float:
    if not mon:
        return 0.0
    if mon.get("fainted") or mon.get("current_hp") == 0 or mon.get("current_hp_fraction") == 0:
        return 0.0
    if mon.get("current_hp_fraction") is not None:
        return max(0.0, min(1.0, float(mon["current_hp_fraction"])))
    current, maximum = mon.get("current_hp"), mon.get("max_hp")
    if isinstance(current, (int, float)) and isinstance(maximum, (int, float)) and maximum:
        return max(0.0, min(1.0, float(current) / float(maximum)))
    return 1.0


def hp_remaining(mon: dict | None) -> float:
    if not mon:
        return 1.0
    if isinstance(mon.get("current_hp"), (int, float)):
        return max(1.0, float(mon["current_hp"]))
    if isinstance(mon.get("max_hp"), (int, float)):
        return max(1.0, hp_fraction(mon) * float(mon["max_hp"]))
    base = base_stat(mon, "hp")
    estimated = (2 * base + 31) * 50 // 100 + 60
    return max(1.0, hp_fraction(mon) * estimated)


def is_fainted(mon: dict | None) -> bool:
    if not mon:
        return True
    if mon.get("fainted"):
        return True
    return hp_fraction(mon) <= 0


def blob(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.lower()
    return json.dumps(value).lower()


def weather_multiplier(move_type: str, weather: object) -> float:
    text = blob(weather)
    sun = "sun" in text or "sunnyday" in text
    rain = "rain" in text
    if sun and move_type == "fire":
        return 1.5
    if sun and move_type == "water":
        return 0.5
    if rain and move_type == "water":
        return 1.5
    if rain and move_type == "fire":
        return 0.5
    return 1.0


def screen_multiplier(category: str, side_conditions: object) -> float:
    text = blob(side_conditions).replace(" ", "")
    if "auroraveil" in text:
        return 2 / 3
    if category == "physical" and "reflect" in text:
        return 2 / 3
    if category == "special" and "lightscreen" in text:
        return 2 / 3
    return 1.0


def side_has(conditions: object, name: str) -> bool:
    return name in blob(conditions).replace(" ", "").replace("_", "")


def speed(mon: dict | None, tailwind: bool) -> float:
    value = battle_stat(mon, "spe")
    if item_of(mon) == "choicescarf":
        value *= 1.5
    return value * 2 if tailwind else value


def offense_against(mon: dict, foe: dict) -> float:
    moves = moves_for(mon)
    if moves:
        return max(effectiveness(str(move.get("type") or ""), mon_types(foe)) for move in moves)
    types = mon_types(mon)
    if not types:
        return 1.0
    return max(effectiveness(attacking, mon_types(foe)) for attacking in types)


def defense_against(mon: dict, foe: dict) -> float:
    moves = moves_for(foe)
    if moves:
        hit = max(effectiveness(str(move.get("type") or ""), mon_types(mon)) for move in moves)
        if hit == 0:
            return 2.0
        return 1.0 / hit
    incoming = mon_types(foe) or ["normal"]
    hit = max(effectiveness(attacking, mon_types(mon)) for attacking in incoming)
    if hit == 0:
        return 2.0
    return 1.0 / hit


def average_matchup(mon: dict, foes: list[dict], kind: str) -> float:
    live = [foe for foe in foes if not is_fainted(foe)]
    if not live:
        return 1.0
    score = offense_against if kind == "offense" else defense_against
    return sum(score(mon, foe) for foe in live) / len(live)


def _index_mons(entries: object) -> dict[str, dict]:
    found: dict[str, dict] = {}
    if isinstance(entries, dict):
        entries = list(entries.values())
    if not isinstance(entries, list):
        return found
    for entry in entries:
        if isinstance(entry, str):
            found.setdefault(fold_species(entry), {"species": entry})
        elif isinstance(entry, dict):
            species = entry.get("species") or entry.get("name") or ""
            found[fold_species(species)] = entry
    return found


def _species_list(template: dict, observation: dict) -> list[str]:
    roster = template.get("roster")
    if isinstance(roster, list) and roster:
        names = []
        for entry in roster:
            if isinstance(entry, str):
                names.append(entry)
            elif isinstance(entry, dict) and (entry.get("species") or entry.get("name")):
                names.append(entry.get("species") or entry.get("name"))
        if names:
            return names
    return [
        str(mon.get("species") or mon.get("name"))
        for mon in (observation.get("your_roster") or [])
        if isinstance(mon, dict) and (mon.get("species") or mon.get("name"))
    ]


def choose_lineup(observation: dict, template: dict | None = None) -> dict:
    """Pick 4 Pokemon to bring and 2 of them to lead.

    The four are scored on how their types hit the opposing roster and how
    well they take a hit back. The two leads are the pair with the best of
    those matchups, with a smaller push toward higher Speed. A pair that has
    shared a squad in at least 80 recorded games is led ahead of a merely
    better type matchup.
    """
    template = template or {}
    observation = observation or {}
    species_ids = _species_list(template, observation)
    details = _index_mons(observation.get("your_roster"))
    for key, mon in _index_mons(template.get("roster")).items():
        current = details.get(key)
        if current is None or not mon_types(current):
            details[key] = {**mon, **(current or {})}
    mons = []
    for species in species_ids:
        mon = dict(details.get(fold_species(species)) or {})
        mon["species"] = species
        mons.append(with_known_set(mon))
    foes = []
    for entry in observation.get("opponent_roster") or []:
        if isinstance(entry, str):
            foes.append(with_known_set({"species": entry}))
        elif isinstance(entry, dict):
            foes.append(with_known_set(entry))

    if len(mons) < 2:
        names = [mon["species"] for mon in mons]
        return {"type": "select_lineup", "bring": names, "leads": names[:2]}

    best: tuple[float, tuple[int, ...], tuple[dict, ...], tuple[dict, ...]] | None = None
    group_size = min(4, len(mons))
    lead_size = min(2, group_size)
    for indexes in combinations(range(len(mons)), group_size):
        group = tuple(mons[index] for index in indexes)
        for lead_indexes in combinations(indexes, lead_size):
            leads = tuple(mons[index] for index in lead_indexes)
            score = _lineup_score(group, leads, foes)
            rank = lead_indexes + indexes
            if best is None or score > best[0] or (score == best[0] and rank < best[1]):
                best = (score, rank, group, leads)
    assert best is not None
    _, _, group, leads = best
    lead_names = {id(mon) for mon in leads}
    bring = [mon["species"] for mon in leads] + [mon["species"] for mon in group if id(mon) not in lead_names]
    lead_ids = [mon["species"] for mon in leads]
    _announce_preview([mon["species"] for mon in mons], [foe.get("species") or foe.get("name") or "" for foe in foes], bring, lead_ids)
    return {"type": "select_lineup", "bring": bring, "leads": lead_ids}


def _lineup_score(group: tuple[dict, ...], leads: tuple[dict, ...], foes: list[dict]) -> float:
    score = 0.0
    seen_types: dict[str, int] = {}
    for mon in group:
        score += 0.55 * average_matchup(mon, foes, "offense")
        score += 0.35 * average_matchup(mon, foes, "defense")
        score += 0.1 * (battle_stat(mon, "spe") / 200)
        for typing in mon_types(mon):
            seen_types[typing] = seen_types.get(typing, 0) + 1
    score -= 0.08 * sum(max(0, count - 2) for count in seen_types.values())
    for mon in leads:
        score += average_matchup(mon, foes, "offense")
        score += 0.25 * average_matchup(mon, foes, "defense")
        score += 0.1 * (battle_stat(mon, "spe") / 200)
    if foes:
        # Damage dealt and taken, not only the type chart. A 2x typing that
        # does not actually threaten the foe, or a four that all drop to the
        # same attack, loses to a bring that trades hits.
        for mon in group:
            score += 0.12 * _mean_board(mon, foes)
        for foe in foes:
            crushed = sum(1 for mon in group if _best_hit_fraction(foe, mon) >= 1.0)
            score -= 0.5 * max(0, crushed - 2)
        if len(leads) == 2:
            score += 0.1 * _duo_margin(leads[0], leads[1], foes)
    if len(leads) == 2:
        games = _pair_games(
            str(leads[0].get("species") or ""),
            str(leads[1].get("species") or ""),
        )
        if games >= SYNERGY_GAMES:
            score += games / 10.0
    return score


def usage_score(games: int, win_rate: float | None) -> float:
    """Rank a species or a pair by sample size and win rate.

    ``games / (1 - (win_rate - 0.1))``. A 10% win rate leaves the denominator
    at 1, so the score is just the number of games. A perfect record uses 0.1.
    The denominator is clamped so a bad value cannot divide by zero.
    """
    if games <= 0 or win_rate is None:
        return 0.0
    rate = max(0.0, min(1.0, float(win_rate)))
    return games / max(0.05, 1.0 - (rate - 0.1))


_DRAFT_PRIOR: dict | None = None
_DRAFT_PRIOR_LOADED = False


def use_draft_prior(data: dict | None) -> None:
    """Use this pair table instead of ``draft_prior.json``. None turns it off."""
    global _DRAFT_PRIOR, _DRAFT_PRIOR_LOADED
    _DRAFT_PRIOR = data
    _DRAFT_PRIOR_LOADED = True


def _draft_prior() -> dict:
    global _DRAFT_PRIOR, _DRAFT_PRIOR_LOADED
    if not _DRAFT_PRIOR_LOADED:
        _DRAFT_PRIOR_LOADED = True
        path = Path(__file__).with_name("draft_prior.json")
        if path.exists():
            _DRAFT_PRIOR = json.loads(path.read_text(encoding="utf-8"))
        else:
            _DRAFT_PRIOR = None
    return _DRAFT_PRIOR or {}


def _prior_row(table: str, key: str) -> dict | None:
    found = (_draft_prior().get(table) or {}).get(key)
    return found if isinstance(found, dict) else None


def _pair_key(left: str, right: str) -> str:
    return "|".join(sorted((fold_species(left), fold_species(right))))


_POOL_LOG: Path | None = Path(__file__).with_name("draft_pool.csv")


def use_draft_pool_log(path: str | Path | None) -> None:
    """Write the draft-pool tally to this CSV. None turns recording off."""
    global _POOL_LOG
    _POOL_LOG = None if path is None else Path(path)


def record_draft_pool(state: dict) -> None:
    """Count each Pokémon in this match's draft pool once.

    The pool is the cards still available plus every card already taken.
    A later pick in the same match updates a card's item, ability, or moves
    without counting it again. Both seats of one match share the file, so a
    self-play game still counts each Pokémon once.
    """
    if _POOL_LOG is None:
        return
    session_id = str(state.get("session_id") or "").strip()
    observed = _observed_cards(state)
    if not session_id or not observed:
        return
    try:
        _update_pool_log(_POOL_LOG, session_id, observed)
    except OSError as exc:
        sys.stdout.write(f"[draft pool] could not update {_POOL_LOG}: {exc}\n")
        sys.stdout.flush()


def _observed_cards(state: dict) -> dict[str, dict]:
    observation = state.get("observation") or {}
    blobs: list[object] = []
    blobs.extend(observation.get("available_cards") or [])
    rosters = observation.get("rosters") or {}
    if isinstance(rosters, dict):
        for roster in rosters.values():
            if isinstance(roster, list):
                blobs.extend(roster)
    blobs.extend(observation.get("picks") or [])
    found: dict[str, dict] = {}
    for blob in blobs:
        card = _card_record(blob)
        if card is None:
            continue
        key = card["card_id"] or fold_species(card["species"])
        current = found.get(key)
        found[key] = card if current is None else _richer_card(current, card)
    return found


def _card_record(blob: object) -> dict | None:
    if isinstance(blob, str):
        species, card_id, item, ability, moves = blob, "", "", "", []
    elif isinstance(blob, dict):
        species = str(blob.get("species") or blob.get("name") or "")
        card_id = str(blob.get("card_id") or "")
        item = str(blob.get("item") or "")
        ability = str(blob.get("ability") or "")
        raw_moves = blob.get("moves") or []
        if isinstance(raw_moves, str):
            raw_moves = [raw_moves]
        moves = [str(move) for move in raw_moves if move]
    else:
        return None
    if not species and card_id:
        species = card_id
    if not species:
        return None
    return {"card_id": card_id, "species": species, "item": item, "ability": ability, "moves": moves}


def _richer_card(current: dict, new: dict) -> dict:
    merged = dict(current)
    for field in ("card_id", "species", "item", "ability"):
        if not merged.get(field) and new.get(field):
            merged[field] = new[field]
    if len(new.get("moves") or []) > len(merged.get("moves") or []):
        merged["moves"] = list(new["moves"])
    if _display_species(new.get("species") or "") and not _prefers_display(merged.get("species") or "", new.get("species") or ""):
        merged["species"] = new["species"]
    return merged


def _prefers_display(current: str, candidate: str) -> bool:
    """Keep a capitalized name when a later sighting is only a lowercase id."""
    return any(character.isupper() for character in current) or not any(character.isupper() for character in candidate)


def _display_species(name: str) -> bool:
    return bool(str(name or "").strip())


def _update_pool_log(csv_path: Path, session_id: str, observed: dict[str, dict]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    store_path = csv_path.with_name(csv_path.stem + "_seen.json")
    lock_path = csv_path.with_name(csv_path.stem + ".lock")
    if not lock_path.exists() or lock_path.stat().st_size == 0:
        lock_path.write_bytes(b"\0")
    with lock_path.open("r+b") as lock:
        _lock_file(lock)
        try:
            store: dict = {}
            if store_path.exists():
                try:
                    store = json.loads(store_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    store = {}
            sessions = store.setdefault("sessions", {})
            session = sessions.setdefault(session_id, {"cards": {}})
            cards = session.setdefault("cards", {})
            for key, card in observed.items():
                cards[key] = card if key not in cards else _richer_card(cards[key], card)
            store_path.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
            _write_pool_csv(csv_path, sessions)
        finally:
            _unlock_file(lock)


def _pool_rows(sessions: dict) -> list[dict]:
    by_species: dict[str, dict] = {}
    for session in sessions.values():
        seen_here: dict[str, dict] = {}
        for card in (session.get("cards") or {}).values():
            species = str(card.get("species") or "")
            key = fold_species(species)
            if not key:
                continue
            bucket = seen_here.setdefault(key, {"species": species, "items": set(), "abilities": set(), "movesets": set()})
            if not _prefers_display(bucket["species"], species):
                bucket["species"] = species
            if card.get("item"):
                bucket["items"].add(str(card["item"]))
            if card.get("ability"):
                bucket["abilities"].add(str(card["ability"]))
            moves = [str(move) for move in (card.get("moves") or []) if move]
            if moves:
                bucket["movesets"].add(" / ".join(moves))
        for key, bucket in seen_here.items():
            total = by_species.setdefault(key, {"species": bucket["species"], "count": 0, "items": set(), "abilities": set(), "movesets": set()})
            if not _prefers_display(total["species"], bucket["species"]):
                total["species"] = bucket["species"]
            total["count"] += 1
            total["items"].update(bucket["items"])
            total["abilities"].update(bucket["abilities"])
            total["movesets"].update(bucket["movesets"])
    rows = [
        {
            "species": row["species"],
            "count": row["count"],
            "items": " | ".join(sorted(row["items"])),
            "abilities": " | ".join(sorted(row["abilities"])),
            "movesets": " | ".join(sorted(row["movesets"])),
        }
        for row in by_species.values()
    ]
    rows.sort(key=lambda row: (-row["count"], row["species"]))
    return rows


def _write_pool_csv(path: Path, sessions: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["species", "count", "items", "abilities", "movesets"])
        writer.writeheader()
        writer.writerows(_pool_rows(sessions))
    os.replace(temporary, path)


def _lock_file(handle) -> None:
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_file(handle) -> None:
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def choose_draft(state: dict) -> dict | None:
    """Pick the legal card with the highest usage score.

    The score is the card's own record plus one term for every pair it would
    form with a Pokémon already on our roster. Each term is
    ``games / (1 - (win_rate - 0.1))`` from ``draft_prior.json``. A pair that
    has shared a squad in at least 80 games also adds that game count, so a
    core the format keeps playing is completed even when its win rate is ordinary.
    A card with no record scores 0 and loses to any card that has one.
    """
    record_draft_pool(state)
    options = _draft_options(state)
    if not options:
        return None
    owned = _our_drafted_species(state)
    foes = _their_drafted_species(state)
    best_score = None
    best_key = None
    best = None
    for card in options:
        species = str(card.get("species") or card.get("name") or "")
        score = _draft_score(species, owned, foes)
        key = (score, str(card.get("card_id") or ""))
        if best is None or score > best_score or (score == best_score and key[1] < best_key):
            best_score = score
            best_key = key[1]
            best = card
    if best is None:
        return None
    _announce_draft(state, owned, foes, options, best, float(best_score or 0))
    return {"type": "draft_pick", "card_id": best["card_id"]}


def top_duos(species: list[str], *, limit: int = 8, touching: set[str] | None = None) -> list[dict]:
    """Highest-scoring recorded pairs among these species.

    ``touching`` limits the list to pairs that include one of those folded names.
    """
    unique: list[str] = []
    seen: set[str] = set()
    for name in species:
        key = fold_species(name)
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(str(name))
    rows = []
    for left, right in combinations(unique, 2):
        left_key, right_key = fold_species(left), fold_species(right)
        if touching is not None and left_key not in touching and right_key not in touching:
            continue
        pair = _prior_row("pairs", _pair_key(left, right))
        if not pair:
            continue
        games = int(pair.get("games") or 0)
        win_rate = pair.get("win_rate")
        score = usage_score(games, win_rate)
        if score <= 0:
            continue
        left_name = _name_from_pair(left, pair)
        right_name = _name_from_pair(right, pair)
        if left_name > right_name:
            left_name, right_name = right_name, left_name
        rows.append({
            "left": left_name,
            "right": right_name,
            "games": games,
            "wins": int(pair.get("wins") or 0),
            "losses": int(pair.get("losses") or 0),
            "win_rate": win_rate,
            "score": score,
        })
    rows.sort(key=lambda row: (-row["score"], row["left"], row["right"]))
    return rows[:limit]


def _name_from_pair(species: str, pair: dict) -> str:
    folded = fold_species(species)
    for name in pair.get("pokemon") or []:
        if fold_species(name) == folded:
            return str(name)
    return str(species)


def _duo_lines(rows: list[dict]) -> list[str]:
    if not rows:
        return ["  (no recorded duos)"]
    lines = []
    for index, row in enumerate(rows, start=1):
        rate = row.get("win_rate")
        rate_text = "n/a" if rate is None else f"{float(rate) * 100:.1f}%"
        lines.append(
            f"  {index}. {row['left']} + {row['right']}"
            f"  score {row['score']:.0f}"
            f"  {row['games']} games"
            f"  {row['wins']}-{row['losses']}"
            f"  win {rate_text}"
        )
    return lines


def _print_block(lines: list[str]) -> None:
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def _announce_draft(state: dict, owned: list[str], foes: list[str], options: list[dict], chosen: dict, total: float) -> None:
    observation = state.get("observation") or {}
    pick = observation.get("pick_number")
    pool = [str(card.get("species") or card.get("name") or card.get("card_id") or "") for card in options]
    species = str(chosen.get("species") or chosen.get("name") or chosen.get("card_id") or "")
    lines = [
        f"[draft] pick {pick if pick is not None else '?'}  roster: {', '.join(owned) if owned else '(empty)'}",
        "Top duos still available:",
        *_duo_lines(top_duos(pool)),
    ]
    if owned:
        lines.append("Top duos with our roster:")
        lines.extend(_duo_lines(top_duos(pool + owned, touching={fold_species(name) for name in owned})))
    lines.append(f"Picking {species}  total {total:.0f}")
    solo = _prior_row("pokemon", fold_species(species))
    if solo:
        games = int(solo.get("games") or 0)
        rate = solo.get("win_rate")
        rate_text = "n/a" if rate is None else f"{float(rate) * 100:.1f}%"
        lines.append(f"  own record  score {usage_score(games, rate):.0f}  {games} games  win {rate_text}")
    lines.extend(_matchup_lines(species, owned, foes))
    for mate in owned:
        pair = _prior_row("pairs", _pair_key(species, mate))
        if not pair:
            continue
        games = int(pair.get("games") or 0)
        rate = pair.get("win_rate")
        rate_text = "n/a" if rate is None else f"{float(rate) * 100:.1f}%"
        lines.append(
            f"  with {_name_from_pair(mate, pair)}"
            f"  score {usage_score(games, rate):.0f}"
            f"  {games} games"
            f"  {int(pair.get('wins') or 0)}-{int(pair.get('losses') or 0)}"
            f"  win {rate_text}"
        )
        if games >= SYNERGY_GAMES:
            lines.append(f"  played together  score {games:.0f}  {games} games")
    _print_block(lines)


def _announce_preview(our_names: list[str], foe_names: list[str], bring: list[str], leads: list[str]) -> None:
    _print_block([
        "[team preview] our top duos:",
        *_duo_lines(top_duos([name for name in our_names if name])),
        "Opponent top duos:",
        *_duo_lines(top_duos([name for name in foe_names if name])),
        "Bring: " + ", ".join(bring),
        "Lead: " + " and ".join(leads),
    ])


# A pair on this many squads is a core the format keeps playing. Win rate is
# not part of that signal: the answered cores sit near 50%.
SYNERGY_GAMES = 80


def _pair_games(left: str, right: str) -> int:
    pair = _prior_row("pairs", _pair_key(left, right))
    if not pair:
        return 0
    return int(pair.get("games") or 0)


def _board_mon(species: str) -> dict:
    return with_known_set({"species": species}) or {"species": species}


def _best_hit_fraction(attacker: dict | None, defender: dict | None) -> float:
    """Best damaging move as a fraction of the defender's HP.

    With no damaging moves on the card, the type chart stands in: a neutral
    hit is 0.55 and a super-effective hit scales from there. A listed move
    that is immune stays at 0, so the type chart cannot put the damage back.
    """
    if not attacker or not defender:
        return 0.0
    moves = moves_for(attacker)
    if not moves:
        return 0.55 * offense_against(attacker, defender)
    best = 0.0
    for move in moves:
        best = max(best, _hit_fraction(
            attacker,
            defender,
            str(move.get("type") or ""),
            str(move.get("category") or ""),
            float(move.get("base_power") or 0),
            float(move.get("accuracy") or 1),
            None,
            None,
            move_id=str(move.get("id") or move.get("name") or ""),
        ))
    return best


def _board_points(dealt: float, taken: float) -> float:
    """Damage this Pokémon deals minus the damage it takes, each capped at 1.5 bars."""
    return 70 * min(dealt, 1.5) - 55 * min(taken, 1.5)


def _mean_board(mon: dict, foes: list[dict]) -> float:
    if not foes:
        return 0.0
    total = 0.0
    for foe in foes:
        total += _board_points(_best_hit_fraction(mon, foe), _best_hit_fraction(foe, mon))
    return total / len(foes)


def _duo_margin(mon: dict, mate: dict, foes: list[dict]) -> float:
    """How much the pair answers a foe that this Pokémon does not answer alone.

    Offense is the better of the two hits. Defense is the one that takes less.
    A partner who duplicates this card adds nothing.
    """
    if not foes:
        return 0.0
    total = 0.0
    for foe in foes:
        dealt = _best_hit_fraction(mon, foe)
        taken = _best_hit_fraction(foe, mon)
        pair = _board_points(
            max(dealt, _best_hit_fraction(mate, foe)),
            min(taken, _best_hit_fraction(foe, mate)),
        )
        total += max(0.0, pair - _board_points(dealt, taken))
    return total / len(foes)


def _individual_confirms(mon: dict, foe: dict) -> float:
    """Share of a recorded individual win that this card's own moves explain.

    A resisted or immune card keeps 0.2. The rest of that recorded win belonged
    to the partner it is usually drafted with, and is scored only when that
    partner is already on our roster.
    """
    effect = offense_against(mon, foe)
    dealt = _best_hit_fraction(mon, foe)
    if effect >= 1 and dealt >= 0.35:
        return 1.0
    if effect <= 0 or dealt <= 0.12:
        return 0.2
    return max(0.2, min(1.0, dealt / 0.7))


def _draft_score(species: str, owned: list[str], foes: list[str] | None = None) -> float:
    score = 0.0
    solo = _prior_row("pokemon", fold_species(species))
    if solo:
        score += usage_score(int(solo.get("games") or 0), solo.get("win_rate"))
    for mate in owned:
        if fold_species(mate) == fold_species(species):
            continue
        pair = _prior_row("pairs", _pair_key(species, mate))
        if not pair:
            continue
        games = int(pair.get("games") or 0)
        score += usage_score(games, pair.get("win_rate"))
        if games >= SYNERGY_GAMES:
            score += games
    score += _matchup_bonus(species, owned, foes or [])
    return score


def _matchup_bonus(species: str, owned: list[str], foes: list[str]) -> float:
    bonus = 0.0
    mon = _board_mon(species)
    built = [_board_mon(foe) for foe in foes]
    for foe_name, foe in zip(foes, built):
        row = _into_row("into", fold_species(species), foe_name)
        if row:
            bonus += usage_score(int(row.get("games") or 0), row.get("win_rate")) * _individual_confirms(mon, foe)
    for mate in owned:
        if fold_species(mate) == fold_species(species):
            continue
        for foe in foes:
            row = _into_row("pair_into", _pair_key(species, mate), foe)
            if row:
                bonus += usage_score(int(row.get("games") or 0), row.get("win_rate"))
    if built:
        bonus += _mean_board(mon, built)
        margins = [
            _duo_margin(mon, _board_mon(mate), built)
            for mate in owned
            if fold_species(mate) != fold_species(species)
        ]
        if margins:
            bonus += sum(margins) / len(margins)
    return bonus


def _matchup_lines(species: str, owned: list[str], foes: list[str]) -> list[str]:
    lines = []
    for foe in foes:
        row = _into_row("into", fold_species(species), foe)
        if not row:
            continue
        games = int(row.get("games") or 0)
        rate = row.get("win_rate")
        rate_text = "n/a" if rate is None else f"{float(rate) * 100:.1f}%"
        lines.append(
            f"  into {row.get('name') or foe}"
            f"  score {usage_score(games, rate):.0f}"
            f"  {games} games"
            f"  {int(row.get('wins') or 0)}-{int(row.get('losses') or 0)}"
            f"  win {rate_text}"
        )
    for mate in owned:
        if fold_species(mate) == fold_species(species):
            continue
        for foe in foes:
            row = _into_row("pair_into", _pair_key(species, mate), foe)
            if not row:
                continue
            games = int(row.get("games") or 0)
            rate = row.get("win_rate")
            rate_text = "n/a" if rate is None else f"{float(rate) * 100:.1f}%"
            lines.append(
                f"  with {mate} into {row.get('name') or foe}"
                f"  score {usage_score(games, rate):.0f}"
                f"  {games} games"
                f"  win {rate_text}"
            )
    mon = _board_mon(species)
    for foe_name in foes:
        foe = _board_mon(foe_name)
        dealt = _best_hit_fraction(mon, foe)
        taken = _best_hit_fraction(foe, mon)
        lines.append(
            f"  board into {foe_name}"
            f"  dealt {dealt:.2f}  taken {taken:.2f}"
            f"  own answer {_individual_confirms(mon, foe):.0%}"
        )
    return lines


def _into_row(table: str, key: str, foe: str) -> dict | None:
    found = ((_draft_prior().get(table) or {}).get(key) or {}).get(fold_species(foe))
    return found if isinstance(found, dict) else None


def _roster_names(roster: object) -> list[str]:
    if not isinstance(roster, list):
        return []
    names = []
    for entry in roster:
        if isinstance(entry, str):
            names.append(entry)
        elif isinstance(entry, dict):
            name = entry.get("species") or entry.get("name")
            if name:
                names.append(str(name))
    return names


def _our_drafted_species(state: dict) -> list[str]:
    observation = state.get("observation") or {}
    rosters = observation.get("rosters") or {}
    seat = _draft_seat(state)
    return _roster_names(rosters.get(seat) if seat else None)


def _their_drafted_species(state: dict) -> list[str]:
    observation = state.get("observation") or {}
    rosters = observation.get("rosters") or {}
    if not isinstance(rosters, dict):
        return []
    seat = _draft_seat(state)
    names = []
    for key, roster in rosters.items():
        if seat and key == seat:
            continue
        names.extend(_roster_names(roster))
    return names


def _draft_seat(state: dict) -> str:
    observation = state.get("observation") or {}
    actor = state.get("current_actor") or {}
    return str(actor.get("agent_id") or observation.get("current_seat") or "")


def _draft_options(state: dict) -> list[dict]:
    observation = state.get("observation") or {}
    allowed: set[str] = set()
    described: dict[str, dict] = {}
    for action in (state.get("legal_actions") or {}).get("actions") or []:
        action_id = str(action.get("action_id") or "")
        if action_id.startswith("draft_pick:"):
            allowed.add(action_id.split(":", 1)[1])
        payload = ((action.get("input") or {}).get("action")) or {}
        if payload.get("type") == "draft_pick" and payload.get("card_id"):
            allowed.add(str(payload["card_id"]))
    for card in observation.get("available_cards") or []:
        if isinstance(card, str):
            described[card] = {"card_id": card, "species": card}
        elif isinstance(card, dict) and card.get("card_id"):
            described[str(card["card_id"])] = card
    if allowed:
        return [described[card_id] for card_id in allowed if card_id in described] or [
            {"card_id": card_id, "species": card_id} for card_id in sorted(allowed)
        ]
    return list(described.values())


def battle_action(state: dict) -> dict | None:
    """Build a ``play_action`` call for a draft pick, Team Preview, or a doubles turn.

    Returns None while it is not our decision, and for a singles battle.
    """
    phase = state.get("phase")
    if phase not in {"draft", "team_preview", "moving"}:
        return None
    observation = state.get("observation") or {}
    if phase == "moving" and observation.get("is_doubles") is False:
        return None
    legal = (state.get("legal_actions") or {}).get("actions") or []
    if not legal and phase != "draft":
        return None
    template = ((legal[0].get("input") or {}).get("action")) or {} if legal else {}
    if phase == "draft" or template.get("type") == "draft_pick":
        action = choose_draft(state)
        if action is None:
            return None
        summary = f"Draft {action['card_id']}."
    elif template.get("type") == "select_lineup" or phase == "team_preview":
        action = choose_lineup(observation, template)
        summary = "Bring " + ", ".join(action["bring"]) + ". Lead " + " and ".join(action["leads"]) + "."
    elif template.get("type") == "doubles_turn" or observation.get("is_doubles", phase == "moving"):
        turn_observation = dict(observation)
        turn_observation["_session_id"] = state.get("session_id")
        action = choose_doubles_turn(turn_observation, template)
        summary = _turn_summary(action)
    else:
        return None
    return {
        "session_id": state.get("session_id"),
        "state_version": state.get("state_version"),
        "action": action,
        "reasoning_summary": summary,
    }


def _species_key(mon: dict | None) -> str:
    if not mon:
        return ""
    return fold_species(mon.get("species") or mon.get("name"))


def _move_hit(attacker: dict, defender: dict, move: dict, observation: dict | None) -> float:
    return _hit_fraction(
        attacker,
        defender,
        str(move.get("type") or ""),
        str(move.get("category") or ""),
        float(move.get("base_power") or 0),
        float(move.get("accuracy") or 1),
        observation,
        None,
        move_id=str(move.get("id") or move.get("name") or ""),
    )


def _can_check(attacker: dict, defender: dict, observation: dict) -> bool:
    """This Pokémon removes most of the defender's HP before the defender knocks it out.

    The race is one against one. Speed, Choice Scarf, Booster Energy, and
    priority decide who lands first. A partner on the field is handled later,
    when the check is actually sent in.
    """
    if not attacker or not defender or is_fainted(attacker) or is_fainted(defender):
        return False
    for move in moves_for(attacker):
        if _move_hit(attacker, defender, move, observation) < CHECK_FRACTION:
            continue
        priority = int(move.get("priority") or 0)
        incoming = _preemptive_hit(defender, attacker, priority, observation)
        if incoming is not None and incoming[0] >= 1:
            continue
        return True
    return False


def _party(observation: dict, keys: tuple[str, ...]) -> list[dict]:
    """Brought Pokémon, with the later list winning when a species appears twice.

    Actives are passed last so the copy on the field keeps its current HP.
    """
    found: dict[str, dict] = {}
    order: list[str] = []
    for key in keys:
        raw = observation.get(key) or []
        if isinstance(raw, dict):
            raw = list(raw.values())
        if not isinstance(raw, list):
            continue
        for entry in raw:
            if isinstance(entry, str):
                entry = {"species": entry}
            if not isinstance(entry, dict):
                continue
            mon = with_known_set(entry) or entry
            name = _species_key(mon)
            if not name:
                continue
            if name not in found:
                order.append(name)
            found[name] = mon
    return [found[name] for name in order]


def _can_land(mon: dict, target: dict, active_foes: list[dict], observation: dict) -> bool:
    """A checking move reaches this active target before the active foes knock the user out."""
    live = [foe for foe in active_foes if foe and not is_fainted(foe)]
    for move in moves_for(mon):
        if _move_hit(mon, target, move, observation) < CHECK_FRACTION:
            continue
        priority = int(move.get("priority") or 0)
        if _faint_chance_before_move(mon, priority, live, observation) < 1:
            return True
    return False


def _locks_for(mon: dict | None, observation: dict) -> list[dict]:
    table = observation.get("_checks") or {}
    key = _species_key(mon)
    if not key:
        return []
    return [lock for lock in table.get("locks") or [] if lock.get("answer") == key]


def _lock_open(lock: dict, mon: dict, foes: list[dict], observation: dict) -> bool:
    target_key = lock.get("target") or ""
    active = next(
        (foe for foe in foes if foe and not is_fainted(foe) and _species_key(foe) == target_key),
        None,
    )
    if active is None or not mon:
        return False
    return _can_land(mon, active, foes, observation)


def _other_answers_remain(mon: dict | None, observation: dict) -> bool:
    table = observation.get("_checks") or {}
    key = _species_key(mon)
    return any(not is_fainted(other) and _species_key(other) != key for other in table.get("ours") or [])


def _answer_is_waiting(mon: dict | None, foes: list[dict], observation: dict) -> bool:
    """This is the only living check for a foe, and it cannot hit that foe this turn."""
    if not mon or is_fainted(mon) or not _other_answers_remain(mon, observation):
        return False
    locks = _locks_for(mon, observation)
    return bool(locks) and not any(_lock_open(lock, mon, foes, observation) for lock in locks)


def _answer_in_danger(mon: dict | None, foes: list[dict], observation: dict) -> bool:
    """The active foes can knock this Pokémon out, or are more likely than not to."""
    if not mon or is_fainted(mon):
        return False
    if _pressure(mon, foes, observation) >= 0.85:
        return True
    return _faint_chance_before_move(mon, 0, foes, observation) >= 0.5


def _check_switch_bonus(incoming: dict | None, current: dict | None, foes: list[dict], observation: dict) -> float:
    """Keep a sole answer alive until its target is on the field and the hit can land.

    Switching it out is rewarded only when the Pokémon on the field is about to
    be knocked out by someone else. Switching it in early, while that target is
    still in the back, is penalized only when the current Pokémon can stay.
    """
    if not observation.get("_checks"):
        return 0.0
    bonus = 0.0
    if _answer_is_waiting(current, foes, observation) and _answer_in_danger(current, foes, observation):
        bonus += CHECK_PRESERVE
    if incoming and not is_fainted(incoming):
        locks = _locks_for(incoming, observation)
        if locks and any(_lock_open(lock, incoming, foes, observation) for lock in locks):
            bonus += CHECK_PRESERVE
        elif (
            locks
            and _answer_is_waiting(incoming, foes, observation)
            and current
            and not is_fainted(current)
        ):
            bonus -= CHECK_PRESERVE
    return bonus


def _check_aim_bonus(actor: dict, recipients: list[dict], foes: list[dict], observation: dict) -> float:
    locks = _locks_for(actor, observation)
    if not locks:
        return 0.0
    open_targets = {lock["target"] for lock in locks if _lock_open(lock, actor, foes, observation)}
    if not open_targets:
        return 0.0
    aimed = {_species_key(foe) for foe in recipients if foe and not is_fainted(foe)}
    if aimed & open_targets:
        return CHECK_STRIKE
    return -80.0


def _prepare_checks(observation: dict) -> None:
    """Find the sole answer for each opposing Pokémon still on the brought four.

    The battle observation has to include both benches. Team Preview knows our
    four and their six, not the four they actually brought.
    """
    observation["_checks"] = None
    if "team" not in observation or "opponent_team" not in observation:
        return
    ours = [mon for mon in _party(observation, ("team", "active_pokemon")) if not is_fainted(mon)]
    theirs = [
        mon for mon in _party(observation, ("opponent_team", "opponent_active_pokemon", "opponent_active"))
        if not is_fainted(mon)
    ]
    locks = []
    for foe in theirs:
        answers = [mon for mon in ours if _can_check(mon, foe, observation)]
        if len(answers) != 1:
            continue
        locks.append({
            "answer": _species_key(answers[0]),
            "target": _species_key(foe),
            "answer_mon": answers[0],
            "target_mon": foe,
        })
    observation["_checks"] = {"locks": locks, "ours": ours}
    active = observation.get("opponent_active_pokemon") or observation.get("opponent_active") or []
    if isinstance(active, dict):
        active = list(active.values())
    active_foes = [with_known_set(mon) for mon in active if isinstance(mon, dict)]
    _log_checks(observation, locks, active_foes)


def _log_checks(observation: dict, locks: list[dict], foes: list[dict]) -> None:
    session = str(observation.get("_session_id") or "")
    notes = []
    for lock in locks:
        verb = "can hit" if _lock_open(lock, lock["answer_mon"], foes, observation) else "holding for"
        answer = lock["answer_mon"].get("species") or lock["answer"]
        target = lock["target_mon"].get("species") or lock["target"]
        notes.append(f"{answer} {verb} {target}")
    key = tuple(notes)
    if _CHECK_NOTE.get(session) == key:
        return
    _CHECK_NOTE[session] = key
    if notes:
        _print_block(["[checks] " + note for note in notes])


def choose_doubles_turn(observation: dict, template: dict) -> dict:
    """Choose a legal action for both active slots.

    Every combination of the two slots' offered options is scored. Two
    switches into the same Pokemon, and a turn where both slots pass, are
    discarded before the score is considered.
    """
    observation = dict(observation or {})
    _prepare_checks(observation)
    slots = list(template.get("slots") or [])
    parsed = [_slot_choices(slot, index, observation) for index, slot in enumerate(slots[:2])]
    while len(parsed) < 2:
        parsed.append([{"kind": "pass", "slot": len(parsed)}])
    actives = _active_pair(observation, slots)
    observation["_endgame"] = sum(1 for mon in actives if mon and not is_fainted(mon)) <= 1
    foes = _foe_pair(observation)
    _review_opponent_protect(observation, foes)
    bench = _our_bench(observation)
    solo: dict[int, float] = {}
    for choices, active in zip(parsed, actives):
        for choice in choices:
            solo[id(choice)] = _score_choice(choice, active, foes, observation, bench)

    best_score = None
    best_key = None
    best_pair = None
    for first, second in product(parsed[0], parsed[1]):
        if first["kind"] == "pass" and second["kind"] == "pass":
            continue
        if (
            first["kind"] == "switch"
            and second["kind"] == "switch"
            and fold_species(first.get("species")) == fold_species(second.get("species"))
        ):
            continue
        actor_a = _resulting(first, actives[0], bench)
        actor_b = _resulting(second, actives[1], bench)
        _attach_actor(first, actor_a)
        _attach_actor(second, actor_b)
        score = solo[id(first)] + solo[id(second)]
        score += _synergy(first, second)
        score -= _friendly_fire(first, actor_b, observation)
        score -= _friendly_fire(second, actor_a, observation)
        # Helping Hand, Follow Me, and the other ally moves do nothing when the
        # other slot is empty. A switch brings that Pokémon in before moves, so
        # the move is still allowed next to a switch.
        if _folded_move(first) in NEEDS_ALLY and is_fainted(actor_b):
            score -= 400
        if _folded_move(second) in NEEDS_ALLY and is_fainted(actor_a):
            score -= 400
        key = (_choice_key(first), _choice_key(second))
        if best_score is None or score > best_score or (score == best_score and key < best_key):
            best_score = score
            best_key = key
            best_pair = (first, second)
    if best_pair is None:
        best_pair = ({"kind": "pass"}, {"kind": "pass"})
    action = {
        "type": "doubles_turn",
        "slot_0": _choice_payload(best_pair[0]),
        "slot_1": _choice_payload(best_pair[1]),
    }
    _remember_turn(observation.get("_session_id"), action)
    _store_protect_watch(observation, actives, foes, action)
    return action


def _slot_choices(slot: dict, fallback: int, observation: dict) -> list[dict]:
    index = fallback
    for key in ("slot", "index"):
        if slot.get(key) is not None:
            index = int(slot[key])
            break
    force = observation.get("force_switch")
    if isinstance(force, list):
        forced = bool(force[index]) if index < len(force) else False
    else:
        forced = bool(force) and index == 0
    choices = []
    for option in slot.get("options") or []:
        kind = option.get("type")
        if forced and kind == "move":
            continue
        if kind == "pass":
            choices.append({"kind": "pass", "slot": index})
        elif kind == "switch" and option.get("species"):
            choices.append({"kind": "switch", "slot": index, "species": option["species"]})
        elif kind == "move":
            info = _merge_move(index, option, observation)
            if info.get("current_pp") == 0:
                continue
            targets = list(info["targets"])
            for target in targets:
                # -1 and -2 are our side. Thunder Wave and other harmful moves
                # are legal there, and a tie used to prefer the lower number.
                if target < 0 and info["move_id"] not in ALLY_BENEFIT:
                    continue
                choices.append({
                    "kind": "move",
                    "slot": index,
                    "target": target,
                    "info": info,
                    "move_id": info["submit_id"] or info["move_id"],
                })
    if not choices:
        choices.append({"kind": "pass", "slot": index})
    return choices


def _merge_move(index: int, option: dict, observation: dict) -> dict:
    submit_id = str(option.get("move_id") or option.get("id") or "")
    move_id = fold_species(submit_id)
    observed = {}
    pools = observation.get("available_moves") or []
    if isinstance(pools, list) and index < len(pools) and isinstance(pools[index], list):
        for move in pools[index]:
            if fold_species(move.get("id") or move.get("move_id")) == move_id:
                observed = move
                break
    raw_targets = option.get("targets")
    if raw_targets is None:
        raw_targets = observed.get("targets")
    if raw_targets is None and observed.get("target") is not None:
        raw_targets = [observed.get("target")]
    if isinstance(raw_targets, int):
        raw_targets = [raw_targets]
    targets = [int(target) for target in (raw_targets or [0])]
    catalog = _catalog_move(move_id) or {}
    power = option.get("base_power", observed.get("base_power", catalog.get("base_power")))
    category = str(option.get("category") or observed.get("category") or catalog.get("category") or "").lower()
    if power is None:
        power = 0 if category == "status" or move_id in PROTECT | SPEED_CONTROL | REDIRECT | HELPING | SETUP else 60
    accuracy = option.get("accuracy", observed.get("accuracy", catalog.get("accuracy")))
    if accuracy is None or accuracy is True:
        accuracy = 1.0
    accuracy = float(accuracy)
    if accuracy > 1:
        accuracy /= 100.0
    priority = option.get("priority", observed.get("priority", catalog.get("priority"))) or 0
    move_type = _move_type(option) or _move_type(observed) or str(catalog.get("type") or "").lower()
    return {
        "move_id": move_id,
        "submit_id": submit_id,
        "targets": targets,
        "base_power": float(power or 0),
        "category": category,
        "accuracy": max(0.0, min(1.0, accuracy)),
        "priority": int(priority),
        "move_type": move_type,
        "current_pp": observed.get("current_pp", option.get("current_pp")),
    }


def _move_type(payload: dict) -> str:
    for key in ("move_type", "type", "moveType"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip().lower() not in {"", "move"}:
            return value.strip().lower()
    return ""


def _active_pair(observation: dict, slots: list[dict]) -> list[dict | None]:
    raw = observation.get("active_pokemon") or []
    pair: list[dict | None] = []
    for index in range(2):
        mon = raw[index] if isinstance(raw, list) and index < len(raw) and isinstance(raw[index], dict) else None
        if mon is None and index < len(slots):
            candidate = slots[index].get("active") or slots[index].get("pokemon")
            if isinstance(candidate, dict):
                mon = candidate
        pair.append(with_known_set(mon) if mon else None)
    return pair


def _foe_pair(observation: dict) -> list[dict]:
    raw = observation.get("opponent_active_pokemon") or observation.get("opponent_active") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    foes = [with_known_set(mon) for mon in raw if isinstance(mon, dict)]
    while len(foes) < 2:
        foes.append({"fainted": True})
    return foes[:2]


def _our_bench(observation: dict) -> dict[str, dict]:
    bench = _index_mons(observation.get("team"))
    bench.update(_index_mons(observation.get("your_roster")))
    for mon in observation.get("active_pokemon") or []:
        if isinstance(mon, dict):
            bench[fold_species(mon.get("species") or mon.get("name"))] = mon
    switches = observation.get("available_switches") or []
    if isinstance(switches, list):
        for entry in switches:
            if isinstance(entry, list):
                bench.update(_index_mons(entry))
            else:
                bench.update(_index_mons([entry]))
    return {key: with_known_set(mon) for key, mon in bench.items()}


def _resulting(choice: dict, current: dict | None, bench: dict[str, dict]) -> dict | None:
    if choice["kind"] == "switch":
        return bench.get(fold_species(choice.get("species"))) or with_known_set({"species": choice.get("species")})
    if choice["kind"] == "pass" and is_fainted(current):
        return None
    return current


def _score_choice(choice: dict, active: dict | None, foes: list[dict], observation: dict, bench: dict[str, dict]) -> float:
    if choice["kind"] == "pass":
        return 0.0
    if choice["kind"] == "switch":
        incoming = bench.get(fold_species(choice.get("species"))) or {"species": choice.get("species")}
        return _score_switch(incoming, active, foes, observation)
    info = choice.get("info") or {}
    if info.get("move_id") in PROTECT:
        return _score_protect(active or {}, foes, observation, int(choice.get("slot") or 0))
    return _score_move(choice["info"], choice["target"], active or {}, foes, observation)


def _without_negative_boosts(mon: dict) -> dict:
    """Same Pokémon with Attack, Defense, and Speed drops cleared.

    Switching in arrives at neutral stages, so a drop is only worth keeping
    when the Pokémon on the field still attacks harder than a fresh one.
    """
    cleaned = dict(mon)
    boosts = dict(mon.get("boosts") or {})
    for key, value in list(boosts.items()):
        parsed = _as_int(value)
        if parsed is not None and parsed < 0:
            boosts[key] = 0
    cleaned["boosts"] = boosts
    return cleaned


def _has_negative_stage(mon: dict | None) -> bool:
    if not mon:
        return False
    return any(boost_stage(mon, stat) < 0 for stat in ("atk", "def", "spa", "spd", "spe"))


def _best_attack_score(mon: dict | None, foes: list[dict], observation: dict) -> float:
    """Damage score of this Pokémon's best damaging move at its current stages."""
    if not mon or is_fainted(mon):
        return 0.0
    best = 0.0
    for move in moves_for(mon):
        move_id = fold_species(move.get("id") or move.get("name"))
        if move_id == "fakeout":
            continue
        info = {
            "move_id": move_id,
            "base_power": float(move.get("base_power") or 0),
            "category": str(move.get("category") or ""),
            "move_type": str(move.get("type") or ""),
            "accuracy": float(move.get("accuracy") or 1),
            "priority": int(move.get("priority") or 0),
        }
        if info["base_power"] <= 0 and info["move_id"] not in PERCENT_HP_MOVES:
            continue
        for target in (1, 2):
            best = max(best, _score_move(info, target, mon, foes, observation))
    return max(0.0, best)


def _abandoned_boost_penalty(mon: dict | None) -> float:
    if not mon:
        return 0.0
    penalty = 0.0
    for stat in ("atk", "def", "spa", "spd", "spe"):
        stage = boost_stage(mon, stat)
        if stage > 0:
            penalty += 16 * stage
    return penalty


def _switch_battle_value(mon: dict | None, foes: list[dict], observation: dict, *, after_ko: bool) -> float:
    """Damage this Pokémon would deal, minus the hit it would take, plus Speed and typing.

    The attack term already pays extra when a move knocks a foe out. Incoming
    damage is the best move of either foe, as a fraction of remaining HP.
    Typing is a small term, so it separates two switch-ins whose damage is close.
    After a knockout the replacement moves immediately, and outspeeding a hurt
    foe is what turns that free turn into a knockout.
    """
    if not mon:
        return 0.0
    dealt = _best_attack_score(mon, foes, observation)
    taken = _pressure(mon, foes, observation)
    typing = average_matchup(mon, foes, "offense") + average_matchup(mon, foes, "defense")
    speed_bonus = 0.0
    if after_ko:
        our_tail = side_has(observation.get("side_conditions"), "tailwind")
        foe_tail = side_has(observation.get("opponent_side_conditions"), "tailwind")
        our_speed = speed(mon, our_tail)
        for foe in foes:
            if is_fainted(foe) or our_speed <= speed(foe, foe_tail):
                continue
            speed_bonus += 24 if hp_fraction(foe) <= 0.6 else 8
    return dealt - 55 * taken + speed_bonus + typing * 6


def _score_switch(incoming: dict, current: dict | None, foes: list[dict], observation: dict) -> float:
    after_ko = is_fainted(current)
    incoming_value = _switch_battle_value(incoming, foes, observation, after_ko=after_ko)
    if after_ko:
        # Pass scores 0. The flat 30 sends a Pokémon in, and the value picks which one.
        return 30 + incoming_value + _check_switch_bonus(incoming, current, foes, observation)
    current_value = _switch_battle_value(current, foes, observation, after_ko=False)
    incoming_score = average_matchup(incoming, foes, "offense") + average_matchup(incoming, foes, "defense")
    current_score = average_matchup(current, foes, "offense") + average_matchup(current, foes, "defense")
    score = 8 + (incoming_value - current_value)
    fraction = hp_fraction(current)
    threatened = _pressure(current, foes, observation)
    incoming_pressure = _pressure(incoming, foes, observation)
    if fraction < 0.35:
        score += 28
    elif fraction > 0.75 and incoming_score < current_score + 0.35 and not _has_negative_stage(current):
        score -= 25
    # A drop lasts until this Pokémon leaves. The replacement attacks at full
    # stages, so the pivot is worth the damage the drop would keep costing,
    # and only when that replacement can actually hit.
    dropped = _best_attack_score(current, foes, observation)
    restored = _best_attack_score(_without_negative_boosts(current), foes, observation)
    incoming_attack = _best_attack_score(incoming, foes, observation)
    score += min(incoming_attack, max(0.0, restored - dropped) * 2)
    speed_drop = max(0, -boost_stage(current, "spe"))
    if speed_drop and speed(incoming, False) > speed(current, False):
        score += 14 * speed_drop
    score -= _abandoned_boost_penalty(current)
    # A Pokémon that is knocked out without Protect can stay and faint. The
    # replacement then comes in next turn and does not eat this attack. That
    # only helps when the replacement would actually be hit and can attack later.
    waiting = _answer_is_waiting(current, foes, observation)
    sack = threatened >= 1 and not _has_protect(current) and not waiting
    if sack and incoming_pressure >= 0.3 and incoming_attack >= 35:
        # The active Pokémon faints either way, so the damage it would take is
        # not a reason to leave. The replacement still gets its attack next
        # turn, and it does not take this hit unless it comes in now.
        score -= 55 * threatened + incoming_attack + 40 * incoming_pressure
    elif threatened >= 0.85 and incoming_pressure < 0.85:
        score += 45
    if ability_of(incoming) == "intimidate":
        score += 8 * sum(1 for foe in foes if not is_fainted(foe) and boost_stage(foe, "atk") > -6)
    return score + _check_switch_bonus(incoming, current, foes, observation)


def _neutral_benchmark() -> dict:
    """A plain Normal target, so two foes can be compared on the damage they deal."""
    return {
        "species": "benchmark",
        "types": ["normal"],
        "base_stats": {"hp": 100, "atk": 100, "def": 100, "spa": 100, "spd": 100, "spe": 100},
        "current_hp": 200,
        "max_hp": 200,
    }


def _offense_potential(mon: dict | None) -> float | None:
    """Best hit this Pokémon deals to a neutral target, as a fraction of HP.

    None means its moves are unknown, so it is not treated as harmless.
    """
    if not mon or is_fainted(mon):
        return None
    moves = moves_for(mon)
    if not moves:
        return None
    bench = _neutral_benchmark()
    best = 0.0
    for move in moves:
        best = max(best, _hit_fraction(
            mon,
            bench,
            str(move.get("type") or ""),
            str(move.get("category") or ""),
            float(move.get("base_power") or 0),
            float(move.get("accuracy") or 1),
            {},
            None,
            move_id=str(move.get("id") or move.get("name") or ""),
        ))
    return best


def _threat_weights(foes: list[dict]) -> dict[int, float]:
    """Scale damage toward the foe that hits harder.

    The weights average to 1, so two equally dangerous foes score as before.
    A foe whose moves are unknown is left at 1. One live foe has nothing to
    be prioritized over.
    """
    live = [foe for foe in foes if foe and not is_fainted(foe)]
    weights = {id(foe): 1.0 for foe in live}
    if len(live) < 2:
        return weights
    potentials = {id(foe): _offense_potential(foe) for foe in live}
    values = list(potentials.values())
    if any(value is None for value in values) or max(values) <= 0:
        return weights
    top = max(values)
    raw = {key: 0.25 + 1.5 * (value / top) for key, value in potentials.items()}
    mean = sum(raw.values()) / len(raw)
    if mean <= 0:
        return weights
    return {key: value / mean for key, value in raw.items()}


# A foe who can see a knockout and has Protect keeps a thin slice of the hit,
# because Protect can fail. Both foes protecting is not a reason to hit neither.
PROTECT_CONNECT_FACTOR = 0.15
# Added to a priority attack for each extra chance that a normal attack never happens.
PRIORITY_SURVIVAL_BONUS = 200.0
# A hit removes this much HP before it counts as a real check. Below this it is chip.
CHECK_FRACTION = 0.7
CHECK_PRESERVE = 160.0
CHECK_STRIKE = 220.0
_CHECK_NOTE: dict[str, tuple] = {}
_PROTECT_LOGIC: dict[str, str] = {}
_PROTECT_WATCH: dict[str, list[dict]] = {}
_PROTECT_SKIP: dict[str, set[str]] = {}


def _session_key(observation: dict | None) -> str:
    return str((observation or {}).get("_session_id") or "")


def _move_names(mon: dict | None) -> set[str]:
    """Every move name on the live Pokémon or its draft card, including Protect."""
    if not mon:
        return set()
    raws: list[object] = [mon.get("moves"), mon.get("known_moves")]
    card = _known_card(mon)
    if card:
        raws.append(card.get("moves"))
    found: set[str] = set()
    for raw in raws:
        if isinstance(raw, dict):
            raw = list(raw.values())
        if isinstance(raw, str):
            raw = [part.strip() for part in raw.replace("/", ",").split(",")]
        if not isinstance(raw, list):
            continue
        for entry in raw:
            if isinstance(entry, str):
                found.add(fold_species(entry))
            elif isinstance(entry, dict):
                found.add(fold_species(entry.get("id") or entry.get("name") or entry.get("move")))
    return {name for name in found if name}


def _has_protect(mon: dict | None) -> bool:
    return bool(_move_names(mon) & PROTECT)


def _our_side_acts_first(attacker: dict, our_priority: int, foe: dict, foe_priority: int, observation: dict) -> bool:
    """True when our move resolves before the foe's action. A speed tie does not."""
    if our_priority != foe_priority:
        return our_priority > foe_priority
    ours = speed(attacker, side_has(observation.get("side_conditions"), "tailwind"))
    theirs = speed(foe, side_has(observation.get("opponent_side_conditions"), "tailwind"))
    if ours == theirs:
        return False
    if _trick_room_up(observation):
        return ours < theirs
    return ours > theirs


def _damaging_hit(attacker: dict, foe: dict, move: dict, observation: dict) -> float:
    return _hit_fraction(
        attacker,
        foe,
        str(move.get("type") or ""),
        str(move.get("category") or ""),
        float(move.get("base_power") or 0),
        float(move.get("accuracy") or 1),
        observation,
        observation.get("opponent_side_conditions"),
        move_id=str(move.get("id") or move.get("name") or ""),
    )


def _ko_before_they_move(attacker: dict, foe: dict, observation: dict) -> bool:
    """A knockout from this attacker lands before the foe's earliest damaging action."""
    damaging = moves_for(foe)
    foe_priority = max((int(move.get("priority") or 0) for move in damaging), default=0)
    for move in moves_for(attacker):
        if _damaging_hit(attacker, foe, move, observation) < 1:
            continue
        our_priority = int(move.get("priority") or 0)
        if _our_side_acts_first(attacker, our_priority, foe, foe_priority, observation):
            return True
    return False


def _unanswered_ko(attacker: dict, foe: dict, observation: dict) -> bool:
    """This attacker can knock the foe out, and the foe cannot knock the attacker out first."""
    for move in moves_for(attacker):
        if _damaging_hit(attacker, foe, move, observation) < 1:
            continue
        priority = int(move.get("priority") or 0)
        incoming = _preemptive_hit(foe, attacker, priority, observation)
        if incoming is not None and incoming[0] >= 1:
            continue
        return True
    return False


def _watched_foe_fainted(entry: dict, foes: list[dict], observation: dict) -> bool:
    species = entry.get("species") or ""
    slot = int(entry.get("slot") or 0)
    current = foes[slot] if slot < len(foes) else None
    if current and fold_species(current.get("species") or current.get("name")) == species and is_fainted(current):
        return True
    for key in ("opponent_active_pokemon", "opponent_active", "opponent_team", "opponent_roster"):
        raw = observation.get(key) or []
        if isinstance(raw, dict):
            raw = list(raw.values())
        if not isinstance(raw, list):
            continue
        for mon in raw:
            if not isinstance(mon, dict):
                continue
            if fold_species(mon.get("species") or mon.get("name")) == species and is_fainted(mon):
                return True
    return False


def _watched_foe_alive(entry: dict, foes: list[dict]) -> bool:
    slot = int(entry.get("slot") or 0)
    current = foes[slot] if slot < len(foes) else None
    if not current or is_fainted(current):
        return False
    return fold_species(current.get("species") or current.get("name")) == (entry.get("species") or "")


def _review_opponent_protect(observation: dict, foes: list[dict]) -> None:
    """A faint after a one-shot that landed first means this bot does not Protect.

    The session starts as Good. One such faint marks it Bad for the rest of
    the battle, and later attacks no longer dodge a predicted Protect.
    """
    session = _session_key(observation)
    if int(observation.get("turn") or 1) <= 1:
        _PROTECT_LOGIC[session] = "good"
        _PROTECT_WATCH.pop(session, None)
        _PROTECT_SKIP[session] = set()
        return
    skip: set[str] = set()
    for entry in _PROTECT_WATCH.get(session) or []:
        if _watched_foe_fainted(entry, foes, observation):
            _PROTECT_LOGIC[session] = "bad"
        elif entry.get("aimed") and _watched_foe_alive(entry, foes):
            skip.add(str(entry.get("species") or ""))
    _PROTECT_SKIP[session] = skip


def _store_protect_watch(observation: dict, actives: list[dict | None], foes: list[dict], action: dict) -> None:
    session = _session_key(observation)
    targets = []
    for key in ("slot_0", "slot_1"):
        choice = action.get(key) or {}
        if choice.get("type") == "move":
            targets.append(int(choice.get("target") or 0))
    rows = []
    for index, foe in enumerate(foes):
        if not foe or is_fainted(foe) or not _has_protect(foe):
            continue
        threatened = any(
            attacker and not is_fainted(attacker) and _ko_before_they_move(attacker, foe, observation)
            for attacker in actives
        )
        if not threatened:
            continue
        aimed = any(target == 0 or target == index + 1 for target in targets)
        rows.append({
            "slot": index,
            "species": fold_species(foe.get("species") or foe.get("name")),
            "aimed": aimed,
        })
    _PROTECT_WATCH[session] = rows


def _unseen_fist(mon: dict | None) -> bool:
    """Urshifu's contact moves ignore Protect. The species is enough when the ability is blank."""
    if not mon:
        return False
    if ability_of(mon) == "unseenfist":
        return True
    return fold_species(mon.get("species") or mon.get("name")).startswith("urshifu")


def _move_makes_contact(move_id: str) -> bool | None:
    entry = _showdown_moves().get(fold_species(move_id))
    if not isinstance(entry, dict):
        return None
    flags = entry.get("flags")
    if not isinstance(flags, dict):
        return None
    return bool(flags.get("contact"))


def _hits_through_protect(attacker: dict | None, move_id: str, category: str = "") -> bool:
    if not _unseen_fist(attacker):
        return False
    contact = _move_makes_contact(move_id)
    if contact is None:
        return category == "physical"
    return contact


def _expected_protect_ids(foes: list[dict], observation: dict) -> set[int]:
    """Foes who can see a knockout and whose bot still looks willing to Protect.

    When every live foe is in that set, the discount is dropped. Protect on
    both targets does not make either hit better.
    """
    cached = observation.get("_expected_protect")
    if isinstance(cached, set):
        return cached
    found: set[int] = set()
    if _PROTECT_LOGIC.get(_session_key(observation), "good") == "good":
        skip = _PROTECT_SKIP.get(_session_key(observation), set())
        actives = _live_side(observation)
        flagged: list[tuple[dict, bool]] = []
        for foe in foes:
            if not foe or is_fainted(foe):
                continue
            species = fold_species(foe.get("species") or foe.get("name"))
            likely = False
            if species not in skip and _has_protect(foe):
                likely = any(
                    attacker and not is_fainted(attacker) and _unanswered_ko(attacker, foe, observation)
                    for attacker in actives
                )
            flagged.append((foe, likely))
        if flagged and not all(likely for _, likely in flagged):
            found = {id(foe) for foe, likely in flagged if likely}
    observation["_expected_protect"] = found
    return found


def _score_move(info: dict, target: int, actor: dict, foes: list[dict], observation: dict) -> float:
    move_id = info["move_id"]
    power = info["base_power"]
    if move_id in PROTECT:
        return _score_protect(actor, foes, observation)
    if target < 0 and move_id not in ALLY_BENEFIT:
        return -20
    if _priority_blocked(info, actor, target, foes, observation):
        return -20
    if power <= 0 and move_id not in PERCENT_HP_MOVES:
        return _score_status(info, actor, foes, observation)

    recipients = _recipients(target, foes)
    if not recipients:
        return -15
    category = info["category"]
    power = info["base_power"]
    screens = observation.get("opponent_side_conditions")
    expected = 0.0
    knockouts = 0.0
    weights = _threat_weights(foes)
    for foe in recipients:
        if is_fainted(foe):
            continue
        if _psychic_terrain_blocks(_move_priority(info, actor), foe, observation):
            continue
        stamina_hits = _stamina_multihit_fraction(
            actor, foe, info["move_type"], category, power, info["accuracy"], observation, screens, move_id,
        )
        fraction = _hit_fraction(
            actor, foe, info["move_type"], category, power, info["accuracy"], observation, screens,
            move_id=move_id,
        ) if stamina_hits is None else stamina_hits
        if target == 0 and len([item for item in recipients if not is_fainted(item)]) > 1:
            fraction *= 0.75
        # A multi-hit that fails to knock Stamina out hands it a Defense stage
        # per hit. That move is not allowed.
        if stamina_hits is not None and fraction < 1:
            continue
        if fraction <= 0:
            continue
        weight = weights.get(id(foe), 1.0)
        if id(foe) in _expected_protect_ids(foes, observation) and not _hits_through_protect(actor, move_id, category):
            weight *= PROTECT_CONNECT_FACTOR
        piece = 100 * fraction
        if fraction >= 1:
            knockouts += weight
        elif ability_of(foe) == "stamina":
            # +1 Defense is expensive on a small chip and cheap on a hit that
            # already takes a large share of HP. Super-effective hits pay less,
            # and special hits pay less than physical ones because the new
            # Defense stage does not reduce them.
            effect = effectiveness(info.get("move_type") or "", mon_types(foe))
            if effect > 1:
                rate = 0.22 if category == "physical" else 0.12
            else:
                rate = 0.7 if category == "physical" else 0.4
            piece -= 100 * rate * max(0.0, 1.0 - min(fraction, 1.0))
        expected += piece * weight
    if expected <= 0 and knockouts <= 0:
        return -20
    score = expected + knockouts * 35
    priority = int(info.get("priority") or 0)
    if priority > 0 and _priority_matters(actor, recipients, observation):
        score += 18
    if priority > 0 and move_id != "fakeout":
        # Aqua Jet and the other priority hits are what still land when a
        # normal attack would be spent on a Pokémon that is already fainted.
        lost = _faint_chance_before_move(actor, 0, foes, observation) - _faint_chance_before_move(
            actor, priority, foes, observation
        )
        if lost > 0:
            score += PRIORITY_SURVIVAL_BONUS * lost
    if move_id == "fakeout":
        # Fake Out only connects on the turn the user enters, which is turn 1
        # for anything that led. Later in the battle it fails. On that turn the
        # flinch also removes the target's strongest hit into our side.
        if int(observation.get("turn") or 1) <= 1:
            score += 95
            for foe in recipients:
                if not is_fainted(foe):
                    score += _fake_out_prevented(actor, foe, priority, observation)
        else:
            score -= 60
    # The damage only happens if this Pokémon is still in when the move acts.
    if score > 0:
        score *= 1.0 - _faint_chance_before_move(
            actor, int(info.get("priority") or 0), foes, observation
        )
    return score + _check_aim_bonus(actor, recipients, foes, observation)


def _flinch_blocked(mon: dict | None) -> bool:
    """Inner Focus and Shield Dust stop flinches. Covert Cloak stops Fake Out's flinch."""
    if not mon:
        return False
    if ability_of(mon) in {"innerfocus", "shielddust"}:
        return True
    return item_of(mon) == "covertcloak"


def _strongest_hit(attacker: dict, defender: dict | None, observation: dict) -> tuple[float, int]:
    """Damage fraction and priority of this attacker's hardest move into the defender."""
    screens = (observation or {}).get("side_conditions")
    best_fraction = 0.0
    best_priority = 0
    for move in moves_for(attacker):
        move_id = str(move.get("id") or move.get("name") or "")
        category = str(move.get("category") or "")
        move_priority = int(move.get("priority") or 0)
        if _priority_fails_against(move_priority, defender, observation):
            continue
        fraction = _hit_fraction(
            attacker,
            defender,
            str(move.get("type") or ""),
            category,
            float(move.get("base_power") or 0),
            float(move.get("accuracy") or 1),
            observation,
            screens,
            move_id=move_id,
        )
        if fraction > best_fraction:
            best_fraction = fraction
            best_priority = move_priority
    return best_fraction, best_priority


def _fake_out_prevented(actor: dict, foe: dict, fake_priority: int, observation: dict) -> float:
    """Attack score of the hit Fake Out flinches away.

    The fraction is capped at one bar of HP. A knockout adds the same 35 a
    knockout adds on our own attacks. A faster move of equal or higher priority
    still lands, and a Pokémon that cannot flinch loses nothing.
    """
    if _flinch_blocked(foe):
        return 0.0
    allies = [mon for mon in _live_side(observation) if not is_fainted(mon)]
    if actor and not is_fainted(actor) and all(ally is not actor for ally in allies):
        allies.append(actor)
    best = 0.0
    for ally in allies:
        fraction, move_priority = _strongest_hit(foe, ally, observation)
        if fraction <= 0:
            continue
        if not _our_side_acts_first(actor, fake_priority, foe, move_priority, observation):
            continue
        piece = 100 * min(fraction, 1.0)
        if fraction >= 1:
            piece += 35
        best = max(best, piece)
    return best


def _recipients(target: int, foes: list[dict]) -> list[dict]:
    if target == 0:
        return [foe for foe in foes if foe]
    if target == 1:
        return [foes[0]] if foes else []
    if target == 2:
        return [foes[1]] if len(foes) > 1 else []
    return []


def _move_hits_both_foes(move: dict) -> bool:
    target = fold_species(move.get("target"))
    if target in {"alladjacent", "alladjacentfoes", "all"}:
        return True
    move_id = fold_species(move.get("id") or move.get("name"))
    return move_id in SPREAD_HITS_BOTH


def _trick_room_up(observation: dict) -> bool:
    return "trickroom" in blob(observation.get("fields") or observation.get("field")).replace(" ", "")


def _acts_before(foe: dict, foe_priority: int, actor: dict, actor_priority: int, observation: dict) -> bool:
    """True when this foe's move resolves before the actor's move.

    Higher priority goes first. Inside one priority bracket, the faster
    Pokémon goes first after Tailwind and Choice Scarf. Trick Room reverses
    that speed order. A speed tie does not count as moving first.
    """
    if foe_priority != actor_priority:
        return foe_priority > actor_priority
    ours = speed(actor, side_has(observation.get("side_conditions"), "tailwind"))
    theirs = speed(foe, side_has(observation.get("opponent_side_conditions"), "tailwind"))
    if theirs == ours:
        return False
    if _trick_room_up(observation):
        return theirs < ours
    return theirs > ours


def _preemptive_hit(foe: dict, actor: dict, actor_priority: int, observation: dict) -> tuple[float, bool] | None:
    """Strongest damaging hit from this foe that lands before the actor moves."""
    screens = observation.get("side_conditions")
    best_fraction = 0.0
    best_spread = False
    found = False
    for move in moves_for(foe):
        priority = int(move.get("priority") or 0)
        if _priority_fails_against(priority, actor, observation):
            continue
        if not _acts_before(foe, priority, actor, actor_priority, observation):
            continue
        fraction = _hit_fraction(
            foe,
            actor,
            str(move.get("type") or ""),
            str(move.get("category") or ""),
            float(move.get("base_power") or 0),
            float(move.get("accuracy") or 1),
            observation,
            screens,
            move_id=str(move.get("id") or move.get("name") or ""),
        )
        if fraction > best_fraction:
            found = True
            best_fraction = fraction
            best_spread = _move_hits_both_foes(move)
    if not found or best_fraction <= 0:
        return None
    return best_fraction, best_spread


def _faint_chance_before_move(actor: dict, actor_priority: int, foes: list[dict], observation: dict) -> float:
    """Chance this Pokémon faints before a move of this priority acts.

    Each faster foe is taken to aim a single-target move at one of our live
    Pokémon with equal chance. A spread move always reaches this slot, at the
    doubles 0.75 modifier. A case faints when those hits add up to all of
    this Pokémon's remaining HP. Two faster foes that each need the other
    to finish the KO therefore only faint this slot when both of them aim here.
    """
    if not actor or is_fainted(actor):
        return 1.0
    slots = max(1, len(_live_side(observation)))
    forced = 0.0
    choosers: list[float] = []
    for foe in foes:
        if not foe or is_fainted(foe):
            continue
        hit = _preemptive_hit(foe, actor, actor_priority, observation)
        if hit is None:
            continue
        fraction, spread = hit
        if spread:
            fraction *= 0.75
        fraction = min(fraction, 1.0)
        if spread or slots == 1:
            forced += fraction
        else:
            choosers.append(fraction)
    if forced >= 1.0:
        return 1.0
    if not choosers:
        return 0.0
    chance_to_aim_here = 1.0 / slots
    faint = 0.0
    for mask in range(1 << len(choosers)):
        probability = 1.0
        damage = forced
        for index, fraction in enumerate(choosers):
            if mask & (1 << index):
                probability *= chance_to_aim_here
                damage += fraction
            else:
                probability *= 1.0 - chance_to_aim_here
        if damage >= 1.0:
            faint += probability
    return min(1.0, faint)


def _priority_matters(actor: dict, foes: list[dict], observation: dict) -> bool:
    our_tailwind = side_has(observation.get("side_conditions"), "tailwind")
    foe_tailwind = side_has(observation.get("opponent_side_conditions"), "tailwind")
    our_speed = speed(actor, our_tailwind)
    trick_room = "trickroom" in blob(observation.get("fields") or observation.get("field"))
    for foe in foes:
        if is_fainted(foe):
            continue
        foe_speed = speed(foe, foe_tailwind)
        slower = our_speed > foe_speed if trick_room else our_speed < foe_speed
        if slower:
            return True
    return False


_TURN_HISTORY: dict[tuple[str, int], list[str]] = {}
REPEAT_PROTECT_PENALTY = 140.0


def _remember_turn(session_id: object, action: dict) -> None:
    session = str(session_id or "")
    if not session:
        return
    for slot, key in ((0, "slot_0"), (1, "slot_1")):
        choice = action.get(key) or {}
        move = fold_species(choice.get("move_id")) if choice.get("type") == "move" else ""
        history = _TURN_HISTORY.setdefault((session, slot), [])
        history.append(move)
        del history[:-2]


def _protect_is_repeated(observation: dict, slot: int) -> bool:
    forced = observation.get("_protected_slots")
    if isinstance(forced, list) and slot < len(forced):
        return bool(forced[slot])
    history = _TURN_HISTORY.get((str(observation.get("_session_id") or ""), slot), [])
    if not history:
        return False
    if history[-1] in PROTECT:
        return True
    return bool(observation.get("_endgame")) and any(move in PROTECT for move in history)


def _score_protect(actor: dict, foes: list[dict], observation: dict, slot: int = 0) -> float:
    score = 18.0
    fraction = hp_fraction(actor)
    if fraction < 0.45:
        score += 30
    blocked = False
    punches_through = False
    for foe in foes:
        if is_fainted(foe):
            continue
        threat = _incoming_fraction(foe, actor, observation, blocked_by_protect=True)
        raw = _incoming_fraction(foe, actor, observation)
        if raw > 0 and threat <= 0:
            # Unseen Fist, and anything else that ignores Protect, still lands.
            punches_through = True
            continue
        if threat > 0:
            blocked = True
            score += min(36.0, 70 * threat)
        elif defense_against(actor, foe) < 0.7:
            blocked = True
            score += 16
    if punches_through and not blocked:
        return -20.0
    if _protect_is_repeated(observation, slot):
        # A second Protect in a row usually fails. In a 1v1 it also cannot
        # win the game, so the turn is spent on an attack and a possible miss.
        score -= REPEAT_PROTECT_PENALTY
    return score


def _live_side(observation: dict) -> list[dict]:
    raw = observation.get("active_pokemon") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list):
        return []
    return [mon for mon in raw if isinstance(mon, dict) and not is_fainted(mon)]


def _tailwind_score(actor: dict, foes: list[dict], observation: dict, info: dict) -> float:
    """Prankster Tailwind on turn 1 moves first and doubles the team for four turns.

    The user is often the fast Pokémon. The score follows the partner too: each
    foe that an ally would start to outspeed is worth another 22. Trick Room
    reverses the benefit, and Tailwind that is already up is not clicked again.
    """
    if side_has(observation.get("side_conditions"), "tailwind"):
        return 6.0
    if "trickroom" in blob(observation.get("fields") or observation.get("field")).replace(" ", ""):
        return 4.0
    foe_tailwind = side_has(observation.get("opponent_side_conditions"), "tailwind")
    live_foes = [foe for foe in foes if not is_fainted(foe)]
    allies = _live_side(observation) or ([actor] if actor and not is_fainted(actor) else [])
    flips = 0
    for ally in allies:
        before = speed(ally, False)
        after = speed(ally, True)
        for foe in live_foes:
            foe_speed = speed(foe, foe_tailwind)
            if before < foe_speed < after:
                flips += 1
    score = 36.0 + 22.0 * min(flips, 4)
    prankster = ability_of(actor) == "prankster" or int(info.get("priority") or 0) > 0
    if prankster and int(observation.get("turn") or 1) <= 1:
        score += 80
    elif prankster:
        score += 20
    return score


def _field_text(observation: dict | None) -> str:
    if not observation:
        return ""
    text = blob([
        observation.get("terrain"),
        observation.get("fields"),
        observation.get("field"),
    ])
    return text.replace(" ", "").replace("_", "")


def _psychic_terrain(observation: dict | None) -> bool:
    return "psychicterrain" in _field_text(observation)


def _is_grounded(mon: dict | None) -> bool:
    """A grounded Pokémon can be stopped by Psychic Terrain.

    Flying, Levitate, and Air Balloon are off the ground. Earth Eater stops a
    Ground move and does not lift the Pokémon.
    """
    if not mon or is_fainted(mon):
        return False
    if "flying" in mon_types(mon):
        return False
    if ability_of(mon) == "levitate":
        return False
    if item_of(mon) == "airballoon":
        return False
    return True


def _psychic_terrain_blocks(priority: int, target: dict | None, observation: dict | None) -> bool:
    return priority > 0 and _psychic_terrain(observation) and _is_grounded(target)


def _priority_fails_against(priority: int, target: dict | None, observation: dict | None) -> bool:
    """A priority hit fails when this side blocks it or Psychic Terrain grounds the target."""
    if priority <= 0 or not target or is_fainted(target):
        return False
    blockers = [target]
    blockers.extend(_live_side(observation or {}))
    if any(mon and not is_fainted(mon) and ability_of(mon) in PRIORITY_BLOCK for mon in blockers):
        return True
    return _psychic_terrain_blocks(priority, target, observation)


def _move_priority(info: dict, actor: dict | None) -> int:
    priority = int(info.get("priority") or 0)
    if ability_of(actor) == "prankster" and float(info.get("base_power") or 0) <= 0:
        priority += 1
    return priority


def _priority_blocked(info: dict, actor: dict | None, target: int, foes: list[dict], observation: dict | None = None) -> bool:
    """Priority aimed at a foe fails under Armor Tail or Psychic Terrain.

    Armor Tail, Queenly Majesty, and Dazzling stop every priority move aimed
    at that side. Psychic Terrain stops one aimed at a grounded Pokémon.
    Tailwind, Protect, and Trick Room are not aimed at a foe, so they still go up.
    """
    priority = _move_priority(info, actor)
    if priority <= 0:
        return False
    power = float(info.get("base_power") or 0)
    aims_at_foe = target in (1, 2) or (target == 0 and power > 0)
    if not aims_at_foe:
        return False
    if any(not is_fainted(foe) and ability_of(foe) in PRIORITY_BLOCK for foe in foes):
        return True
    if not _psychic_terrain(observation):
        return False
    recipients = [foe for foe in _recipients(target, foes) if foe and not is_fainted(foe)]
    return bool(recipients) and all(_is_grounded(foe) for foe in recipients)


def _fainted_allies(attacker: dict | None, observation: dict | None) -> int:
    if not attacker or not observation:
        return 0
    species = fold_species(attacker.get("species") or attacker.get("name"))

    def collect(keys: tuple[str, ...]) -> list[dict]:
        found = []
        for key in keys:
            raw = observation.get(key) or []
            if isinstance(raw, dict):
                raw = list(raw.values())
            if not isinstance(raw, list):
                continue
            found.extend(entry for entry in raw if isinstance(entry, dict))
        return found

    ours = collect(("active_pokemon", "team", "your_roster"))
    theirs = collect(("opponent_active_pokemon", "opponent_active", "opponent_team", "opponent_roster"))
    our_names = {fold_species(mon.get("species") or mon.get("name")) for mon in ours}
    pool = ours if species in our_names else theirs
    seen: set[str] = set()
    count = 0
    for mon in pool:
        key = fold_species(mon.get("species") or mon.get("name"))
        if not key or key == species or key in seen:
            continue
        seen.add(key)
        if is_fainted(mon):
            count += 1
    return min(5, count)


def _overlord_multiplier(attacker: dict | None, observation: dict | None) -> float:
    if ability_of(attacker) != "supremeoverlord":
        return 1.0
    return 1.0 + 0.1 * _fainted_allies(attacker, observation)


def _score_status(info: dict, actor: dict, foes: list[dict], observation: dict) -> float:
    move_id = info["move_id"]
    our_tailwind = side_has(observation.get("side_conditions"), "tailwind")
    foe_tailwind = side_has(observation.get("opponent_side_conditions"), "tailwind")
    our_speed = speed(actor, our_tailwind)
    slower = any(speed(foe, foe_tailwind) > our_speed for foe in foes if not is_fainted(foe))
    if move_id == "tailwind":
        return _tailwind_score(actor, foes, observation, info)
    if move_id in SPEED_CONTROL:
        return 42 if slower else 8
    if move_id in NEEDS_ALLY and len(_live_side(observation)) <= 1:
        # No partner is on the field. The pair search also drops this when the
        # other slot stays empty, including when this score was computed first.
        return -20
    if move_id in REDIRECT:
        return 30
    if move_id in HELPING:
        return 24
    if move_id in SETUP:
        return 26 if hp_fraction(actor) > 0.7 else 6
    return 7


def _synergy(first: dict, second: dict) -> float:
    bonus = 0.0
    ids = {_folded_move(first), _folded_move(second)}
    # Two Tailwinds set the same field. One of the moves does nothing.
    if _folded_move(first) == "tailwind" and _folded_move(second) == "tailwind":
        bonus -= 250
    powers = [
        (first.get("info") or {}).get("base_power", 0) if first["kind"] == "move" else 0,
        (second.get("info") or {}).get("base_power", 0) if second["kind"] == "move" else 0,
    ]
    if ids & PROTECT and max(powers) > 0:
        bonus += 16
    if ids & HELPING and max(powers) > 0:
        bonus += 20
    if "fakeout" in ids and max(powers) > 0:
        bonus += 12
    if (
        first["kind"] == "move"
        and second["kind"] == "move"
        and first.get("target", 0) > 0
        and first.get("target") == second.get("target")
    ):
        bonus += 8
    if first["kind"] == "switch" and second["kind"] == "switch":
        bonus -= 8
    return bonus


def _friendly_fire(choice: dict, ally: dict | None, observation: dict) -> float:
    if choice["kind"] != "move" or is_fainted(ally):
        return 0.0
    info = choice.get("info") or {}
    move_id = info.get("move_id")
    hits_ally = (choice.get("target") == 0 and move_id in ALLY_HIT_SPREAD) or (
        (choice.get("target") or 0) < 0 and info.get("base_power", 0) > 0 and move_id not in ALLY_BENEFIT
    )
    if not hits_ally:
        return 0.0
    if info.get("move_type") == "ground" and _ignores_ground(ally):
        return 0.0
    if effectiveness(info.get("move_type") or "", mon_types(ally)) == 0:
        return 0.0
    return _spread_chip(info, ally, observation)


def _spread_chip(info: dict, ally: dict, observation: dict) -> float:
    category = info.get("category") or "physical"
    attack_key = "atk" if category == "physical" else "spa"
    defense_key = "def" if category == "physical" else "spd"
    actor = info.get("_actor") or {}
    effect = effectiveness(info.get("move_type") or "", mon_types(ally))
    stab = 1.5 if info.get("move_type") in mon_types(actor) else 1.0
    raw = ((2 * 50 / 5 + 2) * (info.get("base_power") or 0) * battle_stat(actor, attack_key) / max(battle_stat(ally, defense_key), 1)) / 50 + 2
    damage = raw * stab * effect * weather_multiplier(info.get("move_type") or "", observation.get("weather")) * (info.get("accuracy") or 1)
    return 100 * damage / hp_remaining(ally)


def _ignores_ground(mon: dict | None) -> bool:
    if not mon:
        return False
    if "flying" in mon_types(mon):
        return True
    return ability_of(mon) in {"levitate", "eartheater"} or item_of(mon) == "airballoon"


def _stamina_hit_schedule(move_id: str) -> list[tuple[float, bool]]:
    """Each hit's power scale, and whether that hit is a critical hit.

    A 2–5 hit move is checked at five hits, because that is the roll that
    gives Stamina five Defense stages. Surging Strikes is three critical hits.
    """
    folded = fold_species(move_id)
    if folded == "surgingstrikes":
        return [(1.5, True), (1.5, True), (1.5, True)]
    if folded in {"iciclespear", "scaleshot", "bulletseed", "rockblast", "pinmissile", "tailslap"}:
        return [(1.0, False)] * 5
    return []


def _multi_hit_multiplier(move_id: str, attacker: dict | None) -> float:
    """Turns a one-hit catalog power into the hits this card actually deals.

    Surging Strikes is always three hits and always a critical hit. Loaded Dice
    makes a 2–5 hit move strike 4 or 5 times; without it the average is 3.
    """
    folded = fold_species(move_id)
    if folded == "surgingstrikes":
        return 3 * 1.5
    if folded in {"iciclespear", "scaleshot", "bulletseed", "rockblast", "pinmissile", "tailslap"}:
        return 4.5 if item_of(attacker) == "loadeddice" else 3
    return 1.0


def _attack_defense_stats(move_id: str, category: str) -> tuple[str, str, bool]:
    """Return the attacker's stat, the defender's stat, and whether the attack stat is the target's.

    Body Press uses the user's Defense, including boosts from Stamina. Psyshock,
    Psystrike, and Secret Sword are special attacks that hit Defense. Foul Play
    uses the target's Attack.
    """
    folded = fold_species(move_id)
    if folded == "bodypress":
        return "def", "def", False
    if folded in {"psyshock", "psystrike", "secretsword"}:
        return "spa", "def", False
    if folded == "foulplay":
        return "atk", "def", True
    if category == "special":
        return "spa", "spd", False
    return "atk", "def", False


def _hit_fraction(
    attacker: dict | None,
    defender: dict | None,
    move_type: str,
    category: str,
    power: float,
    accuracy: float,
    observation: dict | None,
    screens: object,
    move_id: str = "",
    power_scale: float | None = None,
    crit: bool = False,
) -> float:
    """Estimated damage as a fraction of the defender's remaining HP."""
    if fold_species(move_id) in PERCENT_HP_MOVES:
        return 0.5 * max(0.0, min(1.0, accuracy)) * _overlord_multiplier(attacker, observation)
    if not attacker or is_fainted(defender) or power <= 0:
        return 0.0
    if category not in {"physical", "special"}:
        physical = battle_stat(attacker, "atk") / max(1.0, battle_stat(defender, "def"))
        special = battle_stat(attacker, "spa") / max(1.0, battle_stat(defender, "spd"))
        category = "physical" if physical >= special else "special"
    attack_stat, defense_stat, uses_target_attack = _attack_defense_stats(move_id, category)
    attack_source = defender if uses_target_attack else attacker
    attack = battle_stat(attack_source, attack_stat)
    ability = ability_of(attacker)
    guts = ability == "guts" and item_of(attacker) == "flameorb"
    if attack_stat == "atk" and not uses_target_attack and ability in {"hugepower", "purepower"}:
        attack *= 2
    if attack_stat == "atk" and not uses_target_attack and guts:
        attack *= 1.5
    if attack_stat == "atk" and not uses_target_attack and ability_of(defender) == "intimidate":
        stage = boost_stage(attack_source or {}, "atk")
        if stage > -6:
            # Intimidate drops Attack one stage from wherever it already is.
            attack *= stage_multiplier(stage - 1) / stage_multiplier(stage)
    used_power = power * 1.5 if ability == "technician" and power <= 60 else power
    if guts and fold_species(move_id) == "facade":
        used_power *= 2
    used_power *= _multi_hit_multiplier(move_id, attacker) if power_scale is None else power_scale
    effect = effectiveness(move_type, mon_types(defender))
    if move_type == "ground" and _ignores_ground(defender):
        effect = 0
    if ability_of(defender) in TYPE_IMMUNE.get(move_type, ()):
        effect = 0
    if effect == 0:
        return 0.0
    defense = battle_stat(defender, defense_stat)
    if crit:
        # A critical hit ignores the defender's positive stages in the stat it hits.
        stage = boost_stage(defender, defense_stat)
        if stage > 0:
            defense /= stage_multiplier(stage)
    defense *= _defense_item_multiplier(item_of(defender), "physical" if defense_stat == "def" else "special")
    stab = 1.5 if move_type and move_type in mon_types(attacker) else 1.0
    if stab > 1 and ability == "adaptability":
        stab = 2.0
    weather = weather_multiplier(move_type, (observation or {}).get("weather"))
    screen = screen_multiplier("physical" if defense_stat == "def" else category, screens)
    raw = ((2 * 50 / 5 + 2) * used_power * attack / max(defense, 1)) / 50 + 2
    damage = raw * stab * effect * weather * screen * accuracy
    damage *= _offense_item_multiplier(item_of(attacker), move_type, category, effect, attack_stat)
    damage *= _overlord_multiplier(attacker, observation)
    return damage / hp_remaining(defender)


def _stamina_multihit_fraction(
    attacker: dict | None,
    defender: dict | None,
    move_type: str,
    category: str,
    power: float,
    accuracy: float,
    observation: dict | None,
    screens: object,
    move_id: str,
) -> float | None:
    """Damage fraction of a multi-hit move into Stamina, or None when that rule does not apply.

    Each hit that fails to knock the target out raises Defense by one stage
    before the next hit. The returned total is at least 1 only when the
    sequence still knocks out after those boosts.
    """
    schedule = _stamina_hit_schedule(move_id)
    if not schedule or ability_of(defender) != "stamina" or not defender:
        return None
    stage = boost_stage(defender, "def")
    dealt = 0.0
    for scale, crit in schedule:
        staged = dict(defender)
        boosts = dict(defender.get("boosts") or {})
        boosts["def"] = stage
        staged["boosts"] = boosts
        dealt += _hit_fraction(
            attacker, staged, move_type, category, power, accuracy, observation, screens,
            move_id=move_id, power_scale=scale, crit=crit,
        )
        if dealt >= 1:
            return dealt
        stage = min(6, stage + 1)
    return dealt


def _incoming_fraction(
    attacker: dict,
    defender: dict | None,
    observation: dict,
    *,
    blocked_by_protect: bool = False,
) -> float:
    screens = (observation or {}).get("side_conditions")
    best = 0.0
    for move in moves_for(attacker):
        move_id = str(move.get("id") or move.get("name") or "")
        category = str(move.get("category") or "")
        if blocked_by_protect and _hits_through_protect(attacker, move_id, category):
            continue
        priority = int(move.get("priority") or 0)
        if _priority_fails_against(priority, defender, observation):
            continue
        best = max(best, _hit_fraction(
            attacker,
            defender,
            str(move.get("type") or ""),
            category,
            float(move.get("base_power") or 0),
            float(move.get("accuracy") or 1),
            observation,
            screens,
            move_id=move_id,
        ))
    return best


def _pressure(mon: dict | None, foes: list[dict], observation: dict) -> float:
    if not mon:
        return 0.0
    live = [foe for foe in foes if not is_fainted(foe)]
    if not live:
        return 0.0
    return max(_incoming_fraction(foe, mon, observation) for foe in live)


def _folded_move(choice: dict) -> str:
    info = choice.get("info") or {}
    return str(info.get("move_id") or fold_species(choice.get("move_id")))


def _choice_key(choice: dict) -> tuple:
    order = {"move": 0, "switch": 1, "pass": 2}
    return (
        order.get(choice["kind"], 9),
        choice.get("move_id") or "",
        int(choice.get("target") or 0),
        choice.get("species") or "",
    )


def _choice_payload(choice: dict) -> dict:
    if choice["kind"] == "move":
        return {"type": "move", "move_id": choice["move_id"], "target": int(choice["target"])}
    if choice["kind"] == "switch":
        return {"type": "switch", "species": choice["species"]}
    return {"type": "pass"}


def _turn_summary(action: dict) -> str:
    parts = []
    for label, slot in (("Slot A", action["slot_0"]), ("Slot B", action["slot_1"])):
        if slot["type"] == "move":
            parts.append(f"{label} uses {slot['move_id']} at target {slot['target']}")
        elif slot["type"] == "switch":
            parts.append(f"{label} switches to {slot['species']}")
        else:
            parts.append(f"{label} passes")
    return ". ".join(parts) + "."


def _attach_actor(choice: dict, actor: dict | None) -> None:
    if choice["kind"] == "move" and choice.get("info") is not None and actor:
        choice["info"]["_actor"] = actor
