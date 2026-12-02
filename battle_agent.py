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
# Spread moves that also hit the ally, used when cache/moves.json is missing.
# Most other target-0 attacks hit only the two foes.
ALLY_HIT_SPREAD = {
    "earthquake", "magnitude", "bulldoze", "surf", "discharge", "sludgewave",
    "lavaplume", "boomburst", "explosion", "selfdestruct", "paraboliccharge",
    "brutalswing", "petalblizzard", "mistyexplosion", "sparklingaria",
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
# Abilities that turn the user's Normal-type moves into this type at 1.2x power.
ATE_ABILITIES = {"pixilate": "fairy", "aerilate": "flying", "refrigerate": "ice", "galvanize": "electric"}
# The middle of Showdown's 85-100% damage roll.
DAMAGE_ROLL = 0.925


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
# Power is the listed base power times the user's remaining HP. All three are spreads.
USER_HP_POWER = {
    "eruption": ("fire", "special", 150.0),
    "waterspout": ("water", "special", 150.0),
    "dragonenergy": ("dragon", "special", 150.0),
}
# Power rises as the user's HP falls. A chip that does not knock them out makes the next hit harder.
LOW_HP_POWER = {
    "flail": ("normal", "physical"),
    "reversal": ("fighting", "physical"),
}
# Turns the missing HP is assumed to keep cutting that move. The HP stays down.
HP_CUT_TURNS = 2.0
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


def _listed_moves(raw: object, *, keep_status: bool = False) -> list[dict]:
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
        if not record:
            continue
        if float(record.get("base_power") or 0) <= 0 and key not in PERCENT_HP_MOVES and not keep_status:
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


def _type_effect(move_id: str, move_type: str, defender_types: list[str]) -> float:
    """Type chart multiplier for this move, including Freeze-Dry's hit on Water."""
    effect = effectiveness(move_type, defender_types)
    if fold_species(move_id) == "freezedry" and "water" in (defender_types or ["normal"]):
        # The chart has Ice at 0.5x into Water; Freeze-Dry is 2x there instead.
        effect *= 4
    return effect


def _move_as_used(attacker: dict | None, move_id: str, move_type: str, power: float, observation: dict | None) -> tuple[str, float]:
    """Type and power the move really has for this user in the current weather.

    Weather Ball doubles and takes the weather's type. Pixilate, Aerilate,
    Refrigerate, and Galvanize turn a Normal move into their type at 1.2x.
    """
    if fold_species(move_id) == "weatherball":
        weather = blob((observation or {}).get("weather"))
        for words, typing in ((("sun", "desolate"), "fire"), (("rain", "primordial"), "water"), (("sand",), "rock"), (("snow", "hail"), "ice")):
            if any(word in weather for word in words):
                return typing, power * 2
        return move_type, power
    changed = ATE_ABILITIES.get(ability_of(attacker))
    if changed and move_type == "normal":
        return changed, power * 1.2
    return move_type, power


def _move_effect(attacker: dict | None, move: dict, defender_types: list[str]) -> float:
    """Type chart multiplier of a listed move from this attacker, outside of weather."""
    move_id = str(move.get("id") or move.get("name") or "")
    move_type, _ = _move_as_used(attacker, move_id, str(move.get("type") or ""), float(move.get("base_power") or 0), None)
    return _type_effect(move_id, move_type, defender_types)


def _move_target(move_id: object) -> str:
    """Showdown's target class for a move, such as ``alladjacent``, or blank when unknown."""
    entry = _showdown_moves().get(fold_species(move_id))
    if not isinstance(entry, dict):
        return ""
    return fold_species(entry.get("target"))


def _hits_partner(move_id: object) -> bool:
    """A target-0 attack that also strikes our other active Pokémon."""
    target = _move_target(move_id)
    if target:
        return target == "alladjacent"
    return fold_species(move_id) in ALLY_HIT_SPREAD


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


def battle_stat(mon: dict | None, stat: str, *, ignore_stages: bool = False) -> float:
    if not mon:
        return float(level_50_stat(80))
    if ignore_stages and mon.get("boosts"):
        mon = dict(mon)
        mon["boosts"] = {}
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


# Always hit in rain. The catalog accuracy is the dry number.
RAIN_ACCURACY = {"hurricane", "thunder", "bleakwindstorm"}
CHOICE_ITEMS = {"choiceband", "choicespecs", "choicescarf"}
# Wide Guard blocks every spread into that side for the turn.


def _weather_text(observation: dict | None) -> str:
    return blob((observation or {}).get("weather"))


def _rain_up(observation: dict | None) -> bool:
    return "rain" in _weather_text(observation)


def _sand_up(observation: dict | None) -> bool:
    return "sand" in _weather_text(observation)


def _field_accuracy(move_id: str, accuracy: float, observation: dict | None) -> float:
    """Hurricane, Thunder, and Bleakwind Storm do not miss in rain."""
    if fold_species(move_id) in RAIN_ACCURACY and _rain_up(observation):
        return 1.0
    return accuracy


def _sand_chip(mon: dict | None, observation: dict | None) -> float:
    """Sandstorm removes 1/16 of a Pokémon that is not immune to it."""
    if not mon or is_fainted(mon) or not _sand_up(observation):
        return 0.0
    if any(typing in mon_types(mon) for typing in ("rock", "ground", "steel")):
        return 0.0
    if ability_of(mon) in {"overcoat", "magicguard"} or item_of(mon) == "safetygoggles":
        return 0.0
    return 1.0 / 16.0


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


def _turn_number(observation: dict | None) -> int:
    return int((observation or {}).get("turn") or 1)


# Session -> (turn our Tailwind was clicked, last turn it is still up). The
# platform sometimes omits the side condition, and a second Tailwind does nothing.
_OUR_TAILWIND: dict[str, tuple[int, int]] = {}
# Session whose Tailwind click could have been flinched. It stays unconfirmed
# until a later observation actually shows the side condition.
_TAILWIND_EXPOSED: set[str] = set()
# Session -> (turn our Trick Room was clicked, last turn it is still up).
# Clicking it again removes the field, and the platform sometimes omits it.
_OUR_TRICK_ROOM: dict[str, tuple[int, int]] = {}
# Session -> Trick Room was up, so Tailwind stays illegal while a setter lives.
_ROOM_SEEN: set[str] = set()


def _lists_conditions_without(conditions: object, name: str) -> bool:
    """The side's conditions are listed, and this one is not among them."""
    if not conditions or not isinstance(conditions, (list, dict)):
        return False
    return not side_has(conditions, name)


def _side_reports_absent(conditions: object, name: str) -> bool:
    """True when this report includes the side and the condition is not on it.

    A missing value is not a report: the platform sometimes leaves the list
    out. An empty list is a report that nothing is up.
    """
    if not isinstance(conditions, (list, dict)):
        return False
    return not side_has(conditions, name)


def _forget_our_tailwind(session: str) -> None:
    _OUR_TAILWIND.pop(session, None)
    _TAILWIND_EXPOSED.discard(session)


def _tailwind_up(observation: dict | None, *, opponent: bool = False) -> bool:
    """True when Tailwind is already active for this side.

    Our own click is remembered for the three turns after it, unless the
    observation lists our side conditions without Tailwind: then it failed,
    for example because Fake Out flinched the user. A click that Fake Out
    could flinch is not remembered either, until an observation shows Tailwind.
    """
    if not observation:
        return False
    key = "opponent_side_conditions" if opponent else "side_conditions"
    conditions = observation.get(key)
    session = _session_key(observation)
    if side_has(conditions, "tailwind"):
        if not opponent and session:
            _TAILWIND_EXPOSED.discard(session)
        return True
    if opponent:
        return False
    remembered = _OUR_TAILWIND.get(session)
    if not remembered:
        return False
    clicked, last = remembered
    if not clicked < _turn_number(observation) <= last:
        return False
    if _side_reports_absent(conditions, "tailwind") or session in _TAILWIND_EXPOSED:
        _forget_our_tailwind(session)
        return False
    return True


# (session, "us"|"foe", slot) -> {turn: species that occupied the slot when the turn was chosen}.
# Fake Out works when this species was not there on the previous turn.
_OCCUPANTS: dict[tuple, dict[int, str]] = {}
# Session -> (turn, slots that were fainted and replaced). Only those slots are held next turn.
_FREE_SWITCH_TURN: dict[str, tuple[int, set[int]]] = {}
# Larger than the weather-setter switch and a strong attacker's value gap.
BENCH_STAY = 1500.0
# Session -> screen id -> (turn it was clicked, last turn it is still up).
_OUR_SCREENS: dict[str, dict[str, tuple[int, int]]] = {}


def _note_occupants(observation: dict, actives: list, foes: list) -> None:
    """Remember who was on the field when this turn was chosen.

    A switch is recorded as the Pokémon that left, not the one that came in,
    so the new Pokémon's first action next turn still has Fake Out.
    """
    session = _session_key(observation)
    if not session:
        return
    turn = _turn_number(observation)
    for side, mons in (("us", actives), ("foe", foes)):
        for slot, mon in enumerate(list(mons)[:2]):
            species = "" if not mon or is_fainted(mon) else _species_key(mon)
            history = _OCCUPANTS.setdefault((session, side, slot), {})
            history[turn] = species
            for old in sorted(history)[:-3]:
                del history[old]


def _find_slot(observation: dict, mon: dict | None, side: str) -> int | None:
    species = _species_key(mon)
    if not species:
        return None
    keys = ("active_pokemon",) if side == "us" else ("opponent_active_pokemon", "opponent_active")
    for key in keys:
        raw = (observation or {}).get(key) or []
        if isinstance(raw, dict):
            raw = list(raw.values())
        if not isinstance(raw, list):
            continue
        for index, entry in enumerate(raw):
            if isinstance(entry, dict) and _species_key(entry) == species and not is_fainted(entry):
                return index
    return None


def _note_free_switch(observation: dict, actives: list, action: dict) -> None:
    """Remember which fainted slots were replaced."""
    session = _session_key(observation)
    if not session:
        return
    replaced = set()
    for index, key in enumerate(("slot_0", "slot_1")):
        choice = action.get(key) or {}
        active = actives[index] if index < len(actives) else None
        if choice.get("type") == "switch" and is_fainted(active):
            replaced.add(index)
    if replaced:
        _FREE_SWITCH_TURN[session] = (_turn_number(observation), replaced)


def _replaced_slots(observation: dict | None) -> set[int]:
    """Slots that came in after a knockout on the previous turn."""
    noted = _FREE_SWITCH_TURN.get(_session_key(observation))
    if not noted:
        return set()
    turn, slots = noted
    if _turn_number(observation) != turn + 1:
        return set()
    return slots


def _replacement_pivot(first: dict, second: dict, actives: list) -> bool:
    """A free replacement and a switch by the Pokémon that is still in.

    The fainted slot is choosing who comes in. The partner switching at the
    same time sends the other bench Pokémon in immediately.
    """
    replaced = False
    partner_left = False
    for choice, active in zip((first, second), actives):
        if choice.get("kind") != "switch":
            continue
        if is_fainted(active):
            replaced = True
        else:
            partner_left = True
    return replaced and partner_left


def _partner_must_leave(
    first: dict,
    second: dict,
    actives: list,
    foes: list[dict],
    observation: dict,
    bench: dict,
) -> bool:
    """The living partner is knocked out where it stands, and the switch is not."""
    for choice, active in zip((first, second), actives):
        if choice.get("kind") != "switch" or not active or is_fainted(active):
            continue
        incoming = bench.get(fold_species(choice.get("species"))) or {"species": choice.get("species")}
        if _pressure(active, foes, observation) >= 1 and _pressure(incoming, foes, observation) < 0.85:
            return True
    return False


def _fake_out_ready(observation: dict | None, actor: dict | None, *, slot: int | None = None, side: str = "us") -> bool:
    """Fake Out connects on the first turn this Pokémon can act after it enters."""
    if not actor or is_fainted(actor):
        return False
    if _turn_number(observation) <= 1:
        return True
    # Our side only clicks Fake Out on turn 1. A later switch-in was still
    # taking it, and the move does not flinch once that Pokémon has acted.
    if side == "us":
        return False
    session = _session_key(observation)
    if not session:
        return False
    if slot is None:
        slot = _find_slot(observation or {}, actor, side)
    if slot is None:
        return False
    history = _OCCUPANTS.get((session, side, slot)) or {}
    turn = _turn_number(observation)
    earlier = [past for past in history if past < turn]
    if not earlier:
        return False
    return history[max(earlier)] != _species_key(actor)


def _note_our_screens(observation: dict, actives: list, action: dict) -> None:
    session = _session_key(observation)
    if not session:
        return
    turn = _turn_number(observation)
    stored = _OUR_SCREENS.setdefault(session, {})
    for slot, key in ((0, "slot_0"), (1, "slot_1")):
        choice = action.get(key) or {}
        move = fold_species(choice.get("move_id")) if choice.get("type") == "move" else ""
        if move not in {"reflect", "lightscreen", "auroraveil"}:
            continue
        user = actives[slot] if slot < len(actives) else None
        # Light Clay makes a screen last eight turns. The turn it is set counts.
        duration = 8 if item_of(user) == "lightclay" else 5
        stored[move] = (turn, turn + duration - 1)


def _screen_up(observation: dict | None, name: str) -> bool:
    if not observation:
        return False
    if side_has(observation.get("side_conditions"), name):
        return True
    remembered = (_OUR_SCREENS.get(_session_key(observation)) or {}).get(name)
    if not remembered:
        return False
    clicked, last = remembered
    if not clicked < _turn_number(observation) <= last:
        return False
    return not _lists_conditions_without(observation.get("side_conditions"), name)


def _fake_out_could_flinch(observation: dict, user: dict | None, foes: list) -> bool:
    """True when an opposing Fake Out would act before Tailwind and flinch this user."""
    if not user or is_fainted(user) or _flinch_blocked(user):
        return False
    if _priority_fails_against(3, user, observation):
        return False
    our_priority = _move_priority(
        {"move_id": "tailwind", "move_type": "flying", "base_power": 0, "priority": 0},
        user,
        observation,
    )
    for foe in foes:
        if not foe or is_fainted(foe) or _immobilized(foe):
            continue
        if not _mon_has_move(foe, "fakeout") or not _fake_out_ready(observation, foe, side="foe"):
            continue
        if 3 > our_priority:
            return True
    return False


def _note_our_tailwind(observation: dict, actives: list, foes: list, action: dict) -> None:
    session = _session_key(observation)
    if not session:
        return
    clicks = []
    for slot, key in enumerate(("slot_0", "slot_1")):
        choice = action.get(key) or {}
        if choice.get("type") == "move" and fold_species(choice.get("move_id")) == "tailwind":
            user = actives[slot] if slot < len(actives) else None
            clicks.append(_fake_out_could_flinch(observation, user, foes))
    if not clicks:
        return
    # Tailwind lasts the turn it is set and the three after it.
    turn = _turn_number(observation)
    _OUR_TAILWIND[session] = (turn, turn + 3)
    if all(clicks):
        _TAILWIND_EXPOSED.add(session)
    else:
        _TAILWIND_EXPOSED.discard(session)


def _note_our_trick_room(observation: dict, action: dict) -> None:
    session = _session_key(observation)
    if not session:
        return
    used = any(
        (action.get(key) or {}).get("type") == "move"
        and fold_species((action.get(key) or {}).get("move_id")) == "trickroom"
        for key in ("slot_0", "slot_1")
    )
    if used:
        # Trick Room lasts five turns. The four turns after the click still have it.
        turn = _turn_number(observation)
        _OUR_TRICK_ROOM[session] = (turn, turn + 4)


def _outspeeds(mine: float, theirs: float, observation: dict | None) -> bool:
    """True when the first speed moves first in one priority bracket. Ties do not."""
    if mine == theirs:
        return False
    if _trick_room_up(observation or {}):
        return mine < theirs
    return mine > theirs


def speed(mon: dict | None, tailwind: bool) -> float:
    value = battle_stat(mon, "spe")
    if item_of(mon) == "choicescarf":
        value *= 1.5
    if tailwind:
        value *= 2
    if _major_status(mon) == "par":
        value *= 0.5
    return value


_STATUS_NAMES = {
    "brn": "brn", "burn": "brn", "burned": "brn",
    "par": "par", "paralysis": "par", "paralyzed": "par",
    "slp": "slp", "sleep": "slp", "asleep": "slp",
    "frz": "frz", "freeze": "frz", "frozen": "frz",
    "psn": "psn", "poison": "psn", "poisoned": "psn",
    "tox": "tox", "toxic": "tox",
}


def _major_status(mon: dict | None) -> str:
    """Non-volatile status: brn, par, slp, frz, psn, or tox."""
    if not isinstance(mon, dict):
        return ""
    raw = mon.get("status")
    if isinstance(raw, dict):
        raw = raw.get("id") or raw.get("name") or ""
    if raw in (None, "", "none", "healthy"):
        raw = ""
    if not raw and isinstance(mon.get("condition"), str):
        parts = mon["condition"].split()
        if len(parts) >= 2:
            raw = parts[-1]
    return _STATUS_NAMES.get(fold_species(raw), "")


def _statused(mon: dict | None) -> bool:
    """A major status, or a Flame Orb that will burn the holder."""
    return bool(_major_status(mon)) or item_of(mon) == "flameorb"


def _is_burned(mon: dict | None) -> bool:
    if _major_status(mon) == "brn":
        return True
    return item_of(mon) == "flameorb" and not _major_status(mon)


def _guts_active(mon: dict | None) -> bool:
    return ability_of(mon) == "guts" and _statused(mon)


def _immobilized(mon: dict | None) -> bool:
    """Sleep and freeze skip the turn, so this Pokémon is not a threat."""
    return _major_status(mon) in {"slp", "frz"}


def _at_full_hp(mon: dict | None) -> bool:
    return bool(mon) and not is_fainted(mon) and hp_fraction(mon) >= 0.999


def _move_entry(move_id: object) -> dict:
    entry = _showdown_moves().get(fold_species(move_id))
    return entry if isinstance(entry, dict) else {}


def _move_flags(move_id: object) -> dict:
    flags = _move_entry(move_id).get("flags") or {}
    return flags if isinstance(flags, dict) else {}


def _powder_immune(mon: dict | None) -> bool:
    if not mon:
        return False
    if "grass" in mon_types(mon):
        return True
    return ability_of(mon) == "overcoat" or item_of(mon) == "safetygoggles"


def _burn_immune(mon: dict | None) -> bool:
    if "fire" in mon_types(mon):
        return True
    return ability_of(mon) in {"flashfire", "wellbakedbody", "waterveil", "waterbubble", "thermalexchange", "goodasgold"}


def _paralysis_immune(mon: dict | None) -> bool:
    types = mon_types(mon)
    if "electric" in types or "ground" in types:
        return True
    return ability_of(mon) in {"limber", "voltabsorb", "lightningrod", "motordrive"}


def offense_against(mon: dict, foe: dict) -> float:
    moves = moves_for(mon)
    if moves:
        return max(_move_effect(mon, move, mon_types(foe)) for move in moves)
    types = mon_types(mon)
    if not types:
        return 1.0
    return max(effectiveness(attacking, mon_types(foe)) for attacking in types)


def defense_against(mon: dict, foe: dict) -> float:
    moves = moves_for(foe)
    if moves:
        hit = max(_move_effect(foe, move, mon_types(mon)) for move in moves)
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
    well they take a hit back. At most one setup or support Pokémon is
    brought, and the attackers are split between frail heavy hitters and
    tanky steady damage when the draft has both. When the opponent has
    Archaludon and we drafted a special attacker that chunks it, that
    attacker is one of the four. The two leads are the pair
    with the best of those matchups, with a smaller push toward higher Speed.
    A pair that has shared a squad in at least 80 recorded games is led ahead
    of a merely better type matchup. A bulky attacker that the rest of the
    six cannot one-shot adds its one or two answers to the four.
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
    answers = _preview_answers(mons, foes)
    group_size = min(4, len(mons))
    lead_size = min(2, group_size)
    allowed = _preview_groups(mons, group_size)
    allowed = _keep_archaludon_answer(allowed, mons, foes, group_size)
    index_of = {id(mon): index for index, mon in enumerate(mons)}
    for group in allowed:
        indexes = tuple(index_of[id(mon)] for mon in group)
        for lead_indexes in combinations(indexes, lead_size):
            leads = tuple(mons[index] for index in lead_indexes)
            score = _lineup_score(group, leads, foes, answers)
            rank = lead_indexes + indexes
            if best is None or score > best[0] or (score == best[0] and rank < best[1]):
                best = (score, rank, group, leads)
    assert best is not None
    _, _, group, leads = best
    lead_names = {id(mon) for mon in leads}
    bring = [mon["species"] for mon in leads] + [mon["species"] for mon in group if id(mon) not in lead_names]
    lead_ids = [mon["species"] for mon in leads]
    return {"type": "select_lineup", "bring": bring, "leads": lead_ids}


# A neutral hit of about this much is a real attacker, not a support Pokémon.
PREVIEW_OFFENSE = 0.34
# Field setup and team support. Protect is not here: almost every set carries it.
# A stat-boosting attacker is not support either. Thunder Wave on an attacker is not.
PREVIEW_SUPPORT = {
    "tailwind", "trickroom",
    "followme", "ragepowder",
    "helpinghand", "coaching",
    "spore", "sleeppowder",
    "reflect", "lightscreen", "auroraveil",
    "wideguard", "quickguard",
    "partingshot",
}
PREVIEW_WEATHER = {"drizzle", "drought", "sandstream", "snowwarning"}
# The smaller of a physical and a special 85-power hit from Attack/Special Attack
# 130. At or above this, the Pokémon is a frail heavy attacker. Below it, the
# Pokémon is tanky steady damage.
PREVIEW_FRAIL = 0.40
# Our best move removes this much of the threat before it counts as an answer.
PREVIEW_CHECK = 0.65
# Two Pokémon this close to a KO means the foe is not a one-answer threat.
PREVIEW_OHKO = 0.85
# Bringing the one answer, then the backup. Larger than a listed flex, so the
# answer replaces that flex and the core stays.
THREAT_ANSWER = 220.0
THREAT_BACKUP = 90.0


def _preview_answers(ours: list[dict], foes: list[dict]) -> list[str]:
    """Up to two species that can hit an attacker the rest of the team cannot.

    The foe has to deal real damage, and one-shotting it has to be hard: at
    most one of our six reaches a real check, and two or more near-KOs means
    it is not this kind of threat. The species are the best answer and one
    backup. A team with no such attacker returns nothing.
    """
    seen: set[str] = set()
    ranked: list[tuple[int, float, list[str]]] = []
    for foe in foes:
        if not foe or is_fainted(foe) or not moves_for(foe):
            continue
        key = fold_species(foe.get("species") or foe.get("name"))
        if not key or key in seen:
            continue
        seen.add(key)
        hits = [(mon, _best_hit_fraction(mon, foe)) for mon in ours]
        if not hits:
            continue
        values = sorted(dealt for _, dealt in hits)
        median = values[len(values) // 2]
        checks = sum(1 for _, dealt in hits if dealt >= PREVIEW_CHECK)
        near = sum(1 for _, dealt in hits if dealt >= PREVIEW_OHKO)
        if near >= 2 or checks >= 3 or median > 0.48:
            continue
        power = _offense_potential(foe) or 0.0
        into_us = [_best_hit_fraction(foe, mon) for mon in ours]
        if power < PREVIEW_OFFENSE and sum(dealt >= 0.5 for dealt in into_us) < 2:
            continue
        counters: list[str] = []
        for mon, dealt in sorted(hits, key=lambda pair: pair[1], reverse=True):
            if dealt < 0.5:
                break
            taken = _best_hit_fraction(foe, mon)
            if dealt >= PREVIEW_CHECK or taken < 1.0:
                counters.append(fold_species(mon.get("species") or mon.get("name")))
            if len(counters) == 2:
                break
        if counters:
            ranked.append((checks, -power, counters))
    ranked.sort()
    picked: list[str] = []
    for _, _, counters in ranked[:2]:
        for name in counters:
            if name not in picked:
                picked.append(name)
            if len(picked) == 2:
                return picked
    return picked


def _threat_bring_bonus(group: tuple[dict, ...], answers: list[str]) -> float:
    if not answers:
        return 0.0
    have = {fold_species(mon.get("species") or mon.get("name")) for mon in group}
    brought = [name for name in answers if name in have]
    if not brought:
        return 0.0
    return THREAT_ANSWER + (THREAT_BACKUP if len(brought) >= 2 else 0.0)


def _preview_move_ids(mon: dict) -> set[str]:
    found = {fold_species(move.get("id") or move.get("name")) for move in _moves_including_status(mon)}
    for move in mon.get("moves") or []:
        if isinstance(move, str) and fold_species(move):
            found.add(fold_species(move))
    return {move for move in found if move}


def _is_setup_support(mon: dict) -> bool:
    """True when this Pokémon's job is to set a field or enable a teammate."""
    if ability_of(mon) in PREVIEW_WEATHER:
        return True
    moves = _preview_move_ids(mon)
    if moves & PREVIEW_SUPPORT:
        return True
    return "fakeout" in moves and ability_of(mon) == "intimidate"


def _preview_bulk(mon: dict) -> float:
    """How much of this Pokémon a plain hit removes. The bulkier side is kept.

    A specially bulky Pokémon with a weak Defense is still the tanky one.
    A frail attacker is hurt on both sides, so the smaller number stays high.
    """
    striker = {
        "species": "striker",
        "types": ["normal"],
        "base_stats": {"hp": 85, "atk": 130, "def": 90, "spa": 130, "spd": 90, "spe": 90},
    }
    plain = dict(mon)
    # Typing is not bulk. A Ghost immunity would otherwise make a frail Pokémon look tanky.
    plain["types"] = ["normal"]
    physical = _hit_fraction(striker, plain, "normal", "physical", 85, 1.0, None, None, move_id="bodyslam")
    special = _hit_fraction(striker, plain, "normal", "special", 85, 1.0, None, None, move_id="triattack")
    return min(physical, special)


def _preview_style(mon: dict) -> str:
    """``support``, ``heavy`` (frail attacker), or ``steady`` (tanky damage)."""
    if _is_setup_support(mon):
        return "support"
    if _preview_bulk(mon) >= PREVIEW_FRAIL:
        return "heavy"
    return "steady"


def _preview_groups(mons: list[dict], group_size: int) -> list[tuple[dict, ...]]:
    """Fours with at most one support Pokémon and both attacker styles.

    A draft that is all one attacker style keeps that style. When a 2–2 or
    2–1 split is impossible, a four that still has one of each is kept. When
    every four has two supports, the cap is dropped so a lineup still exists.
    """
    groups = [tuple(mons[index] for index in indexes) for indexes in combinations(range(len(mons)), group_size)]
    styles = {id(mon): _preview_style(mon) for mon in mons}
    has_heavy = any(style == "heavy" for style in styles.values())
    has_steady = any(style == "steady" for style in styles.values())

    def counts(group: tuple[dict, ...]) -> tuple[int, int, int]:
        values = [styles[id(mon)] for mon in group]
        return values.count("support"), values.count("heavy"), values.count("steady")

    capped = [group for group in groups if counts(group)[0] <= 1]
    pool = capped or groups

    def mixed(group: tuple[dict, ...], *, even: bool) -> bool:
        _support, heavy, steady = counts(group)
        if not (has_heavy and has_steady):
            return True
        if heavy == 0 or steady == 0:
            return False
        if even and abs(heavy - steady) > 1:
            return False
        return True

    even = [group for group in pool if mixed(group, even=True)]
    if even:
        return even
    both = [group for group in pool if mixed(group, even=False)]
    return both or pool


def _keep_archaludon_answer(
    groups: list[tuple[dict, ...]],
    mons: list[dict],
    foes: list[dict],
    group_size: int,
) -> list[tuple[dict, ...]]:
    """Keep fours that bring a special attacker into an opposing Archaludon.

    The support cap stays. The even attacker split is dropped only when that
    is the only way to bring the answer. With no such attacker drafted, the
    fours are unchanged.
    """
    if not any(fold_species(foe.get("species") or foe.get("name")) == "archaludon" for foe in foes):
        return groups
    if not any(_is_archaludon_answer(mon) for mon in mons):
        return groups

    def covers(group: tuple[dict, ...]) -> bool:
        return any(_is_archaludon_answer(mon) for mon in group)

    covered = [group for group in groups if covers(group)]
    if covered:
        return covered
    everything = [tuple(mons[index] for index in indexes) for indexes in combinations(range(len(mons)), group_size)]
    covered = [group for group in everything if covers(group)]
    one_support = [group for group in covered if sum(_is_setup_support(mon) for mon in group) <= 1]
    return one_support or covered or groups


def _lineup_score(
    group: tuple[dict, ...],
    leads: tuple[dict, ...],
    foes: list[dict],
    answers: list[str] | None = None,
) -> float:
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
    score += _squad_lineup_bonus(group, leads)
    score += _threat_bring_bonus(group, answers or [])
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


_SQUADS: list | None = None
_SQUADS_LOADED = False


def use_squads(data: list | None) -> None:
    """Use these fours instead of ``squads.csv``. None reads the file again."""
    global _SQUADS, _SQUADS_LOADED
    _SQUADS = data
    _SQUADS_LOADED = data is not None
    _DRAFT_FOCUS.clear()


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
            before = json.dumps(cards, sort_keys=True)
            for key, card in observed.items():
                cards[key] = card if key not in cards else _richer_card(cards[key], card)
            if json.dumps(cards, sort_keys=True) == before and csv_path.exists():
                # Later picks usually show the same pool. Skip rewriting both files.
                return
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
    """Pick the next core piece of a listed squad, or the highest usage score.

    ``squads.csv`` is checked first. A row with at least two core members
    owned or still in the pool is a target, even when the fourth piece was
    never offered. The first core name has to be one of those: it is the
    piece the shell cannot start without, so rain closes when Pelipper is
    gone even if Archaludon and Basculegion remain. The target is the
    unfinished row we already have the most of. A row whose core is all in
    the pool beats one with a broken core, then the fuller row, then the
    better rank. Members that are not in the pool are skipped. Once every
    reachable piece of a row is owned, a different row is not opened from
    nothing, and the record score fills the rest.
    """
    global _LAST_DRAFT_PLAN
    record_draft_pool(state)
    options = _draft_options(state)
    if not options:
        return None
    owned = _our_drafted_species(state)
    foes = _their_drafted_species(state)
    target = _squad_target(options, owned)
    # Stamina makes physical Ground and Fighting worse, so a special attacker
    # that chunks Archaludon is taken once the opponent has it. The mode setter
    # still comes first, and a second answer is not forced.
    answer = _archaludon_answer_card(options, owned, foes)
    if answer is not None and not _mode_setter_pending(target, owned):
        picked = str(answer.get("species") or answer.get("name") or answer["card_id"])
        _LAST_DRAFT_PLAN = f"Opponent drafted Archaludon. Taking {picked}, a special attacker that hits it."
        return {"type": "draft_pick", "card_id": answer["card_id"]}
    if target is not None:
        _LAST_DRAFT_PLAN = _draft_notice(state, owned, foes, target["squad"], target["species"])
        return {"type": "draft_pick", "card_id": target["card"]["card_id"]}
    best_score = None
    best_key = None
    best = None
    legal = {
        fold_species(str(card.get("species") or card.get("name") or ""))
        for card in options
    }
    owned_folded = {fold_species(name) for name in owned}
    held = _owned_mode_squad(owned_folded)
    mode = _framework_mode(held.get("framework") or "") if held is not None else ""
    for card in options:
        species = str(card.get("species") or card.get("name") or "")
        score = _draft_score(species, owned, foes)
        # Archaludon and Basculegion only appear on rain rows. Without Pelipper
        # those rows cannot play, so the record must not start them anyway.
        if _rain_locked(species, owned_folded, legal) or _pelipper_without_attacker(species, owned_folded, legal):
            score -= 1_000_000
        # The listed pieces are gone. Prefer a card that uses the mode we have.
        if mode:
            score += _mode_fit(species, mode)
        key = (score, str(card.get("card_id") or ""))
        if best is None or score > best_score or (score == best_score and key[1] < best_key):
            best_score = score
            best_key = key[1]
            best = card
    if best is None:
        return None
    picked = str(best.get("species") or best.get("name") or best["card_id"])
    _LAST_DRAFT_PLAN = _draft_notice(state, owned, foes, None, picked)
    return {"type": "draft_pick", "card_id": best["card_id"]}


# A special hit that removes this much of Archaludon's HP. Its Special Defense
# is low and Stamina raises Defense, so this is the bar for an easy answer.
ARCH_ANSWER = 0.70


def _archaludon_defender() -> dict:
    return {
        "species": "Archaludon",
        "types": ["steel", "dragon"],
        "ability": "Stamina",
        "base_stats": {"hp": 90, "atk": 105, "def": 130, "spa": 125, "spd": 65, "spe": 85},
    }


def _is_archaludon_answer(mon: dict | None) -> bool:
    """True when a special move chunks Archaludon without feeding Stamina."""
    if not mon or fold_species(mon.get("species") or mon.get("name")) == "archaludon":
        return False
    defender = _archaludon_defender()
    for move in moves_for(mon):
        if str(move.get("category") or "") != "special":
            continue
        removed = _hit_fraction(
            mon,
            defender,
            str(move.get("type") or ""),
            "special",
            float(move.get("base_power") or 0),
            1,
            None,
            None,
            move_id=str(move.get("id") or move.get("name") or ""),
        )
        if removed >= ARCH_ANSWER:
            return True
    return False


def _archaludon_answer_card(options: list[dict], owned: list[str], foes: list[str]) -> dict | None:
    if not any(fold_species(name) == "archaludon" for name in foes):
        return None
    if any(_is_archaludon_answer(_board_mon(name)) for name in owned):
        return None
    answers = [
        card for card in options
        if _is_archaludon_answer(_board_mon(str(card.get("species") or card.get("name") or "")))
    ]
    if not answers:
        return None
    best = None
    best_score = None
    best_id = None
    for card in answers:
        species = str(card.get("species") or card.get("name") or "")
        score = _draft_score(species, owned, foes)
        card_id = str(card.get("card_id") or "")
        if best is None or score > best_score or (score == best_score and card_id < best_id):
            best = card
            best_score = score
            best_id = card_id
    return best


def _mode_setter_pending(target: dict | None, owned: list[str]) -> bool:
    """The squad pick is the setter this shell still cannot start without."""
    if not target:
        return False
    core = target["squad"].get("core") or []
    if not core:
        return False
    setter = fold_species(core[0])
    if setter in {fold_species(name) for name in owned}:
        return False
    return fold_species(target["species"]) == setter


def _squads() -> list[dict]:
    global _SQUADS, _SQUADS_LOADED
    if not _SQUADS_LOADED:
        _SQUADS_LOADED = True
        path = Path(__file__).with_name("squads.csv")
        _SQUADS = _read_squads(path) if path.exists() else []
    return _SQUADS or []


def _read_squads(path: Path) -> list[dict]:
    squads = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            pokemon = [(row.get(f"pokemon_{index}") or "").strip() for index in range(1, 5)]
            pokemon = [name for name in pokemon if name]
            if len(pokemon) != 4:
                continue
            core = [part.strip() for part in (row.get("core") or "").split("|") if part.strip()]
            try:
                rank = int(row.get("rank") or len(squads) + 1)
            except ValueError:
                rank = len(squads) + 1
            squads.append({
                "rank": rank,
                "framework": (row.get("framework") or "").strip(),
                "pokemon": pokemon,
                "core": core,
                "description": (row.get("description") or "").strip(),
            })
    squads.sort(key=lambda squad: squad["rank"])
    return squads


# Session id -> the squad dict we are building. Used only for the draft console.
_DRAFT_FOCUS: dict[str, dict] = {}
_LAST_DRAFT_PLAN = ""


def _draft_order(squad: dict) -> list[str]:
    """Core members first, in the core column's order, then the other names."""
    members = list(squad.get("pokemon") or [])
    by_fold = {fold_species(name): name for name in members}
    ordered = []
    seen = set()
    for name in squad.get("core") or []:
        key = fold_species(name)
        if key in by_fold and key not in seen:
            ordered.append(by_fold[key])
            seen.add(key)
    for name in members:
        key = fold_species(name)
        if key not in seen:
            ordered.append(name)
            seen.add(key)
    return ordered


def _rain_locked(species: str, owned: set[str], legal: set[str]) -> bool:
    """True when every listed team that uses this card is rain, and Pelipper is gone.

    The rain rows cannot function without Pelipper. A card that also fits a
    sand, sun, Trick Room, or Tailwind row is still draftable.
    """
    if "pelipper" in owned or "pelipper" in legal:
        return False
    key = fold_species(species)
    rows = [
        squad for squad in _squads()
        if any(fold_species(name) == key for name in squad.get("pokemon") or [])
    ]
    if not rows:
        return False
    return all(_framework_mode(squad.get("framework") or "") == "rain" for squad in rows)


# The cards Pelipper's record is actually standing in for. Without one of them,
# rain has a setter and nothing that uses the rain.
RAIN_ATTACKERS = {"archaludon", "basculegion", "urshifurapidstrike"}


def _pelipper_without_attacker(species: str, owned: set[str], legal: set[str]) -> bool:
    """Pelipper's games come from Archaludon, Basculegion, and Urshifu.

    The record is not a reason to take Pelipper once every one of those
    attackers is gone.
    """
    if fold_species(species) != "pelipper":
        return False
    return not (RAIN_ATTACKERS & (owned | legal))


def _framework_mode(framework: str) -> str:
    text = framework.lower()
    if "trick room" in text:
        return "trickroom"
    if text.startswith("rain"):
        return "rain"
    if text.startswith("sun"):
        return "sun"
    if text.startswith("sand"):
        return "sand"
    if "tailwind" in text:
        return "tailwind"
    return ""


def _squad_speed(squad: dict) -> str:
    """The speed setup that lets this team's attackers move, besides Trick Room."""
    if "tailwind" in squad.get("framework", "").lower() or _framework_mode(squad.get("framework") or "") == "sand":
        return "tailwind"
    return ""


def _squad_target(options: list[dict], owned: list[str]) -> dict | None:
    """The next card of the squad we are building, when one can still be reached.

    A row is open when its first core name, the mode setter, is owned or
    still legal. Rain also needs Archaludon, Basculegion, or
    Urshifu-Rapid-Strike, because Pelipper alone does not make rain. A
    second core piece is no longer required: Farigiraf alone is still Trick
    Room, and Tornadus alone is still Tailwind. A fuller core beats a
    setter with nothing beside it, then the better rank. A flex that is not
    in this pool is skipped. Once a finished row is owned, a different mode
    is not opened from nothing.
    """
    owned_folded = {fold_species(name) for name in owned}
    legal = {
        fold_species(str(card.get("species") or card.get("name") or ""))
        for card in options
    }
    finished = False
    candidates = []
    for squad in _squads():
        order = _draft_order(squad)
        folded = [fold_species(name) for name in order]
        reachable = [key in owned_folded or key in legal for key in folded]
        core = [fold_species(name) for name in (squad.get("core") or squad.get("pokemon") or [])]
        if not core or (core[0] not in owned_folded and core[0] not in legal):
            continue
        mode = _framework_mode(squad.get("framework") or "")
        if mode == "rain" and not (RAIN_ATTACKERS & (owned_folded | legal)):
            continue
        core_reachable = sum(1 for key in core if key in owned_folded or key in legal)
        if core_reachable < 1 or not any(reachable):
            continue
        have = sum(1 for key in folded if key in owned_folded)
        missing = next(
            (name for name, key in zip(order, folded) if key not in owned_folded and key in legal),
            None,
        )
        if missing is None:
            if have >= len(folded) or have >= 2:
                finished = True
            continue
        candidates.append((
            have,
            core_reachable == len(core) and bool(core),
            core_reachable,
            sum(reachable),
            -squad["rank"],
            squad,
            missing,
        ))
    if not candidates:
        return None
    have, _ready, _core, _total, _rank, squad, missing = max(candidates)
    if have == 0 and owned_folded and finished:
        return None
    want = fold_species(missing)
    for card in options:
        species = str(card.get("species") or card.get("name") or "")
        if fold_species(species) == want and card.get("card_id"):
            return {"card": card, "squad": squad, "species": species or missing}
    return None


def _draft_notice(state: dict, owned: list[str], foes: list[str], squad: dict | None, picked: str) -> str:
    """What team this pick is for, and whether the opponent forced a change."""
    session = str(state.get("session_id") or "")
    owned_folded = {fold_species(name) for name in owned}
    if not owned_folded:
        _DRAFT_FOCUS.pop(session, None)
        previous = None
    else:
        previous = _DRAFT_FOCUS.get(session)
    if squad is None:
        held = previous if _owns_mode(previous, owned_folded) else _owned_mode_squad(owned_folded)
        text = _draft_fallback_text(held, owned_folded, foes, picked)
        if held is not None:
            _DRAFT_FOCUS[session] = held
        else:
            _DRAFT_FOCUS.pop(session, None)
        return text
    core = ", ".join(squad.get("core") or squad.get("pokemon") or [])
    if previous is None:
        text = f"Prioritizing {squad['framework']}. Core: {core}. Taking {picked}."
    elif previous.get("rank") == squad.get("rank"):
        text = f"Staying on {squad['framework']}. Core: {core}. Taking {picked}."
    else:
        members = previous.get("pokemon") or []
        complete = bool(members) and all(fold_species(name) in owned_folded for name in members)
        if complete:
            text = (
                f"{previous.get('framework')} is complete. "
                f"Next open team is {squad['framework']}. Core: {core}. Taking {picked}."
            )
        else:
            taken = _taken_by_opponent(previous, owned_folded, foes)
            reason = (
                f"Opponent took {', '.join(taken)}, so {previous.get('framework')} cannot be finished. "
                if taken
                else f"{previous.get('framework')} cannot be finished. "
            )
            text = f"{reason}Switching to {squad['framework']}. Core: {core}. Taking {picked}."
    _DRAFT_FOCUS[session] = squad
    return text


def _owns_mode(squad: dict | None, owned: set[str]) -> bool:
    """True when this row's setter is owned, so the battle still has that mode.

    Rain is the exception already used in the draft: Pelipper without a rain
    attacker is not a rain team.
    """
    if not squad or not owned:
        return False
    core = squad.get("core") or squad.get("pokemon") or []
    if not core or fold_species(core[0]) not in owned:
        return False
    if _framework_mode(squad.get("framework") or "") == "rain" and not (RAIN_ATTACKERS & owned):
        return False
    return True


def _owned_mode_squad(owned: set[str]) -> dict | None:
    """The best-ranked listed row whose setter we already drafted."""
    best = None
    best_key = None
    for squad in _squads():
        if not _owns_mode(squad, owned):
            continue
        overlap = sum(1 for name in squad.get("pokemon") or [] if fold_species(name) in owned)
        key = (overlap, -squad["rank"])
        if best_key is None or key > best_key:
            best_key = key
            best = squad
    return best


def _draft_fallback_text(previous: dict | None, owned_folded: set[str], foes: list[str], picked: str) -> str:
    if previous is None:
        return f"No listed team can be finished from this pool. Choosing {picked} by its record."
    members = previous.get("pokemon") or []
    if members and all(fold_species(name) in owned_folded for name in members):
        return f"{previous.get('framework')} is complete. Choosing {picked} by its record."
    taken = _taken_by_opponent(previous, owned_folded, foes)
    held = f"Staying on {previous.get('framework')}. Choosing {picked} by its record."
    if taken:
        return f"Opponent took {', '.join(taken)}. {held}"
    return held


def _taken_by_opponent(squad: dict, owned_folded: set[str], foes: list[str]) -> list[str]:
    foe_folded = {fold_species(name) for name in foes}
    taken = []
    for name in squad.get("pokemon") or []:
        key = fold_species(name)
        if key in foe_folded and key not in owned_folded:
            taken.append(name)
    return taken


def _best_squad_in(names: list[str]) -> dict | None:
    """The best-ranked listed four whose members are all in this group."""
    have = {fold_species(name) for name in names}
    best = None
    for squad in _squads():
        if all(fold_species(name) in have for name in squad.get("pokemon") or []):
            if best is None or squad["rank"] < best["rank"]:
                best = squad
    return best


def _lineup_squad(group: tuple[dict, ...]) -> tuple[dict | None, bool]:
    """The team this four is playing, and whether the four matches that row exactly.

    An exact row wins. Otherwise a row whose whole core is in the four still
    counts, so Tornadus, Chien-Pao, and Dragonite stay a Tailwind team when
    the fourth Pokémon is not Iron Hands. The fuller row wins, then the rank.
    """
    names = [str(mon.get("species") or "") for mon in group]
    exact = _best_squad_in(names)
    if exact is not None:
        return exact, True
    have = {fold_species(name) for name in names}
    best = None
    best_key = None
    for squad in _squads():
        core = squad.get("core") or []
        if len(core) < 2 or not all(fold_species(name) in have for name in core):
            continue
        overlap = sum(1 for name in squad.get("pokemon") or [] if fold_species(name) in have)
        key = (overlap, -squad["rank"])
        if best_key is None or key > best_key:
            best_key = key
            best = squad
    return best, False


def _tailwind_lead(group: tuple[dict, ...], squad: dict) -> str:
    """The Pokémon that should click Tailwind, preferring Prankster or Gale Wings.

    Dragonite also learns Tailwind on the Tailwind row. The priority setter
    leads, and the earlier name on the row breaks a tie between two of those.
    """
    order = [fold_species(name) for name in (squad.get("pokemon") or [])]
    holders = [mon for mon in group if _mon_has_move(mon, "tailwind")]

    def sort_key(mon: dict) -> tuple[int, int]:
        first = 0 if ability_of(mon) in {"prankster", "galewings"} else 1
        key = fold_species(mon.get("species"))
        place = order.index(key) if key in order else 99
        return (first, place)

    if not holders:
        return ""
    return fold_species(min(holders, key=sort_key).get("species"))


def _battle_plan(observation: dict | None) -> dict | None:
    """The listed team on our side, and the setup its attackers are waiting on.

    The first core name is the setter. Rain, sun, and sand want that Pokémon
    on the field. Trick Room wants Trick Room before the attackers move.
    Tailwind, including sand's Talonflame and rain's Tornadus row, wants
    Tailwind. A side whose whole core is present has that plan even when the
    flex Pokémon is not the one on the row.
    """
    if not observation:
        return None
    bench = tuple(_our_bench(observation).values())
    squad, _exact = _lineup_squad(bench)
    partial = False
    if squad is None:
        # The listed core was never finished. The setter we did draft is still
        # the mode, so the battle sets Trick Room, Tailwind, or the weather.
        squad = _owned_mode_squad({fold_species(mon.get("species")) for mon in bench})
        partial = squad is not None
    if squad is None:
        return None
    core = squad.get("core") or squad.get("pokemon") or []
    mode = _framework_mode(squad.get("framework") or "")
    return {
        "squad": squad,
        "mode": mode,
        "setter": core[0] if core else "",
        "speed": _squad_speed(squad),
        "framework": squad.get("framework") or "",
        "partial": partial,
    }


def _mon_move_ids(mon: dict | None) -> set[str]:
    """Move ids on this Pokémon and on its card, including status moves."""
    if not mon:
        return set()
    found = {
        fold_species(move.get("id") or move.get("name"))
        for move in _moves_including_status(mon)
    }
    found |= _card_move_ids(str(mon.get("species") or mon.get("name") or ""))
    found.discard("")
    return found


def _opponent_party(observation: dict | None) -> list[dict]:
    """Their brought Pokémon. Actives are last so the copy on the field keeps its HP."""
    if not observation:
        return []
    return _party(observation, (
        "opponent_team",
        "opponent_roster",
        "opponent_pokemon",
        "opponent_active_pokemon",
        "opponent_active",
    ))


def _weather_mode(mon: dict | None) -> str:
    field = _SWITCH_FIELDS.get(ability_of(mon))
    if field and field[0] == "weather":
        return field[1]
    return ""


def _first_holder(party: list[dict], observation: dict, predicate) -> str:
    """A living Pokémon that does this job, preferring one that is on the field."""
    active = {
        _species_key(mon)
        for mon in (observation.get("opponent_active_pokemon") or observation.get("opponent_active") or [])
        if isinstance(mon, dict)
    }
    holders = [mon for mon in party if predicate(mon) and not is_fainted(mon)]
    for mon in holders:
        if _species_key(mon) in active:
            return str(mon.get("species") or mon.get("name") or "")
    if not holders:
        return ""
    return str(holders[0].get("species") or holders[0].get("name") or "")


def _opponent_plan(observation: dict | None) -> dict | None:
    """The opponent's mode, from a listed four or from the setup they actually have.

    A brought four that matches ``squads.csv`` uses that row, the same way our
    side does. Otherwise Trick Room on any of their Pokémon is Trick Room, a
    weather ability is that weather, and Tailwind with neither is a Tailwind
    team. Rain or sand that also has Tailwind keeps the weather as the mode
    and Tailwind as its speed, matching our own rows.
    """
    if not observation:
        return None
    party = _opponent_party(observation)
    if not party:
        return None
    squad = _best_squad_in([str(mon.get("species") or "") for mon in party])
    if squad is not None:
        core = squad.get("core") or squad.get("pokemon") or []
        return {
            "mode": _framework_mode(squad.get("framework") or ""),
            "speed": _squad_speed(squad),
            "setter": core[0] if core else "",
            "framework": squad.get("framework") or "",
            "party": party,
        }
    trick = _first_holder(party, observation, lambda mon: "trickroom" in _mon_move_ids(mon))
    wind = _first_holder(party, observation, lambda mon: "tailwind" in _mon_move_ids(mon))
    weather = ""
    weather_setter = ""
    for mon in party:
        if is_fainted(mon):
            continue
        found = _weather_mode(mon)
        if found:
            weather = found
            weather_setter = str(mon.get("species") or mon.get("name") or "")
            break
    if trick:
        return {"mode": "trickroom", "speed": "", "setter": trick, "framework": "", "party": party}
    if weather:
        return {
            "mode": weather,
            "speed": "tailwind" if wind else "",
            "setter": weather_setter,
            "framework": "",
            "party": party,
        }
    if wind:
        return {"mode": "tailwind", "speed": "tailwind", "setter": wind, "framework": "", "party": party}
    return None


def _deny_species(theirs: dict, observation: dict, kind: str) -> str:
    """Who uses this setup. A listed Trick Room or weather row can fall back to its setter."""
    party = theirs.get("party") or []
    if kind == "trickroom":
        found = _first_holder(party, observation, lambda mon: "trickroom" in _mon_move_ids(mon))
    elif kind == "tailwind":
        found = _first_holder(party, observation, lambda mon: "tailwind" in _mon_move_ids(mon))
    else:
        found = _first_holder(party, observation, lambda mon: _weather_mode(mon) == kind)
    if found:
        return fold_species(found)
    if kind == "tailwind" and theirs.get("mode") != "tailwind":
        # Rain Tailwind's first core name is Pelipper, not Tornadus.
        return ""
    if kind == theirs.get("mode") or (kind == "tailwind" and theirs.get("mode") == "tailwind"):
        return fold_species(theirs.get("setter"))
    return ""


def _setup_to_stop(observation: dict | None) -> dict | None:
    """The opponent setup to deny, and the Pokémon that uses it.

    Trick Room into Tailwind favors Trick Room when both finish. Tailwind
    doubles the fast side, and Trick Room then moves the slow side first, so
    the Trick Room side sets its own room and does not spend a turn stopping
    Tailwind. A Tailwind, rain, sun, or sand side stops that Trick Room,
    because the same two fields leave its attackers moving last. A side that
    is not Trick Room also stops Tailwind. Two Trick Room sides want the same
    field, so neither spends the turn stopping the other. Different weather
    is stopped while ours is down. A setup that is already up is left alone.
    """
    if not observation:
        return None
    cached = observation.get("_setup_stop", False)
    if cached is not False:
        return cached
    ours = _battle_plan(observation)
    theirs = _opponent_plan(observation)
    result = None
    if theirs:
        our_mode = (ours or {}).get("mode") or ""
        their_mode = theirs["mode"]
        stop_room = their_mode == "trickroom" and our_mode != "trickroom" and not _trick_room_up(observation)
        # Their Tailwind under our Trick Room is the matchup we want to finish.
        stop_wind = (
            theirs["speed"] == "tailwind"
            and not (our_mode == "trickroom" and their_mode != "trickroom")
            and not _tailwind_up(observation, opponent=True)
        )
        if stop_room:
            species = _deny_species(theirs, observation, "trickroom")
            if species:
                result = {"kind": "trickroom", "species": species}
        if result is None and stop_wind:
            species = _deny_species(theirs, observation, "tailwind")
            if species:
                result = {"kind": "tailwind", "species": species}
        if (
            result is None
            and ours
            and our_mode in {"rain", "sun", "sand", "snow"}
            and their_mode in {"rain", "sun", "sand", "snow"}
            and their_mode != our_mode
            and not _field_already_up(observation, "weather", our_mode)
        ):
            species = _deny_species(theirs, observation, their_mode)
            if species:
                result = {"kind": their_mode, "species": species}
    observation["_setup_stop"] = result
    return result


def _is_setup_target(foe: dict | None, observation: dict) -> bool:
    deny = _setup_to_stop(observation)
    return bool(deny and foe and not is_fainted(foe) and _species_key(foe) == deny["species"])


def _torkoal_room_aim(actor: dict, recipients: list[dict], foes: list[dict], observation: dict) -> float:
    """Hit their Torkoal, unless a knockout would stop Trick Room from going up.

    Before the room is up, removing the setter is the way to stop Eruption.
    A hit that cannot do that, and any hit once the room is up, goes to
    Torkoal, because that is the move the room is for. A Trick Room side of
    our own wants the room too, so it cuts Torkoal instead of the setter.
    """
    if not any(foe and _species_key(foe) == "torkoal" for foe in recipients):
        return 0.0
    theirs = _opponent_plan(observation)
    if not theirs or theirs.get("mode") != "trickroom":
        return 0.0
    party = theirs.get("party") or []
    if not any(_species_key(mon) == "torkoal" and not is_fainted(mon) for mon in party):
        return 0.0
    ours = _battle_plan(observation)
    if _trick_room_up(observation) or (ours and ours.get("mode") == "trickroom"):
        return TORKOAL_ROOM_HIT
    setter_name = fold_species(_deny_species(theirs, observation, "trickroom") or theirs.get("setter") or "")
    setter = next((foe for foe in foes if foe and _species_key(foe) == setter_name and not is_fainted(foe)), None)
    if setter and actor and _our_hit_kos(actor, setter, observation):
        return 0.0
    return TORKOAL_ROOM_HIT


def _setup_pressure(move_id: str, recipients: list[dict], observation: dict, *, flinch: bool) -> float:
    """Extra value for hitting the setter of a setup this side should stop."""
    if not any(_is_setup_target(foe, observation) for foe in recipients):
        return 0.0
    if move_id == "fakeout":
        setters = [foe for foe in recipients if _is_setup_target(foe, observation)]
        if flinch and setters and not _flinch_blocked(setters[0]):
            return SETUP_FLINCH
        return 0.0
    return SETUP_HIT


def _setup_status_bonus(move_id: str, foe: dict | None, observation: dict) -> float:
    if move_id not in {"taunt", "spore", "sleeppowder", "hypnosis"}:
        return 0.0
    if not _is_setup_target(foe, observation):
        return 0.0
    return SETUP_STATUS


def _setup_priority(setter: dict, kind: str) -> int:
    """Priority of the move that completes this setup, including Prankster and Gale Wings."""
    if kind == "trickroom":
        info = {"move_id": "trickroom", "move_type": "psychic", "base_power": 0, "priority": -7}
    elif kind == "tailwind":
        info = {"move_id": "tailwind", "move_type": "flying", "base_power": 0, "priority": 0}
    else:
        return 0
    return _move_priority(info, setter, None)


def _choice_stops_setup(choice: dict, actor: dict | None, foes: list[dict], observation: dict, deny: dict) -> bool:
    """True when this choice keeps that setup from finishing this turn."""
    if choice.get("kind") != "move" or not actor or is_fainted(actor):
        return False
    move = _folded_move(choice)
    target = int(choice.get("target") or 0)
    setters = [foe for foe in _recipients(target, foes) if _species_key(foe) == deny["species"] and not is_fainted(foe)]
    if not setters:
        return False
    setter = setters[0]
    info = choice.get("info") or {"move_id": move, "base_power": 0, "priority": 0}
    if move == "fakeout":
        if _priority_blocked(info, actor, target, foes, observation):
            return False
        return _fake_out_ready(observation, actor, slot=int(choice.get("slot") or 0)) and not _flinch_blocked(setter)
    if move in {"taunt", "spore", "sleeppowder", "hypnosis"}:
        return not _status_blocked(actor, move, setter, observation)
    power = float(info.get("base_power") or 0)
    if power <= 0:
        return False
    screens = observation.get("opponent_side_conditions")
    fraction = _hit_fraction(
        actor,
        setter,
        str(info.get("move_type") or ""),
        str(info.get("category") or ""),
        power,
        1.0,
        observation,
        screens,
        move_id=move,
    )
    if fraction < 1:
        return False
    # A knockout stops the setup only when it lands before the setup move.
    # Trick Room is -7, so an attack does. Prankster Tailwind goes first.
    return not _acts_before(setter, _setup_priority(setter, deny["kind"]), actor, _move_priority(info, actor, observation), observation)


def _tailwind_into_their_room(
    first: dict,
    second: dict,
    actor_a: dict | None,
    actor_b: dict | None,
    foes: list[dict],
    observation: dict,
) -> float:
    """Tailwind loses when an opposing Trick Room is going up and nobody is stopping it."""
    deny = _setup_to_stop(observation)
    if not deny or deny["kind"] != "trickroom":
        return 0.0
    if "tailwind" not in {_folded_move(first), _folded_move(second)}:
        return 0.0
    if _choice_stops_setup(first, actor_a, foes, observation, deny) or _choice_stops_setup(second, actor_b, foes, observation, deny):
        return 0.0
    return TAILWIND_INTO_ROOM


def _mon_has_move(mon: dict, move_id: str) -> bool:
    species = str(mon.get("species") or mon.get("name") or "")
    if _knows_move(species, move_id):
        return True
    for move in mon.get("moves") or []:
        if fold_species(move if isinstance(move, str) else (move.get("id") or move.get("name"))) == move_id:
            return True
    return False


def _squad_lineup_bonus(group: tuple[dict, ...], leads: tuple[dict, ...]) -> float:
    """Bring a listed team, and lead the Pokémon the mode is waiting on.

    A better-ranked four beats a worse one that happens to match the preview
    better. A finished core is still that team when the flex is different, at
    a bonus 40 below the exact row. Trick Room leads the setter with Follow
    Me, Rage Powder, or Fake Out. Tailwind and sand lead the Tailwind user,
    Prankster or Gale Wings ahead of a backup such as Dragonite. Rain and sun
    lead the first core name with the next one.
    """
    squad, exact = _lineup_squad(group)
    if squad is None:
        # No finished core. Leading the setter we do have is still the setup.
        held = _owned_mode_squad({fold_species(mon.get("species")) for mon in group})
        if held is None:
            return 0.0
        setter = _tailwind_lead(group, held) if _squad_speed(held) == "tailwind" else ""
        if not setter:
            core = held.get("core") or held.get("pokemon") or []
            setter = fold_species(core[0]) if core else ""
        names = {fold_species(mon.get("species")) for mon in group}
        bonus = 140.0 if setter and setter in {fold_species(mon.get("species")) for mon in leads} else 0.0
        # The redirector is the second support, so it stays home. The slow
        # attackers are still who this Trick Room setter brings.
        if setter and setter in names and _framework_mode(held.get("framework") or "") == "trickroom":
            bonus += _trick_room_flex(group, setter)
        return bonus
    # Rank 21 is the last step of the 20-point ladder. Later flex rows stay
    # above an unlisted four, and the setter bonus still separates them.
    bonus = max(80.0, 500.0 - 20.0 * squad["rank"])
    if not exact:
        bonus = max(60.0, bonus - 40.0)
    lead_names = {fold_species(mon.get("species")) for mon in leads}
    core = squad.get("core") or squad.get("pokemon") or []
    setter = ""
    if _squad_speed(squad) == "tailwind":
        setter = _tailwind_lead(group, squad)
    if not setter:
        setter = fold_species(core[0]) if core else ""
    if setter and setter in lead_names:
        bonus += 140.0
    mode = _framework_mode(squad.get("framework") or "")
    if mode == "trickroom":
        support = ""
        for move_id in ("followme", "ragepowder", "fakeout"):
            for mon in group:
                if _mon_has_move(mon, move_id):
                    support = fold_species(mon.get("species"))
                    break
            if support:
                break
        if support and support in lead_names:
            bonus += 100.0
        # Torkoal Protects while the setter clicks Trick Room. Eruption is the
        # next turn, at full HP, so that pair leads ahead of Follow Me.
        if "torkoal" in lead_names and setter in lead_names:
            bonus += 200.0
        # The flex is who attacks once the room is up. A base Speed of 50 or
        # less is the attacker the room moves first. A base Speed of 110 or
        # more moves last, so it stays on the bench while this four is the plan.
        bonus += _trick_room_flex(group, setter)
    else:
        dealer = ""
        for name in list(core) + list(squad.get("pokemon") or []):
            key = fold_species(name)
            if key and key != setter and key in {fold_species(mon.get("species")) for mon in group}:
                dealer = key
                break
        if dealer and dealer in lead_names:
            bonus += 70.0
    return bonus


# One slow attacker beside a Trick Room core. Two of them clear the 220 for
# bringing an ice answer, and the rank gap that prefers a thinner row.
TR_FLEX = 150.0


def _trick_room_flex(group: tuple[dict, ...], setter: str) -> float:
    """Slow damage dealers gain. Very fast ones lose. The setter is the setup."""
    total = 0.0
    for mon in group:
        if fold_species(mon.get("species")) == setter:
            continue
        if moves_for(mon) == [] and (mon.get("moves") or mon.get("known_moves")):
            continue
        spe = base_stat(mon, "spe")
        if spe <= 50:
            total += TR_FLEX
        elif spe >= 110:
            total -= TR_FLEX
    return total


def _mode_setter_switch(incoming: dict | None, observation: dict | None) -> float:
    """Bring the weather setter back when this team's weather is down."""
    plan = _battle_plan(observation)
    if not incoming or not plan or plan["mode"] not in {"rain", "sun", "sand"}:
        return 0.0
    if _species_key(incoming) != fold_species(plan["setter"]):
        return 0.0
    if _field_already_up(observation, "weather", plan["mode"]):
        return 0.0
    if not _weather_benefits_us(observation, plan):
        return 0.0
    # Larger than a strong attacker waiting on the bench, so the setter is the
    # switch that gets made while the weather is down.
    return 580.0


def _setup_switch_penalty(current: dict | None, incoming: dict | None, observation: dict | None) -> float:
    """A core piece stays in while its setup is still down.

    Switching out the setter or the redirector loses to Trick Room and Follow
    Me. Switching out a core attacker loses to that attack. Bringing the
    weather setter in is the exception, so Pelipper can replace Archaludon
    when rain is down.
    """
    plan = _battle_plan(observation)
    if not plan or not current or not incoming:
        return 0.0
    if _species_key(incoming) == fold_species(plan["setter"]):
        return 0.0
    mode = plan["mode"]
    if mode == "trickroom":
        pending = not _trick_room_up(observation or {})
        helps = not _trick_room_helps_them(observation, plan)
    elif plan["speed"] == "tailwind":
        pending = not _tailwind_up(observation)
        helps = _tailwind_benefits_us(observation, plan)
    elif mode in {"rain", "sun", "sand"}:
        pending = not _field_already_up(observation, "weather", mode)
        helps = _weather_benefits_us(observation, plan)
    else:
        pending = False
        helps = True
    if not pending or not helps:
        return 0.0
    if hp_fraction(current) < 0.35:
        return 0.0
    core = {fold_species(name) for name in (plan["squad"].get("core") or [])}
    if _species_key(current) not in core:
        return 0.0
    # Bigger than a Guts attacker waiting on the bench, so the core piece stays
    # and uses Trick Room, Follow Me, Tailwind, or its attack.
    return 1000.0


def _setter_double_switch_penalty(first: dict, second: dict, observation: dict | None) -> float:
    """One partner brings the weather setter. The other one attacks."""
    plan = _battle_plan(observation)
    if not plan or plan["mode"] not in {"rain", "sun", "sand"}:
        return 0.0
    if _field_already_up(observation, "weather", plan["mode"]):
        return 0.0
    if not _weather_benefits_us(observation, plan):
        return 0.0
    setter = fold_species(plan["setter"])
    incoming = {fold_species(first.get("species")), fold_species(second.get("species"))}
    if setter not in incoming:
        return 0.0
    return 500.0


def _setup_redirect(plan: dict, observation: dict) -> bool:
    """Follow Me or Rage Powder is the turn that lets the attackers move safely."""
    if plan["mode"] == "trickroom":
        return not _trick_room_up(observation) and not _trick_room_helps_them(observation, plan)
    if plan["mode"] in {"rain", "sun", "sand"}:
        return _turn_number(observation) <= 1 and _weather_benefits_us(observation, plan)
    return False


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
    score += _deny_bonus(species, foes or [])
    score += _role_bonus(species, owned)
    score += _draft_speed_term(species, owned, foes or [])
    return score


# Points per point of base Speed. The pool spans about 115 base Speed, so the
# whole range is worth roughly a quarter of a well-sampled species record
# (600-1300 points). Speed breaks a close record without overriding a clearly
# better one. Under Trick Room the term is measured from base 80, so a slow
# card gains what a fast card loses.
DRAFT_SPEED_WEIGHT = 2.0
# Half of the pair record. Denying a core the opponent has started is worth
# taking, and finishing that core on our own side is still worth the full record.
DENY_WEIGHT = 0.5
# Once per role this roster does not already have.
ROLE_BONUS = 70.0
# A filler pick that uses the mode we already drafted. Larger than a normal
# species record, so the card that benefits is taken ahead of a better record
# that ignores the mode. A huge sample can still win.
MODE_FIT = 2500.0
_SUN_MOVES = {"solarbeam", "solarblade"}
_SPEED_ROLE = SPEED_CONTROL | {"icywind", "electroweb"}


def _card_move_ids(species: str) -> set[str]:
    """Move ids on the draft card, including status moves the damage list drops."""
    card = _known_card({"species": species}) or {}
    return {fold_species(move) for move in card.get("moves") or [] if fold_species(move)}


def _knows_move(species: str, move_id: str) -> bool:
    if move_id in _card_move_ids(species):
        return True
    return any(
        fold_species(move.get("id") or move.get("name")) == move_id
        for move in moves_for(_board_mon(species))
    )


def _draft_speed_term(species: str, owned: list[str], foes: list[str]) -> float:
    """Fast cards score more. A Trick Room team, or a Trick Room opponent, wants slow ones."""
    spe = base_stat(_board_mon(species), "spe")
    our_room = _knows_move(species, "trickroom") or any(_knows_move(mate, "trickroom") for mate in owned)
    their_room = any(_knows_move(foe, "trickroom") for foe in foes)
    if our_room:
        return DRAFT_SPEED_WEIGHT * (80 - spe)
    if their_room:
        return DRAFT_SPEED_WEIGHT * 0.5 * (80 - spe)
    return DRAFT_SPEED_WEIGHT * spe


def _listed_attack_types(species: str) -> set[str]:
    """Types of the damaging moves on this card. Empty when the set is unknown."""
    mon = _board_mon(species)
    found = set()
    for move in moves_for(mon):
        move_id = fold_species(move.get("id") or move.get("name"))
        move_type = fold_species(move.get("type") or _move_entry(move_id).get("type"))
        if move_type:
            found.add(move_type)
        elif move_id in _SUN_MOVES:
            found.add("grass")
    for move_id in _card_move_ids(species):
        if move_id in _SUN_MOVES:
            found.add("grass")
        move_type = fold_species(_move_entry(move_id).get("type"))
        if move_type:
            found.add(move_type)
    return found


def _mode_fit(species: str, mode: str) -> float:
    """How well this card uses the mode whose setter we already drafted.

    Trick Room wants a very slow attacker. Tailwind wants a middle Speed, the
    band that outspeeds after the double and does not already. Rain wants
    Water. Sun wants a Fire move or Solar Beam. Sand wants Rock, Ground, or
    Steel, which do not take the chip.
    """
    if not mode:
        return 0.0
    mon = _board_mon(species)
    spe = base_stat(mon, "spe")
    types = set(mon_types(mon))
    attacks = _listed_attack_types(species)
    ability = ability_of(mon)
    # A card whose moves are listed and none of them deal damage is support.
    # Speed modes want an attacker. An unlisted set is scored on Speed alone.
    listed = bool(_card_move_ids(species) or mon.get("moves"))
    attacker = bool(moves_for(mon)) or not listed
    if mode == "trickroom":
        if not attacker:
            return 0.0
        if spe <= 50:
            return MODE_FIT
        if spe <= 70:
            return MODE_FIT * 0.45
        if spe >= 110:
            return -MODE_FIT * 0.35
        return 0.0
    if mode == "tailwind":
        if not attacker:
            return 0.0
        if 75 <= spe <= 110:
            return MODE_FIT
        if 60 <= spe < 75 or 111 <= spe <= 125:
            return MODE_FIT * 0.4
        return 0.0
    if mode == "rain":
        if "water" in types or ability == "swiftswim":
            return MODE_FIT
        if "water" in attacks:
            return MODE_FIT * 0.6
        if "fire" in types or "fire" in attacks:
            return -MODE_FIT * 0.3
        return 0.0
    if mode == "sun":
        move_ids = _card_move_ids(species) | {
            fold_species(move.get("id") or move.get("name")) for move in moves_for(mon)
        }
        if ability in {"chlorophyll", "protosynthesis", "flowergift"} or move_ids & _SUN_MOVES or "fire" in attacks:
            return MODE_FIT
        if "fire" in types:
            return MODE_FIT * 0.7
        if "water" in types or "water" in attacks:
            return -MODE_FIT * 0.3
        return 0.0
    if mode == "sand":
        if ability in {"sandrush", "sandforce"}:
            return MODE_FIT
        if types & {"rock", "ground", "steel"}:
            return MODE_FIT * 0.6
        return 0.0
    return 0.0


def _card_roles(species: str) -> set[str]:
    """Speed control, Fake Out, redirection, and Intimidate. The jobs a draft leaves open."""
    mon = _board_mon(species)
    roles = set()
    if ability_of(mon) == "intimidate":
        roles.add("intimidate")
    move_ids = _card_move_ids(species) or {
        fold_species(move.get("id") or move.get("name")) for move in moves_for(mon)
    }
    for move_id in move_ids:
        if move_id == "fakeout":
            roles.add("fakeout")
        elif move_id in REDIRECT:
            roles.add("redirect")
        elif move_id in _SPEED_ROLE:
            roles.add("speed")
    return roles


def _role_bonus(species: str, owned: list[str]) -> float:
    covered: set[str] = set()
    for mate in owned:
        covered |= _card_roles(mate)
    return ROLE_BONUS * len(_card_roles(species) - covered)


def _deny_bonus(species: str, foes: list[str]) -> float:
    """How much this card would complete a core on the opponent's roster."""
    total = 0.0
    for foe in foes:
        if fold_species(foe) == fold_species(species):
            continue
        pair = _prior_row("pairs", _pair_key(species, foe))
        if not pair:
            continue
        games = int(pair.get("games") or 0)
        total += usage_score(games, pair.get("win_rate"))
        if games >= SYNERGY_GAMES:
            total += games
    return DENY_WEIGHT * total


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


def battle_action(state: dict, *, commit: bool = True) -> dict | None:
    """Build a ``play_action`` call for a draft pick, Team Preview, or a doubles turn.

    Returns None while it is not our decision, and for a singles battle.
    With ``commit=False`` the doubles turn is not remembered yet, so a later
    review can replace it before ``commit_action`` records what was sent.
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
        summary = _LAST_DRAFT_PLAN or f"Draft {action['card_id']}."
    elif template.get("type") == "select_lineup" or phase == "team_preview":
        action = choose_lineup(observation, template)
        summary = "Bring " + ", ".join(action["bring"]) + ". Lead " + " and ".join(action["leads"]) + "."
    elif template.get("type") == "doubles_turn" or observation.get("is_doubles", phase == "moving"):
        turn_observation = dict(observation)
        turn_observation["_session_id"] = state.get("session_id")
        action = choose_doubles_turn(turn_observation, template, commit=commit)
        summary = _turn_summary(action)
    else:
        return None
    return {
        "session_id": state.get("session_id"),
        "state_version": state.get("state_version"),
        "action": action,
        "reasoning_summary": summary,
        "draft_plan": summary if phase == "draft" or template.get("type") == "draft_pick" else "",
    }


def commit_action(state: dict, action: dict | None) -> None:
    """Remember the doubles action that is sent.

    Protect history, our Tailwind, our Trick Room, and the opponent-Protect
    watch all read this on later turns.
    """
    if not isinstance(action, dict) or action.get("type") != "doubles_turn":
        return
    observation = dict((state or {}).get("observation") or {})
    observation["_session_id"] = (state or {}).get("session_id")
    legal = ((state or {}).get("legal_actions") or {}).get("actions") or []
    template = ((legal[0].get("input") or {}).get("action")) or {} if legal else {}
    slots = list(template.get("slots") or [])
    _commit_turn(observation, _active_pair(observation, slots), _foe_pair(observation), action)


def _commit_turn(observation: dict, actives: list[dict | None], foes: list[dict], action: dict) -> None:
    _remember_turn(observation, actives, action)
    _note_our_tailwind(observation, actives, foes, action)
    _note_our_trick_room(observation, action)
    _note_our_screens(observation, actives, action)
    _note_occupants(observation, actives, foes)
    _note_free_switch(observation, actives, action)
    _store_protect_watch(observation, actives, foes, action)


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
        1.0,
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
        priority = _priority_from_move(attacker, move, observation)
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
        priority = _priority_from_move(mon, move, observation)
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


def _prefer_switch_after_protect(
    choices: list[dict],
    active: dict | None,
    foes: list[dict],
    observation: dict,
    bench: dict[str, dict],
    solo: dict[int, float],
) -> None:
    """After Protect stopped a knockout, switch if a safe Pokémon is in the back.

    A safe switch scores above every attack. An immunity scores above a resist.
    A switch the same move would knock out stays below the attack, and Protect
    has already been scored too low to be clicked again.
    """
    if not active or is_fainted(active) or not choices:
        return
    slot = int(choices[0].get("slot") or 0)
    if not _just_protected(observation, slot) or _pressure(active, foes, observation) < 1:
        return
    attacks = [
        solo[id(choice)]
        for choice in choices
        if choice["kind"] == "move" and (choice.get("info") or {}).get("move_id") not in PROTECT
    ]
    ceiling = max(attacks) if attacks else 0.0
    for choice in choices:
        if choice["kind"] != "switch":
            continue
        incoming = bench.get(fold_species(choice.get("species"))) or {"species": choice.get("species")}
        lift = _after_protect_switch(incoming, active, foes, observation, slot)
        if lift <= 0:
            if solo[id(choice)] >= ceiling:
                solo[id(choice)] = ceiling - 1
            continue
        solo[id(choice)] = ceiling + lift


def _without_forbidden_tailwind(parsed: list, observation: dict) -> list:
    """Drop Tailwind while Trick Room, or a living setter, makes it illegal.

    A slot whose only move is Tailwind keeps it, so the action stays legal.
    """
    if not _tailwind_forbidden(observation):
        return parsed
    cleaned = []
    for choices in parsed:
        kept = [choice for choice in choices if _folded_move(choice) != "tailwind"]
        cleaned.append(kept or choices)
    return cleaned


def choose_doubles_turn(observation: dict, template: dict, *, commit: bool = True) -> dict:
    """Choose a legal action for both active slots.

    Every combination of the two slots' offered options is scored. Two
    switches into the same Pokemon, and a turn where both slots pass, are
    discarded before the score is considered.
    """
    observation = dict(observation or {})
    _prepare_checks(observation)
    slots = list(template.get("slots") or [])
    parsed = [_slot_choices(slot, index, observation) for index, slot in enumerate(slots[:2])]
    parsed = _without_forbidden_tailwind(parsed, observation)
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
        _prefer_switch_after_protect(choices, active, foes, observation, bench, solo)
    _keep_stronger_protect(parsed, solo, observation, actives)

    best_score = None
    best_key = None
    best_pair = None
    for block_shared_fake_out in (True, False):
        for first, second in product(parsed[0], parsed[1]):
            if _rejected_pair(first, second, block_shared_fake_out):
                continue
            actor_a = _resulting(first, actives[0], bench)
            actor_b = _resulting(second, actives[1], bench)
            _attach_actor(first, actor_a)
            _attach_actor(second, actor_b)
            score = solo[id(first)] + solo[id(second)]
            score += _synergy(first, second, actor_a, actor_b, foes, observation)
            score += _helping_hand_bonus(first, second, solo)
            score += _redirect_adjustment(first, second, actor_a, actor_b, foes, observation, solo)
            if _replacement_pivot(first, second, actives) and not _partner_must_leave(
                first, second, actives, foes, observation, bench,
            ):
                score -= BENCH_STAY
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
        if best_pair is not None:
            break
    if best_pair is None:
        best_pair = ({"kind": "pass"}, {"kind": "pass"})
    action = {
        "type": "doubles_turn",
        "slot_0": _choice_payload(best_pair[0]),
        "slot_1": _choice_payload(best_pair[1]),
    }
    if commit:
        _commit_turn(observation, actives, foes, action)
    return action


def _only_two_remain(observation: dict, actives: list) -> bool:
    """True when these two are the last living Pokémon on our side.

    The roster is the brought four. Once only the two on the field are left,
    both of them Protecting spends the turn with nobody attacking.
    """
    pools: list = []
    saw_roster = False
    for key in ("team", "your_roster"):
        raw = observation.get(key)
        if isinstance(raw, list) and raw:
            saw_roster = True
            pools.extend(raw)
    if not saw_roster:
        return False
    seen: set[str] = set()
    living = 0
    for mon in list(pools) + list(actives):
        if not isinstance(mon, dict):
            continue
        key = _species_key(mon)
        if not key or key in seen or is_fainted(mon):
            continue
        seen.add(key)
        living += 1
    return living == 2


def _keep_stronger_protect(parsed: list[list[dict]], solo: dict[int, float], observation: dict, actives: list) -> None:
    """With two Pokémon left, only the higher Protect score is allowed to click it."""
    if len(parsed) < 2 or not _only_two_remain(observation, actives):
        return
    scores: list[float | None] = []
    for choices in parsed[:2]:
        protect_score = None
        for choice in choices:
            if _folded_move(choice) in PROTECT:
                score = solo[id(choice)]
                protect_score = score if protect_score is None else max(protect_score, score)
        scores.append(protect_score)
    if scores[0] is None or scores[1] is None:
        return
    if scores[0] == scores[1]:
        alternatives = []
        for choices in parsed[:2]:
            others = [solo[id(choice)] for choice in choices if _folded_move(choice) not in PROTECT]
            alternatives.append(max(others) if others else float("-inf"))
        weaker = 0 if alternatives[0] >= alternatives[1] else 1
    else:
        weaker = 0 if scores[0] < scores[1] else 1
    kept = [choice for choice in parsed[weaker] if _folded_move(choice) not in PROTECT]
    if kept:
        parsed[weaker] = kept


def _rejected_pair(first: dict, second: dict, block_shared_fake_out: bool) -> bool:
    if first["kind"] == "pass" and second["kind"] == "pass":
        return True
    if (
        first["kind"] == "switch"
        and second["kind"] == "switch"
        and fold_species(first.get("species")) == fold_species(second.get("species"))
    ):
        return True
    if not block_shared_fake_out:
        return False
    if _folded_move(first) != "fakeout" or _folded_move(second) != "fakeout":
        return False
    target = int(first.get("target") or 0)
    return target > 0 and target == int(second.get("target") or 0)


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
    priority = option.get("priority")
    if priority is None:
        priority = observed.get("priority")
    if not priority:
        priority = catalog.get("priority") or 0
    priority = int(priority or 0)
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
        return _score_switch(incoming, active, foes, observation, int(choice.get("slot") or 0))
    info = choice.get("info") or {}
    if info.get("move_id") in PROTECT:
        return _score_protect(active or {}, foes, observation, int(choice.get("slot") or 0))
    return _score_move(choice["info"], choice["target"], active or {}, foes, observation, int(choice.get("slot") or 0))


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
        our_tail = _tailwind_up(observation)
        foe_tail = _tailwind_up(observation, opponent=True)
        our_speed = speed(mon, our_tail)
        for foe in foes:
            if is_fainted(foe) or not _outspeeds(our_speed, speed(foe, foe_tail), observation):
                continue
            speed_bonus += 24 if hp_fraction(foe) <= 0.6 else 8
    return dealt - 55 * taken + speed_bonus + typing * 6


# Weather and terrain that begin when the Pokémon switches in.
_SWITCH_FIELDS = {
    "drizzle": ("weather", "rain"),
    "drought": ("weather", "sun"),
    "sandstream": ("weather", "sand"),
    "snowwarning": ("weather", "snow"),
    "grassysurge": ("terrain", "grassyterrain"),
    "electricsurge": ("terrain", "electricterrain"),
    "psychicsurge": ("terrain", "psychicterrain"),
    "mistysurge": ("terrain", "mistyterrain"),
}


def _field_already_up(observation: dict | None, kind: str, name: str) -> bool:
    if kind == "terrain":
        return _terrain(observation) == name
    text = blob((observation or {}).get("weather"))
    if name == "rain":
        return "rain" in text
    if name == "sun":
        return "sun" in text or "sunny" in text
    if name == "sand":
        return "sand" in text
    if name == "snow":
        return "snow" in text or "hail" in text
    return False


def _observation_with_field(observation: dict | None, kind: str, name: str) -> dict:
    updated = dict(observation or {})
    if kind == "weather":
        updated["weather"] = name
    else:
        updated["terrain"] = name
    return updated


def _best_hit_under(attacker: dict | None, defender: dict | None, observation: dict | None) -> float:
    """Best damaging hit, with this observation's weather and terrain applied."""
    if not attacker or not defender or is_fainted(attacker) or is_fainted(defender):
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
            1.0,
            observation,
            None,
            move_id=str(move.get("id") or move.get("name") or ""),
        ))
    return best


def _side_pressure(attackers: list[dict], defenders: list[dict], observation: dict | None) -> float:
    total = 0.0
    for attacker in attackers:
        for defender in defenders:
            total += _best_hit_under(attacker, defender, observation)
    return total


def field_switch_advantage(incoming: dict | None, observation: dict | None, foes: list[dict], slot: int = 0) -> float:
    """How much more the weather or terrain this switch sets helps us than them.

    Pelipper's rain and Rillaboom's Grassy Terrain are judged on the Pokémon
    that will be on the field after the switch. The number is our change in
    damage minus their change. It is positive when the field helps our hits
    more than theirs, negative when it helps them more, and zero when this
    Pokémon sets nothing or that field is already up.
    """
    if not incoming:
        return 0.0
    spec = _SWITCH_FIELDS.get(ability_of(incoming))
    if not spec:
        return 0.0
    kind, name = spec
    if _field_already_up(observation, kind, name):
        return 0.0
    allies = [incoming]
    actives = (observation or {}).get("active_pokemon") or []
    if isinstance(actives, list):
        for index, mon in enumerate(actives[:2]):
            if index == slot or not isinstance(mon, dict) or is_fainted(mon):
                continue
            allies.append(mon)
    live_foes = [foe for foe in foes if foe and not is_fainted(foe)]
    if not live_foes:
        return 0.0
    changed = _observation_with_field(observation, kind, name)
    our_gain = _side_pressure(allies, live_foes, changed) - _side_pressure(allies, live_foes, observation)
    their_gain = _side_pressure(live_foes, allies, changed) - _side_pressure(live_foes, allies, observation)
    return our_gain - their_gain


def _score_switch(incoming: dict, current: dict | None, foes: list[dict], observation: dict, slot: int = 0) -> float:
    after_ko = is_fainted(current)
    incoming_value = _switch_battle_value(incoming, foes, observation, after_ko=after_ko)
    field = 100 * field_switch_advantage(incoming, observation, foes, slot)
    field += _mode_setter_switch(incoming, observation)
    if after_ko:
        # Pass scores 0. The flat 30 sends a Pokémon in, and the value picks which one.
        return 30 + incoming_value + _intimidate_switch_value(incoming, foes) + _check_switch_bonus(incoming, current, foes, observation) + field - _setup_switch_penalty(current, incoming, observation)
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
    score += _intimidate_switch_value(incoming, foes) + field
    score += _check_switch_bonus(incoming, current, foes, observation)
    score += _regenerator_bonus(current)
    score -= _setup_switch_penalty(current, incoming, observation)
    # The Pokémon that just came in for free stays, unless staying is a knockout
    # and the bench Pokémon would survive. The partner is not held by this.
    if slot in _replaced_slots(observation) and not (threatened >= 1 and incoming_pressure < 0.85):
        score -= BENCH_STAY
    return score


# Intimidate drops Attack, and these abilities answer that drop with a boost.
_INTIMIDATE_PUNISH = {"defiant", "competitive"}


def _intimidate_switch_value(incoming: dict | None, foes: list[dict]) -> float:
    """Intimidate is worth a small drop on a normal foe and a large loss into Defiant.

    Defiant raises Attack by two stages when a stat is lowered, so the drop
    becomes a gain. Competitive raises Special Attack the same way.
    """
    if ability_of(incoming) != "intimidate":
        return 0.0
    score = 0.0
    for foe in foes:
        if not foe or is_fainted(foe):
            continue
        if ability_of(foe) in _INTIMIDATE_PUNISH:
            score -= 140
        elif boost_stage(foe, "atk") > -6:
            score += 8
    return score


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
    if _immobilized(mon):
        return 0.0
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
# Turn-1 Fake Out is kept even when another move would knock a foe out.
FAKE_OUT_LEAD = 1000.0
# Per bar the target would deal to the user or the partner, so that foe is the target.
FAKE_OUT_AIM = 900.0
# Flinching the setter of a setup we are denying. Larger than the aim gap between
# a foe that threatens a full bar and a setter that threatens nothing.
SETUP_FLINCH = 1000.0
# Taunt or sleep on that setter. A damaging hit into the same setter is smaller,
# so this slot can stop Trick Room while the partner still sets Tailwind.
SETUP_STATUS = 240.0
# Any other damaging hit into that setter, so it wins a close target choice.
SETUP_HIT = 160.0
# Tailwind beside a Trick Room nobody is stopping. Both fields finishing leaves
# this side moving last.
TAILWIND_INTO_ROOM = 500.0
# Tailwind while Trick Room is already up. Larger than Protect-beside-Tailwind
# and a Prankster turn-1 bonus together, so the move cannot win the pair.
TAILWIND_UNDER_ROOM = 1000.0
# Their Torkoal under Trick Room. Larger than a chip into the setter, and
# smaller than a knockout that stops the room from going up.
TORKOAL_ROOM_HIT = 220.0
# Torkoal Protects beside Trick Room so the next turn is a full Eruption.
# Larger than the Eruption the scorer still counts when the hit lands after a
# faster foe, because that hit has already cut the move.
TORKOAL_PROTECT_ROOM = 400.0
_PROTECT_LOGIC: dict[str, str] = {}
# Session -> {"turn": turn the attacks were chosen, "rows": foes that could see a knockout}.
_PROTECT_WATCH: dict[str, dict] = {}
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
    ours = speed(attacker, _tailwind_up(observation))
    theirs = speed(foe, _tailwind_up(observation, opponent=True))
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
        1.0,
        observation,
        observation.get("opponent_side_conditions"),
        move_id=str(move.get("id") or move.get("name") or ""),
    )


def _ko_before_they_move(attacker: dict, foe: dict, observation: dict) -> bool:
    """A knockout from this attacker lands before the foe's earliest damaging action."""
    damaging = moves_for(foe)
    foe_priority = max((_priority_from_move(foe, move, observation) for move in damaging), default=0)
    for move in moves_for(attacker):
        if _damaging_hit(attacker, foe, move, observation) < 1:
            continue
        our_priority = _priority_from_move(attacker, move, observation)
        if _our_side_acts_first(attacker, our_priority, foe, foe_priority, observation):
            return True
    return False


def _unanswered_ko(attacker: dict, foe: dict, observation: dict) -> bool:
    """This attacker can knock the foe out, and the foe cannot knock the attacker out first."""
    for move in moves_for(attacker):
        if _damaging_hit(attacker, foe, move, observation) < 1:
            continue
        priority = _priority_from_move(attacker, move, observation)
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
    turn = _turn_number(observation)
    if turn <= 1:
        _PROTECT_LOGIC[session] = "good"
        _PROTECT_WATCH.pop(session, None)
        _PROTECT_SKIP[session] = set()
        return
    watch = _PROTECT_WATCH.get(session) or {}
    watched_turn = int(watch.get("turn") or 0)
    if watched_turn == turn:
        # That turn has not resolved yet, so its targets cannot have Protected.
        return
    if watched_turn > turn:
        watch = {}
    skip: set[str] = set()
    for entry in watch.get("rows") or []:
        if _watched_foe_fainted(entry, foes, observation):
            _PROTECT_LOGIC[session] = "bad"
        elif entry.get("aimed") and _watched_foe_alive(entry, foes):
            skip.add(str(entry.get("species") or ""))
    _PROTECT_SKIP[session] = skip


def _store_protect_watch(observation: dict, actives: list[dict | None], foes: list[dict], action: dict) -> None:
    session = _session_key(observation)
    turn = _turn_number(observation)
    targets = []
    for key in ("slot_0", "slot_1"):
        choice = action.get(key) or {}
        if choice.get("type") == "move":
            targets.append(int(choice.get("target") or 0))
    stored = _PROTECT_WATCH.get(session) or {}
    if not targets and int(stored.get("turn") or 0) == turn:
        # A switch after a faint keeps the attacks this turn already aimed.
        return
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
    _PROTECT_WATCH[session] = {"turn": turn, "rows": rows}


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


def _choice_locked_move(actor: dict | None, observation: dict, slot: int) -> str:
    """The move a Choice item is still forcing, or blank when the holder may pick."""
    if item_of(actor) not in CHOICE_ITEMS:
        return ""
    moves = _earlier_moves(observation, slot, 1)
    return moves[0] if moves and moves[0] else ""


def _wide_guard_factor(
    move_id: str,
    target: int,
    actor: dict,
    foes: list[dict],
    observation: dict,
    move_type: str,
    category: str,
    power: float,
) -> float:
    """A spread misses when Wide Guard is up, or a foe who knows it would be knocked out."""
    spread = int(target) == 0 or _move_hits_both_foes({"id": move_id})
    if not spread:
        return 1.0
    if side_has(observation.get("opponent_side_conditions"), "wideguard"):
        return 0.0
    screens = observation.get("opponent_side_conditions")
    for foe in foes:
        if not foe or is_fainted(foe) or "wideguard" not in _move_names(foe):
            continue
        fraction = _hit_fraction(
            actor, foe, move_type, category, power, 1.0, observation, screens, move_id=move_id,
        )
        fraction *= _spread_scale(move_id, target, [foe], observation)
        if fraction >= 1:
            return 0.0
    return 1.0


def _score_move(
    info: dict,
    target: int,
    actor: dict,
    foes: list[dict],
    observation: dict,
    slot: int = 0,
    *,
    redirected: bool = False,
) -> float:
    move_id = info["move_id"]
    power = info["base_power"]
    locked = _choice_locked_move(actor, observation, slot)
    if locked and move_id != locked:
        return -20.0
    if move_id in PROTECT:
        return _score_protect(actor, foes, observation, slot, redirected=redirected)
    if target < 0 and move_id not in ALLY_BENEFIT:
        return -20
    if _priority_blocked(info, actor, target, foes, observation):
        return -20
    if power <= 0 and move_id not in PERCENT_HP_MOVES:
        return _score_status(info, actor, foes, observation, target, slot)

    recipients = _recipients(target, foes)
    if not recipients:
        return -15
    category = info["category"]
    power = info["base_power"]
    accuracy = _field_accuracy(move_id, float(info.get("accuracy") or 1), observation)
    guard = _wide_guard_factor(
        move_id, target, actor, foes, observation, info.get("move_type") or "", category, power,
    )
    screens = observation.get("opponent_side_conditions")
    expected = 0.0
    knockouts = 0.0
    knocked_out: set[int] = set()
    weights = _threat_weights(foes)
    for foe in recipients:
        if is_fainted(foe):
            continue
        if move_id == "suckerpunch" and not _sucker_punch_lands(foe, foes, observation):
            continue
        if _psychic_terrain_blocks(_move_priority(info, actor, observation), foe, observation):
            continue
        stamina_hits = _stamina_multihit_fraction(
            actor, foe, info["move_type"], category, power, 1.0, observation, screens, move_id,
        )
        fraction = _hit_fraction(
            actor, foe, info["move_type"], category, power, 1.0, observation, screens,
            move_id=move_id,
        ) if stamina_hits is None else stamina_hits
        fraction *= _spread_scale(move_id, target, recipients, observation)
        # A multi-hit that fails to knock Stamina out hands it a Defense stage
        # per hit. That move is not allowed.
        if stamina_hits is not None and fraction < 1:
            continue
        if fraction <= 0:
            continue
        weight = weights.get(id(foe), 1.0) * accuracy * guard
        if id(foe) in _expected_protect_ids(foes, observation) and not _hits_through_protect(actor, move_id, category):
            weight *= PROTECT_CONNECT_FACTOR
        # Overkill on a foe was paying for Earthquake's hit on the partner.
        # A spread that reaches the partner stops at one bar per foe.
        capped = _hits_partner(move_id) and _partner_alive(observation)
        piece = 100 * (min(fraction, 1.0) if capped else fraction)
        if fraction >= 1:
            knockouts += weight
            knocked_out.add(id(foe))
        elif ability_of(foe) == "stamina":
            # +1 Defense is expensive on a small chip and cheap on a hit that
            # already takes a large share of HP. Super-effective hits pay less,
            # and special hits pay less than physical ones because the new
            # Defense stage does not reduce them.
            used_type, _ = _move_as_used(actor, move_id, info.get("move_type") or "", power, observation)
            effect = _type_effect(move_id, used_type, mon_types(foe))
            if effect > 1:
                rate = 0.22 if category == "physical" else 0.12
            else:
                rate = 0.7 if category == "physical" else 0.4
            piece -= 100 * rate * max(0.0, 1.0 - min(fraction, 1.0))
        expected += piece * weight
        expected -= _recoil_cost(move_id, actor, foe, fraction) * weight
        if move_id == "knockoff":
            expected += _knock_off_bonus(foe) * weight
        # Eruption, Water Spout, and Dragon Energy lose power as HP falls, so
        # the chip is also the damage it takes off their next hits. Flail and
        # Reversal gain power, and that extra output is subtracted.
        if fraction < 1:
            connect = accuracy
            if id(foe) in _expected_protect_ids(foes, observation) and not _hits_through_protect(actor, move_id, category):
                connect *= PROTECT_CONNECT_FACTOR
            cut = _hp_cut_bonus(foe, fraction, observation, actor) * connect
            if cut < 0:
                # The chip still lands. Flail getting stronger cannot turn the hit into a miss.
                cut = max(cut, -piece * weight)
            expected += cut
    if expected <= 0 and knockouts <= 0:
        return -20
    score = expected + knockouts * 35
    priority = _move_priority(info, actor, observation)
    if priority > 0 and _priority_matters(actor, recipients, observation):
        score += 18
    if priority > 0 and move_id != "fakeout":
        # Aqua Jet and the other priority hits are what still land when a
        # normal attack would be spent on a Pokémon that is already fainted.
        lost = _faint_chance_before_move(actor, 0, foes, observation) - _faint_chance_before_move(
            actor, _move_priority(info, actor, observation), foes, observation
        )
        if lost > 0:
            score += PRIORITY_SURVIVAL_BONUS * lost
    lead_fake_out = move_id == "fakeout" and _fake_out_ready(observation, actor, slot=slot)
    flinchable = [
        foe for foe in recipients
        if not is_fainted(foe) and not _flinch_blocked(foe) and not _immobilized(foe)
    ]
    if move_id == "fakeout":
        # The flinch only exists on turn 1. After that the 40-power hit was
        # still winning ties, including the turn a switch-in arrived.
        if lead_fake_out and flinchable:
            score += 95
            for foe in flinchable:
                score += _fake_out_prevented(actor, foe, priority, observation)
                score += FAKE_OUT_AIM * _damage_into_side(foe, actor, observation)
        elif not lead_fake_out:
            return -400
    # The damage only happens if this Pokémon is still in when the move acts.
    if _trick_room_up(observation) and any(
        foe and not is_fainted(foe) and _we_move_first(actor, foe, observation) for foe in recipients
    ):
        # Under Trick Room the slow attacker moves first. The extra points
        # keep that hit ahead of Protect.
        score += 45
    if score > 0:
        score *= 1.0 - _faint_chance_before_move(
            actor, _move_priority(info, actor, observation), foes, observation, redirected=redirected,
        )
    # The lead bonus stays even when a faster foe would faint this Pokémon
    # before a normal attack. Fake Out still has to connect: an immunity or
    # blocked priority already returned above.
    if lead_fake_out and flinchable and (expected > 0 or knockouts > 0):
        score += FAKE_OUT_LEAD
    score += _speed_drop_bonus(move_id, actor, recipients, observation, accuracy)
    score -= _self_drop_penalty(move_id, actor, foes, observation, knocked_out)
    score += _check_aim_bonus(actor, recipients, foes, observation)
    score += _setup_pressure(
        move_id,
        recipients,
        observation,
        flinch=bool(lead_fake_out and flinchable),
    )
    score += _torkoal_room_aim(actor, recipients, foes, observation)
    return score


def _flinch_blocked(mon: dict | None) -> bool:
    """Inner Focus and Shield Dust stop flinches. Covert Cloak stops Fake Out's flinch."""
    if not mon:
        return False
    if ability_of(mon) in {"innerfocus", "shielddust"}:
        return True
    return item_of(mon) == "covertcloak"


def _strongest_hit(attacker: dict, defender: dict | None, observation: dict) -> tuple[float, int]:
    """Damage fraction and priority of this attacker's hardest move into the defender."""
    if _immobilized(attacker):
        return 0.0, 0
    screens = (observation or {}).get("side_conditions")
    best_fraction = 0.0
    best_priority = 0
    for move in moves_for(attacker):
        move_id = str(move.get("id") or move.get("name") or "")
        if fold_species(move_id) == "fakeout" and not _fake_out_ready(observation, attacker, side="foe"):
            continue
        category = str(move.get("category") or "")
        move_priority = _priority_from_move(attacker, move, observation)
        if _priority_fails_against(move_priority, defender, observation):
            continue
        fraction = _hit_fraction(
            attacker,
            defender,
            str(move.get("type") or ""),
            category,
            float(move.get("base_power") or 0),
            1.0,
            observation,
            screens,
            move_id=move_id,
        )
        if fraction > best_fraction:
            best_fraction = fraction
            best_priority = move_priority
    return best_fraction, best_priority


def _damage_into_side(foe: dict, actor: dict, observation: dict) -> float:
    """Best damage this foe deals to the Fake Out user or the partner, as a fraction of HP."""
    allies = [mon for mon in _live_side(observation) if mon and not is_fainted(mon)]
    if actor and not is_fainted(actor) and all(ally is not actor for ally in allies):
        allies.append(actor)
    best = 0.0
    for ally in allies:
        fraction, _priority = _strongest_hit(foe, ally, observation)
        best = max(best, fraction)
    return best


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
    move_id = fold_species(move.get("id") or move.get("name"))
    target = fold_species(move.get("target")) or _move_target(move_id)
    if target:
        return target in {"alladjacent", "alladjacentfoes", "all"}
    return move_id in SPREAD_HITS_BOTH


def _trick_room_field(observation: dict | None) -> bool:
    """True when the observation's field list contains Trick Room."""
    if not observation:
        return False
    chunks = [observation.get(key) for key in ("fields", "field", "pseudo_weather", "pseudoWeather", "field_conditions")]
    field = observation.get("field")
    if isinstance(field, dict):
        chunks.extend(field.get(key) for key in ("pseudoWeather", "pseudo_weather", "fields"))
    text = blob(chunks).replace(" ", "").replace("_", "")
    return "trickroom" in text


def _trick_room_up(observation: dict) -> bool:
    """True when Trick Room is already active.

    Our own click is remembered for the four turns after it, unless the
    observation lists the field and Trick Room is not among them: then the
    click failed, or another Trick Room toggled it off.
    """
    if not observation:
        return False
    if _trick_room_field(observation):
        _remember_trick_room(observation)
        return True
    remembered = _OUR_TRICK_ROOM.get(_session_key(observation))
    if not remembered:
        return False
    clicked, last = remembered
    if not clicked < _turn_number(observation) <= last:
        return False
    fields = observation.get("fields")
    if fields is None:
        fields = observation.get("field")
    if _lists_conditions_without(fields, "trickroom"):
        return False
    _remember_trick_room(observation)
    return True


def _remember_trick_room(observation: dict) -> None:
    session = _session_key(observation)
    if session:
        _ROOM_SEEN.add(session)


def _trick_room_setter_alive(observation: dict) -> bool:
    """A living Pokémon that can click Trick Room again."""
    party = list(_our_bench(observation).values()) + _opponent_party(observation)
    for mon in party:
        if mon and not is_fainted(mon) and "trickroom" in _mon_move_ids(mon):
            return True
    plan = _battle_plan(observation)
    setter = fold_species(plan.get("setter")) if plan and plan.get("mode") == "trickroom" else ""
    if not setter:
        return False
    return any(mon and not is_fainted(mon) and _species_key(mon) == setter for mon in party)


def _tailwind_forbidden(observation: dict | None) -> bool:
    """Tailwind cannot go up under Trick Room, or while that setter can click it again.

    The room makes the doubled side move last. After it ends, a living setter
    can turn it back on, so Tailwind stays illegal until that Pokémon faints.
    Before Trick Room has been up, Tailwind is still legal.
    """
    if not observation:
        return False
    if _trick_room_up(observation):
        return True
    session = _session_key(observation)
    if not session or session not in _ROOM_SEEN:
        return False
    return _trick_room_setter_alive(observation)


def _acts_before(foe: dict, foe_priority: int, actor: dict, actor_priority: int, observation: dict) -> bool:
    """True when this foe's move resolves before the actor's move.

    Higher priority goes first. Inside one priority bracket, the faster
    Pokémon goes first after Tailwind and Choice Scarf. Trick Room reverses
    that speed order. A speed tie does not count as moving first.
    """
    if foe_priority != actor_priority:
        return foe_priority > actor_priority
    ours = speed(actor, _tailwind_up(observation))
    theirs = speed(foe, _tailwind_up(observation, opponent=True))
    if theirs == ours:
        return False
    if _trick_room_up(observation):
        return theirs < ours
    return theirs > ours


def _preemptive_hit(foe: dict, actor: dict, actor_priority: int, observation: dict) -> tuple[float, bool] | None:
    """Strongest damaging hit from this foe that lands before the actor moves."""
    if _immobilized(foe):
        return None
    screens = observation.get("side_conditions")
    best_fraction = 0.0
    best_spread = False
    found = False
    for move in moves_for(foe):
        if fold_species(move.get("id") or move.get("name")) == "fakeout" and not _fake_out_ready(observation, foe, side="foe"):
            continue
        priority = _priority_from_move(foe, move, observation)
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
            1.0,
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


def _faint_chance_before_move(
    actor: dict,
    actor_priority: int,
    foes: list[dict],
    observation: dict,
    *,
    redirected: bool = False,
) -> float:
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
        elif redirected:
            # Follow Me and Rage Powder catch the single-target hit.
            continue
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
    our_tailwind = _tailwind_up(observation)
    foe_tailwind = _tailwind_up(observation, opponent=True)
    our_speed = speed(actor, our_tailwind)
    for foe in foes:
        if is_fainted(foe) or _immobilized(foe):
            continue
        if _outspeeds(speed(foe, foe_tailwind), our_speed, observation):
            return True
    return False


# (session, slot) -> {turn: (species that acted, move id or "" for a switch or pass)}.
_TURN_HISTORY: dict[tuple[str, int], dict[int, tuple[str, str]]] = {}
REPEAT_PROTECT_PENALTY = 140.0
# One blocked knockout is the whole bar plus the same 35 a knockout adds on an
# attack. The old cap of 36 made Protect lose to any move that expected to land.
PROTECT_KO_SAVE = 135.0
# The partner still attacks on the turn this slot spends on Protect.
PROTECT_PARTNER = 70.0
# Added on top of the active Pokémon's best attack, so a good switch beats staying.
# Immunity outranks a resist. A switch the knockout still removes gets neither.
AFTER_PROTECT_IMMUNE = 120.0
AFTER_PROTECT_RESIST = 60.0


def _remember_turn(observation: dict, actives: list[dict | None], action: dict) -> None:
    """Record each slot's move for this turn, and which Pokémon used it.

    A second decision in the same turn, such as a switch after a faint or a
    resubmitted choice, does not erase a move this slot already made.
    """
    session = _session_key(observation)
    if not session:
        return
    turn = _turn_number(observation)
    for slot, key in ((0, "slot_0"), (1, "slot_1")):
        choice = action.get(key) or {}
        move = fold_species(choice.get("move_id")) if choice.get("type") == "move" else ""
        history = _TURN_HISTORY.setdefault((session, slot), {})
        if turn in history and not move:
            continue
        user = actives[slot] if slot < len(actives) else None
        history[turn] = (_species_key(user), move)
        for old in sorted(history)[:-3]:
            del history[old]


def _slot_species(observation: dict, slot: int) -> str:
    raw = observation.get("active_pokemon") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list) or slot >= len(raw) or not isinstance(raw[slot], dict):
        return ""
    return _species_key(raw[slot])


def _earlier_moves(observation: dict, slot: int, count: int = 2) -> list[str]:
    """Moves the Pokémon now in this slot used on earlier turns, newest first."""
    history = _TURN_HISTORY.get((_session_key(observation), slot)) or {}
    turn = _turn_number(observation)
    current = _slot_species(observation, slot)
    moves = []
    for past in sorted((earlier for earlier in history if earlier < turn), reverse=True)[:count]:
        species, move = history[past]
        if current and species and species != current:
            break
        moves.append(move)
    return moves


def previous_move(session_id: object, slot: int, observation: dict) -> str:
    """The move this slot's Pokémon used last turn, or an empty string."""
    moves = _earlier_moves({**(observation or {}), "_session_id": session_id}, slot, 1)
    return moves[0] if moves else ""


def _protect_is_repeated(observation: dict, slot: int) -> bool:
    forced = observation.get("_protected_slots")
    if isinstance(forced, list) and slot < len(forced):
        return bool(forced[slot])
    moves = _earlier_moves(observation, slot)
    if not moves:
        return False
    if moves[0] in PROTECT:
        return True
    return bool(observation.get("_endgame")) and any(move in PROTECT for move in moves)


def _incoming_priority(foe: dict, actor: dict, observation: dict) -> int | None:
    """Priority of the foe's soonest damaging move that hits the actor."""
    screens = (observation or {}).get("side_conditions")
    soonest = None
    for move in moves_for(foe):
        move_id = str(move.get("id") or move.get("name") or "")
        category = str(move.get("category") or "")
        power = float(move.get("base_power") or 0)
        if power <= 0 or category not in {"physical", "special"}:
            continue
        priority = _priority_from_move(foe, move, observation)
        if _priority_fails_against(priority, actor, observation):
            continue
        if _hit_fraction(
            foe, actor, str(move.get("type") or ""), category, power, 1.0, observation, screens, move_id=move_id,
        ) <= 0:
            continue
        if soonest is None or priority > soonest:
            soonest = priority
    return soonest


def _we_move_first(actor: dict | None, foe: dict | None, observation: dict) -> bool:
    """True when the actor's normal attack resolves strictly before this foe's hit.

    Tailwind, Choice Scarf, and Trick Room use the same order as the attack
    score. A speed tie does not count.
    """
    if not actor or not foe or is_fainted(actor) or is_fainted(foe):
        return False
    priority = _incoming_priority(foe, actor, observation)
    if priority is None:
        return False
    if _acts_before(foe, priority, actor, 0, observation):
        return False
    if priority != 0:
        return True
    return _outspeeds(
        speed(actor, _tailwind_up(observation)),
        speed(foe, _tailwind_up(observation, opponent=True)),
        observation,
    )


def _our_hit_kos(actor: dict, foe: dict, observation: dict) -> bool:
    """True when the actor's best damaging move knocks this foe out."""
    screens = (observation or {}).get("opponent_side_conditions")
    for move in moves_for(actor):
        move_id = str(move.get("id") or move.get("name") or "")
        if fold_species(move_id) == "fakeout" and not _fake_out_ready(observation, actor):
            continue
        category = str(move.get("category") or "")
        power = float(move.get("base_power") or 0)
        if power <= 0 or category not in {"physical", "special"}:
            continue
        if _hit_fraction(
            actor, foe, str(move.get("type") or ""), category, power, 1.0, observation, screens, move_id=move_id,
        ) >= 1:
            return True
    return False


def _score_protect(
    actor: dict,
    foes: list[dict],
    observation: dict,
    slot: int = 0,
    *,
    redirected: bool = False,
) -> float:
    score = 18.0
    fraction = hp_fraction(actor)
    if fraction < 0.45:
        score += 30
    blocked = False
    punches_through = False
    ko_saved = 0.0
    for foe in foes:
        if is_fainted(foe):
            continue
        threat = _incoming_fraction(
            foe, actor, observation, blocked_by_protect=True, spread_only=redirected,
        )
        raw = _incoming_fraction(foe, actor, observation, spread_only=redirected)
        if raw > 0 and threat <= 0:
            # Unseen Fist, and anything else that ignores Protect, still lands.
            punches_through = True
            continue
        if _we_move_first(actor, foe, observation):
            # This attack lands before theirs, after Tailwind and Trick Room.
            # Knocking them out means the hit never arrives. Under Trick Room
            # the leftover hit is worth less, so the slow attacker clicks the move.
            if _our_hit_kos(actor, foe, observation):
                continue
            if _trick_room_up(observation):
                threat *= 0.4
        if threat >= 1:
            # One knockout is enough. A second foe who could also KO does not
            # add another full bar, because only one of those hits is this slot.
            blocked = True
            ko_saved = max(ko_saved, min(threat, 1.0))
        elif threat > 0:
            blocked = True
            score += min(36.0, 70 * threat)
        elif defense_against(actor, foe) < 0.7:
            blocked = True
            score += 16
    if punches_through and not blocked:
        return -20.0
    if redirected and not blocked:
        # The single-target hit is on the redirector. Protect does not buy this slot a turn.
        return -20.0
    if ko_saved > 0 and _just_protected(observation, slot):
        # Protect already bought the turn. A second one usually fails, so the
        # slot switches if a safe Pokémon is in the back and attacks if not.
        return -50.0
    if ko_saved > 0:
        score += PROTECT_KO_SAVE
        if len(_live_side(observation)) >= 2:
            score += PROTECT_PARTNER
    if _protect_is_repeated(observation, slot):
        # A second Protect in a row usually fails. In a 1v1 it also cannot
        # win the game, so the turn is spent on an attack and a possible miss.
        score -= REPEAT_PROTECT_PENALTY
    return score


def _just_protected(observation: dict, slot: int) -> bool:
    """True when this slot's previous move was Protect. A repeat would usually fail."""
    forced = observation.get("_protected_slots")
    if isinstance(forced, list) and slot < len(forced):
        return bool(forced[slot])
    moves = _earlier_moves(observation, slot, 1)
    return bool(moves) and moves[0] in PROTECT


def _after_protect_switch(
    incoming: dict | None,
    current: dict | None,
    foes: list[dict],
    observation: dict,
    slot: int,
) -> float:
    """Margin above the active attack for a switch the knockout move cannot remove.

    Immunity is the larger margin. A resist that is not itself a knockout is
    the smaller one. A switch that still gets knocked out returns 0, and the
    attack is used instead of a second Protect.
    """
    if not incoming or not current or is_fainted(current) or not _just_protected(observation, slot):
        return 0.0
    screens = observation.get("side_conditions")
    best = 0.0
    for foe in foes:
        if not foe or is_fainted(foe):
            continue
        for move in moves_for(foe):
            move_id = str(move.get("id") or move.get("name") or "")
            move_type = str(move.get("type") or "")
            category = str(move.get("category") or "")
            power = float(move.get("base_power") or 0)
            if _hit_fraction(
                foe, current, move_type, category, power, 1.0, observation, screens, move_id=move_id,
            ) < 1:
                continue
            taken = _hit_fraction(
                foe, incoming, move_type, category, power, 1.0, observation, screens, move_id=move_id,
            )
            if taken >= 1:
                continue
            used_type, _ = _move_as_used(foe, move_id, move_type, power, observation)
            if taken <= 0:
                best = max(best, AFTER_PROTECT_IMMUNE)
            elif _type_effect(move_id, used_type, mon_types(incoming)) <= 0.5:
                best = max(best, AFTER_PROTECT_RESIST)
    return best


def _live_side(observation: dict) -> list[dict]:
    raw = observation.get("active_pokemon") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list):
        return []
    return [mon for mon in raw if isinstance(mon, dict) and not is_fainted(mon)]


def _tailwind_allies(actor: dict | None, observation: dict) -> list[dict]:
    """Active Pokémon plus brought teammates who are not already on the field."""
    allies = _live_side(observation) or ([actor] if actor and not is_fainted(actor) else [])
    seen = {fold_species(mon.get("species") or mon.get("name")) for mon in allies}
    for mon in _our_bench(observation).values():
        if not mon or is_fainted(mon):
            continue
        key = fold_species(mon.get("species") or mon.get("name"))
        if not key or key in seen:
            continue
        allies.append(mon)
        seen.add(key)
    return allies


def _speed_flips(allies: list[dict], foes: list[dict], foe_tailwind: bool) -> int:
    flips = 0
    for ally in allies:
        before = speed(ally, False)
        after = speed(ally, True)
        for foe in foes:
            foe_speed = speed(foe, foe_tailwind)
            if before < foe_speed < after:
                flips += 1
    return flips


def _tailwind_score(actor: dict, foes: list[dict], observation: dict, info: dict) -> float:
    """Value of doubling Speed, from who would start to outspeed whom.

    Turn 1 is not a separate prize. A priority user adds one extra flip because
    the field goes up first, on any turn. Damage this Pokémon still takes is
    subtracted, so a heavy incoming hit can make an attack the better click.
    """
    if _tailwind_up(observation):
        # Setting it again does not refresh the field. Lose to any real move.
        return -400.0
    if _tailwind_forbidden(observation):
        # Doubling Speed under Trick Room makes the slow side move last.
        return -TAILWIND_UNDER_ROOM
    foe_tailwind = _tailwind_up(observation, opponent=True)
    live_foes = [foe for foe in foes if not is_fainted(foe)]
    flips = _speed_flips(_tailwind_allies(actor, observation), live_foes, foe_tailwind)
    priority = _move_priority(info, actor, observation)
    faint = _faint_chance_before_move(actor, priority, live_foes, observation) if actor else 1.0
    # Tailwind that does not go up before this Pokémon faints does nothing.
    if faint >= 1:
        return -5.0
    score = (40.0 + 70.0 * min(flips, 4)) * (1.0 - faint)
    if ability_of(actor) == "prankster" or priority > 0:
        score += 48.0 * (1.0 - faint)
    if actor:
        taken = min(_pressure(actor, live_foes, observation), 1.0)
        score -= 70.0 * taken * (1.0 - faint)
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


def _terrain(observation: dict | None) -> str:
    text = _field_text(observation)
    for name in ("electricterrain", "grassyterrain", "psychicterrain", "mistyterrain"):
        if name in text:
            return name
    return ""


def _psychic_terrain(observation: dict | None) -> bool:
    return _terrain(observation) == "psychicterrain"


def _terrain_multiplier(move_type: str, attacker: dict | None, observation: dict | None) -> float:
    """Electric, Grassy, and Psychic Terrain boost that type by 1.3x for a grounded attacker.

    Misty Terrain does not boost Fairy moves. It blocks status on grounded targets.
    """
    boosted = {"electricterrain": "electric", "grassyterrain": "grass", "psychicterrain": "psychic"}.get(_terrain(observation))
    if boosted and move_type == boosted and _is_grounded(attacker):
        return 1.3
    return 1.0


def _grassy_ground_multiplier(move_id: object, defender: dict | None, observation: dict | None) -> float:
    """Grassy Terrain halves Earthquake, Bulldoze, and Magnitude against a grounded target."""
    if _terrain(observation) != "grassyterrain":
        return 1.0
    if fold_species(move_id) not in {"earthquake", "bulldoze", "magnitude"}:
        return 1.0
    if not _is_grounded(defender):
        return 1.0
    return 0.5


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


def _move_priority(info: dict, actor: dict | None, observation: dict | None = None) -> int:
    priority = int(info.get("priority") or 0)
    move_id = fold_species(info.get("move_id"))
    move_type = str(info.get("move_type") or "")
    if move_id == "grassyglide" and _terrain(observation) == "grassyterrain":
        priority += 1
    if ability_of(actor) == "galewings" and _at_full_hp(actor) and move_type == "flying":
        priority += 1
    if ability_of(actor) == "prankster" and float(info.get("base_power") or 0) <= 0 and move_id not in PERCENT_HP_MOVES:
        priority += 1
    return priority


def _priority_from_move(actor: dict | None, move: dict, observation: dict | None) -> int:
    return _move_priority({
        "move_id": fold_species(move.get("id") or move.get("name")),
        "move_type": str(move.get("type") or ""),
        "base_power": float(move.get("base_power") or 0),
        "priority": int(move.get("priority") or 0),
    }, actor, observation)


def _priority_blocked(info: dict, actor: dict | None, target: int, foes: list[dict], observation: dict | None = None) -> bool:
    """Priority aimed at a foe fails under Armor Tail or Psychic Terrain.

    Armor Tail, Queenly Majesty, and Dazzling stop every priority move aimed
    at that side. Psychic Terrain stops one aimed at a grounded Pokémon.
    Tailwind, Protect, and Trick Room are not aimed at a foe, so they still go up.
    """
    priority = _move_priority(info, actor, observation)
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


def _speed_drop_bonus(move_id: str, actor: dict, foes: list[dict], observation: dict, accuracy: float) -> float:
    """Icy Wind and Electroweb drop the foe's Speed when the hit lands."""
    secondary = _move_entry(move_id).get("secondary") or {}
    if not isinstance(secondary, dict):
        return 0.0
    chance = float(secondary.get("chance") or 0) / 100.0
    boosts = secondary.get("boosts") or {}
    if not isinstance(boosts, dict) or not any(stat == "spe" and isinstance(value, (int, float)) and value < 0 for stat, value in boosts.items()):
        return 0.0
    bonus = 0.0
    our_speed = speed(actor, _tailwind_up(observation))
    foe_tail = _tailwind_up(observation, opponent=True)
    for foe in foes:
        if not foe or is_fainted(foe):
            continue
        their = speed(foe, foe_tail)
        if _trick_room_up(observation):
            bonus -= 8 * chance
            continue
        dropped = their * stage_multiplier(-1)
        if their > our_speed >= dropped:
            bonus += 36 * chance
        elif their > our_speed:
            bonus += 18 * chance
        else:
            bonus += 6 * chance
    return bonus * max(0.0, min(1.0, accuracy))


def _self_drop_penalty(move_id: str, actor: dict, foes: list[dict], observation: dict, knocked_out: set[int]) -> float:
    """Stat drops the user keeps after the hit.

    Special Attack drops are a flat cost, smaller when the hit knocks out.
    Defense and Special Defense drops cost the extra damage one surviving
    foe's next hit would deal. A stage is 1.5× damage. Unaware ignores it.
    """
    boosts = (_move_entry(move_id).get("self") or {}).get("boosts") or {}
    if not isinstance(boosts, dict):
        return 0.0
    penalty = 0.0
    spa = boosts.get("spa")
    if isinstance(spa, (int, float)) and spa < 0:
        # A knockout spent the stat on the job. Chip leaves the drop behind.
        penalty += abs(int(spa)) * (10.0 if knocked_out else 28.0)
    def_drop = _negative_stages(boosts.get("def"))
    spd_drop = _negative_stages(boosts.get("spd"))
    if not def_drop and not spd_drop:
        return penalty
    extra = 0.0
    for foe in foes:
        if not foe or is_fainted(foe) or id(foe) in knocked_out or ability_of(foe) == "unaware":
            continue
        physical = _incoming_fraction(foe, actor, observation, category_filter="physical") if def_drop else 0.0
        special = _incoming_fraction(foe, actor, observation, category_filter="special") if spd_drop else 0.0
        extra = max(
            extra,
            physical * (_drop_damage_multiplier(def_drop) - 1.0),
            special * (_drop_damage_multiplier(spd_drop) - 1.0),
        )
    return penalty + 100.0 * extra


def _negative_stages(value: object) -> int:
    if not isinstance(value, (int, float)) or value >= 0:
        return 0
    return abs(int(value))


def _drop_damage_multiplier(stages: int) -> float:
    if stages <= 0:
        return 1.0
    return 1.0 / stage_multiplier(-stages)


def _max_hp(mon: dict | None) -> float:
    if isinstance((mon or {}).get("max_hp"), (int, float)) and mon["max_hp"]:
        return float(mon["max_hp"])
    fraction = hp_fraction(mon)
    remaining = hp_remaining(mon)
    if fraction > 0:
        return remaining / fraction
    return remaining


def _recoil_cost(move_id: str, actor: dict, foe: dict, fraction: float) -> float:
    """Recoil as points of the user's max HP. 100 points is one full bar."""
    if ability_of(actor) in {"rockhead", "magicguard"}:
        return 0.0
    recoil = _move_entry(move_id).get("recoil")
    if not isinstance(recoil, (list, tuple)) or len(recoil) != 2 or not recoil[1]:
        return 0.0
    dealt = min(max(fraction, 0.0), 1.0) * hp_remaining(foe)
    return 100.0 * dealt * float(recoil[0]) / float(recoil[1]) / _max_hp(actor)


# Removal value of an item that is still changing the board. 100 points is one bar.
_ITEM_REMOVAL_VALUE = {
    "airballoon": 40.0,
    "leftovers": 22.0,
    "blacksludge": 22.0,
    "lifeorb": 30.0,
    "choicescarf": 32.0,
    "choiceband": 30.0,
    "choicespecs": 30.0,
    "assaultvest": 28.0,
    "eviolite": 28.0,
    "expertbelt": 18.0,
}


def _removable_item(mon: dict | None) -> str:
    """The item Knock Off can take. A reported blank item is already gone."""
    if not mon or ability_of(mon) == "stickyhold":
        return ""
    if "item" in mon:
        return fold_species(mon.get("item"))
    return item_of(mon)


def _knock_off_bonus(mon: dict | None) -> float:
    """Points for removing an item that is still doing work. Nothing once it is gone."""
    item = _removable_item(mon)
    if not item:
        return 0.0
    if item == "focussash":
        return 55.0 if _at_full_hp(mon) else 0.0
    if item == "boosterenergy":
        return 45.0 if ability_of(mon) in {"protosynthesis", "quarkdrive"} else 0.0
    if item in _ITEM_REMOVAL_VALUE:
        return _ITEM_REMOVAL_VALUE[item]
    if item in TYPE_ITEMS:
        return 18.0
    if item.endswith("berry"):
        return 16.0
    return 12.0


def _sucker_punch_lands(foe: dict, foes: list[dict], observation: dict) -> bool:
    """Sucker Punch misses Protect, a status move, and a switch."""
    if not foe or is_fainted(foe) or _immobilized(foe):
        return False
    if id(foe) in _expected_protect_ids(foes, observation):
        return False
    if hp_fraction(foe) <= 0.25 and _foe_has_bench(foe, observation):
        return False
    allies = [mon for mon in _live_side(observation) if mon and not is_fainted(mon)]
    best = 0.0
    has_status = False
    screens = (observation or {}).get("side_conditions")
    for move in moves_for(foe):
        move_id = fold_species(move.get("id") or move.get("name"))
        power = float(move.get("base_power") or 0)
        category = str(move.get("category") or "")
        if power <= 0 or category not in {"physical", "special"}:
            if move_id not in PROTECT:
                has_status = True
            continue
        for ally in allies:
            best = max(best, _hit_fraction(
                foe, ally, str(move.get("type") or ""), category, power, 1.0, observation, screens, move_id=move_id,
            ))
    if best <= 0:
        return False
    if has_status and best < 0.25:
        return False
    return True


def _foe_has_bench(foe: dict, observation: dict) -> bool:
    field = {
        fold_species(mon.get("species") or mon.get("name"))
        for mon in (observation.get("opponent_active_pokemon") or observation.get("opponent_active") or [])
        if isinstance(mon, dict) and not is_fainted(mon)
    }
    field.add(fold_species(foe.get("species") or foe.get("name")))
    for key in ("opponent_team", "opponent_roster", "opponent_pokemon"):
        raw = observation.get(key) or []
        if isinstance(raw, dict):
            raw = list(raw.values())
        if not isinstance(raw, list):
            continue
        for mon in raw:
            if not isinstance(mon, dict) or is_fainted(mon):
                continue
            if fold_species(mon.get("species") or mon.get("name")) not in field:
                return True
    return False


def _regenerator_bonus(current: dict | None) -> float:
    """A third of max HP, capped at the missing HP, when this Pokémon pivots out."""
    if not current or is_fainted(current) or ability_of(current) != "regenerator" or _at_full_hp(current):
        return 0.0
    healed = min(1.0 / 3.0, max(0.0, 1.0 - hp_fraction(current)))
    return 100.0 * healed


def _status_blocked(actor: dict, move_id: str, foe: dict | None, observation: dict) -> bool:
    """This status move does not land on this foe."""
    if not foe or is_fainted(foe):
        return True
    entry = _move_entry(move_id)
    flags = entry.get("flags") or {}
    if not isinstance(flags, dict):
        flags = {}
    if ability_of(foe) == "goodasgold":
        return True
    if ability_of(foe) == "magicbounce" and flags.get("reflectable"):
        return True
    if ability_of(actor) == "prankster" and "dark" in mon_types(foe) and float((entry.get("basePower") or 0)) <= 0:
        return True
    if flags.get("sound") and ability_of(foe) == "soundproof":
        return True
    if flags.get("powder") and _powder_immune(foe):
        return True
    if _terrain(observation) == "mistyterrain" and _is_grounded(foe):
        return True
    status = str(entry.get("status") or "")
    if status == "slp" and _terrain(observation) == "electricterrain" and _is_grounded(foe):
        return True
    if status and _major_status(foe):
        return True
    if status == "brn" and _burn_immune(foe):
        return True
    if status == "par" and _paralysis_immune(foe):
        return True
    return False


def _physical_threat(foe: dict, actor: dict, observation: dict) -> float:
    best = 0.0
    for move in moves_for(foe):
        if str(move.get("category") or "") != "physical":
            continue
        best = max(best, _hit_fraction(
            foe, actor, str(move.get("type") or ""), "physical",
            float(move.get("base_power") or 0), 1.0, observation,
            observation.get("side_conditions"),
            move_id=str(move.get("id") or move.get("name") or ""),
        ))
    return best


def _category_threat(foe: dict, actor: dict, observation: dict, category: str) -> float:
    best = 0.0
    for move in moves_for(foe):
        if str(move.get("category") or "") != category:
            continue
        best = max(best, _hit_fraction(
            foe, actor, str(move.get("type") or ""), category,
            float(move.get("base_power") or 0), 1.0, observation,
            observation.get("side_conditions"),
            move_id=str(move.get("id") or move.get("name") or ""),
        ))
    return best


def _moves_including_status(mon: dict | None) -> list[dict]:
    """Moves on the Pokémon or its card, including status moves."""
    if not mon:
        return []
    listed = _listed_moves(mon.get("moves") or mon.get("known_moves") or [], keep_status=True)
    if listed or mon.get("moves") or mon.get("known_moves"):
        return listed
    card = _known_card(mon)
    return _listed_moves((card or {}).get("moves") or [], keep_status=True)


def _support_moves(foe: dict) -> list[str]:
    found = []
    for move in _moves_including_status(foe):
        move_id = fold_species(move.get("id") or move.get("name"))
        category = str(move.get("category") or "")
        if category == "status" or move_id in PROTECT | SPEED_CONTROL | REDIRECT | {"spore", "willowisp", "taunt", "encore", "partingshot"}:
            found.append(move_id)
    return found


def _score_sleep(info: dict, actor: dict, foe: dict, observation: dict) -> float:
    threat = _damage_into_side(foe, actor, observation)
    score = (70.0 + 110.0 * min(threat, 1.5)) * float(info.get("accuracy") or 1)
    faint = _faint_chance_before_move(actor, _move_priority(info, actor, observation), [foe], observation)
    return score * max(0.0, 1.0 - faint)


def _score_will_o_wisp(info: dict, actor: dict, foe: dict, observation: dict) -> float:
    physical = _physical_threat(foe, actor, observation)
    if physical <= 0:
        return 12.0 * float(info.get("accuracy") or 1)
    return (50.0 + 80.0 * min(physical, 1.2)) * float(info.get("accuracy") or 1)


def _score_taunt(foe: dict) -> float:
    moves = _support_moves(foe)
    if not moves:
        return 14.0
    score = 22.0 + 10.0 * min(len(moves), 4)
    if any(move in PROTECT for move in moves):
        score += 28.0
    if any(move in SPEED_CONTROL | REDIRECT | {"spore", "willowisp", "taunt", "encore", "partingshot"} for move in moves):
        score += 50.0
    return score


def _score_encore(observation: dict, foe: dict) -> float:
    if _species_key(foe) in (_PROTECT_SKIP.get(_session_key(observation)) or set()):
        return 100.0
    if _support_moves(foe):
        return 46.0
    return 16.0


def _score_screen(info: dict, actor: dict, foes: list[dict], observation: dict, screen: str) -> float:
    if _screen_up(observation, screen) or side_has(observation.get("side_conditions"), screen):
        return -400.0
    category = "physical" if screen == "reflect" else "special"
    pressure = 0.0
    for foe in foes:
        if foe and not is_fainted(foe):
            pressure = max(pressure, _category_threat(foe, actor, observation, category))
    score = 32.0 + 80.0 * min(pressure, 1.5)
    if len(_live_side(observation)) > 1:
        score += 16.0
    return score


def _score_parting_shot(actor: dict, foe: dict, observation: dict) -> float:
    score = 36.0
    if _pressure(actor, [foe], observation) >= 0.35:
        score += 36.0
    if hp_fraction(actor) < 0.55:
        score += 28.0
    if _has_negative_stage(actor):
        score += 18.0
    return score


def _score_recover(info: dict, actor: dict, foes: list[dict], observation: dict, *, delayed: bool) -> float:
    missing = 1.0 - hp_fraction(actor)
    if missing < 0.2:
        return 6.0
    healed = min(0.5, missing)
    score = 28.0 + 130.0 * healed
    if delayed:
        score *= 0.7
    faint = _faint_chance_before_move(actor, _move_priority(info, actor, observation), foes, observation)
    return score * max(0.0, 1.0 - faint)


def _main_dealers(party: list[dict], skip: set[str]) -> list[dict]:
    """The side's real attackers, not a setter or a Pokémon that only supports.

    A Pokémon whose best hit is well below the hardest hitter on that side is
    left out, so a slow redirector does not hide a fast attacker. Unknown
    moves stay in: they might be the attacker.
    """
    living = []
    for mon in party:
        if not mon or is_fainted(mon) or _species_key(mon) in skip:
            continue
        if moves_for(mon) == [] and (mon.get("moves") or mon.get("known_moves")):
            continue
        living.append(mon)
    if not living:
        return []
    offenses = [(mon, _offense_potential(mon)) for mon in living]
    known = [off for _, off in offenses if off]
    if not known:
        return living
    bar = 0.6 * max(known)
    return [mon for mon, off in offenses if off is None or off >= bar]


def _trick_room_helps_them(observation: dict, plan: dict) -> bool:
    """True when every opposing attacker is slower than every one of ours.

    Under Trick Room that is the order that moves their damage first.
    """
    setter = fold_species(plan.get("setter"))
    ours = _main_dealers(list(_our_bench(observation).values()), {setter} if setter else set())
    theirs = _main_dealers(_opponent_party(observation), set())
    if not ours or not theirs:
        return False
    our_floor = min(speed(mon, _tailwind_up(observation)) for mon in ours)
    their_tail = _tailwind_up(observation, opponent=True)
    return all(speed(foe, their_tail) < our_floor for foe in theirs)


def _brought_dealers(observation: dict, plan: dict) -> list[dict]:
    """Attackers on the brought four, without the setter."""
    setter = fold_species(plan.get("setter"))
    return _main_dealers(list(_our_bench(observation).values()), {setter} if setter else set())


def _benefits_from(mon: dict, mode: str) -> bool | None:
    """Whether this Pokémon uses the weather. None means the set is unknown."""
    types = set(mon_types(mon))
    ability = ability_of(mon)
    move_ids = _mon_move_ids(mon)
    known = bool(move_ids or mon.get("moves") or mon.get("known_moves"))
    if mode == "rain":
        if "water" in types or ability == "swiftswim" or move_ids & (RAIN_ACCURACY | {"electroshot", "weatherball"}):
            return True
        return None if not types and not known else False
    if mode == "sun":
        fire_move = any(fold_species(_move_entry(move_id).get("type")) == "fire" for move_id in move_ids)
        if (
            ability in {"chlorophyll", "protosynthesis", "flowergift"}
            or "fire" in types
            or fire_move
            or move_ids & (_SUN_MOVES | {"weatherball"})
        ):
            return True
        return None if not types and not known else False
    if mode == "sand":
        if ability in {"sandrush", "sandforce"} or types & {"rock", "ground", "steel"} or "weatherball" in move_ids:
            return True
        return None if not types and not known else False
    return None


def _weather_benefits_us(observation: dict | None, plan: dict) -> bool:
    """True when a brought attacker uses the weather. The setter does not count."""
    if not observation or plan.get("mode") not in {"rain", "sun", "sand"}:
        return True
    dealers = _brought_dealers(observation, plan)
    if not dealers:
        return True
    flags = [_benefits_from(mon, plan["mode"]) for mon in dealers]
    if any(flag is True for flag in flags):
        return True
    return any(flag is None for flag in flags)


def _major_attackers(observation: dict, plan: dict | None) -> list[dict]:
    """Our damage dealers. A Tailwind setter is left out when other attackers are there."""
    if plan:
        dealers = _brought_dealers(observation, plan)
        if dealers:
            return dealers
    return _main_dealers(list(_our_bench(observation).values()), set())


def _attackers_already_faster(observation: dict | None, plan: dict | None) -> bool:
    """True when every major attacker of ours already moves before every one of theirs.

    Tailwind does not change that order. Choice Scarf, paralysis, and the
    opponent's Tailwind are included. A speed tie is not already ahead, because
    the double would still move our side first.
    """
    if not observation:
        return False
    ours = _major_attackers(observation, plan)
    theirs = _main_dealers(_opponent_party(observation), set())
    if not ours or not theirs:
        return False
    their_tail = _tailwind_up(observation, opponent=True)
    our_floor = min(speed(mon, False) for mon in ours)
    return all(speed(foe, their_tail) < our_floor for foe in theirs)


def _tailwind_benefits_us(observation: dict | None, plan: dict) -> bool:
    """True when doubling Speed lets a brought attacker move ahead of one of theirs."""
    if not observation:
        return True
    if _attackers_already_faster(observation, plan):
        return False
    ours = _brought_dealers(observation, plan)
    theirs = _main_dealers(_opponent_party(observation), set())
    if not ours or not theirs:
        return True
    their_tail = _tailwind_up(observation, opponent=True)
    for mon in ours:
        before = speed(mon, False)
        after = speed(mon, True)
        for foe in theirs:
            foe_speed = speed(foe, their_tail)
            if before < foe_speed < after:
                return True
    return False


def _score_status(info: dict, actor: dict, foes: list[dict], observation: dict, target: int = 0, slot: int = 0) -> float:
    move_id = info["move_id"]
    our_tailwind = _tailwind_up(observation)
    foe_tailwind = _tailwind_up(observation, opponent=True)
    our_speed = speed(actor, our_tailwind)
    live_speeds = [speed(foe, foe_tailwind) for foe in foes if not is_fainted(foe)]
    slower = any(theirs > our_speed for theirs in live_speeds)
    trick_room = _trick_room_up(observation)
    plan = _battle_plan(observation)
    if move_id == "tailwind":
        if _tailwind_forbidden(observation):
            return -TAILWIND_UNDER_ROOM
        if (
            plan
            and plan["mode"] == "trickroom"
            and not our_tailwind
            and _trick_room_setter_alive(observation)
        ):
            return -400.0
        if not our_tailwind and _attackers_already_faster(observation, plan):
            # Every attacker already moves first. The double spends the turn.
            return -400.0
        score = _tailwind_score(actor, foes, observation, info)
        if plan and plan["speed"] == "tailwind" and not our_tailwind and not trick_room:
            # The core can be brought beside two Pokémon the double does not
            # help. Setting it is then a lost turn. The flip score already
            # counts a slow attacker still on the bench.
            brought = observation.get("your_roster") or observation.get("team")
            if isinstance(brought, list) and len(brought) >= 2 and not _tailwind_benefits_us(observation, plan):
                return -400.0
        return score
    if move_id == "trickroom":
        if trick_room:
            # A second Trick Room ends the field. A Trick Room team never
            # spends the turn undoing the room its attackers are waiting on.
            if plan and plan["mode"] == "trickroom":
                return -400.0
            # Ending it helps when every live foe is slower, so the field is
            # letting all of them move first.
            if live_speeds and all(theirs < our_speed for theirs in live_speeds):
                return 42
            return -400
        if plan and plan["mode"] == "trickroom":
            # The brought attackers are the side the room moves. A finished
            # core can still be the fast pair, and then the room moves the
            # opponent first. Choice Scarf and Tailwind are part of the comparison.
            if _trick_room_helps_them(observation, plan):
                return -400.0
            return 520.0
        return 42 if slower else 8
    if move_id in SPEED_CONTROL:
        # Under Trick Room a slower foe moves first, so slowing it down helps it.
        if trick_room:
            return 4
        return 42 if slower else 8
    if move_id in NEEDS_ALLY and len(_live_side(observation)) <= 1:
        # No partner is on the field. The pair search also drops this when the
        # other slot stays empty, including when this score was computed first.
        return -20
    if move_id in REDIRECT:
        if plan and _setup_redirect(plan, observation):
            return 360.0
        return 30
    if move_id in HELPING:
        return 24
    if move_id in SETUP:
        return 26 if hp_fraction(actor) > 0.7 else 6
    aimed = [foe for foe in _recipients(target, foes) if foe and not is_fainted(foe)]
    entry = _move_entry(move_id)
    status = str(entry.get("status") or "")
    blocked = bool(aimed) and _status_blocked(actor, move_id, aimed[0], observation)
    if status == "slp" or move_id in {"spore", "sleeppowder", "hypnosis"}:
        if not aimed or blocked:
            return -30
        return _score_sleep(info, actor, aimed[0], observation) + _setup_status_bonus(move_id, aimed[0], observation)
    if status == "brn" or move_id == "willowisp":
        if not aimed or blocked:
            return -30
        return _score_will_o_wisp(info, actor, aimed[0], observation)
    if move_id == "taunt" or entry.get("volatileStatus") == "taunt":
        if not aimed or blocked:
            return -30
        return _score_taunt(aimed[0]) + _setup_status_bonus(move_id, aimed[0], observation)
    if move_id == "encore" or entry.get("volatileStatus") == "encore":
        if not aimed or blocked:
            return -30
        return _score_encore(observation, aimed[0])
    screen = move_id if move_id in {"reflect", "lightscreen"} else str(entry.get("sideCondition") or "")
    if screen in {"reflect", "lightscreen"}:
        return _score_screen(info, actor, foes, observation, screen)
    if move_id == "partingshot":
        if not aimed or blocked:
            return -30
        return _score_parting_shot(actor, aimed[0], observation)
    if move_id == "wish" or str(entry.get("slotCondition") or "").lower() == "wish":
        return _score_recover(info, actor, foes, observation, delayed=True)
    if entry.get("heal") or move_id in {"recover", "roost", "softboiled", "slackoff", "moonlight", "morningsun", "synthesis", "shoreup"}:
        return _score_recover(info, actor, foes, observation, delayed=False)
    return 7


def _damage_points(actor: dict | None, foes: list[dict], observation: dict) -> float:
    """Best damage this Pokémon can deal right now, in attack-score points."""
    if not actor or is_fainted(actor):
        return 0.0
    screens = observation.get("opponent_side_conditions")
    best = 0.0
    for move in moves_for(actor):
        move_id = fold_species(move.get("id") or move.get("name"))
        power = float(move.get("base_power") or 0)
        if power <= 0 and move_id not in PERCENT_HP_MOVES:
            continue
        category = str(move.get("category") or "")
        move_type = str(move.get("type") or "")
        accuracy = _field_accuracy(move_id, float(move.get("accuracy") or 1), observation)
        targets = [0] if _move_hits_both_foes(move) else [1, 2]
        for target in targets:
            recipients = [foe for foe in _recipients(target, foes) if foe and not is_fainted(foe)]
            if not recipients:
                continue
            total = 0.0
            for foe in recipients:
                fraction = _hit_fraction(
                    actor, foe, move_type, category, power, 1.0, observation, screens, move_id=move_id,
                )
                fraction *= _spread_scale(move_id, target, recipients, observation)
                if fraction <= 0:
                    continue
                piece = 100.0 * min(fraction, 1.0)
                if fraction >= 1:
                    piece += 35.0
                total += piece * accuracy
            best = max(best, total)
    return best


def _protect_stops_points(user: dict, foes: list[dict], observation: dict) -> float:
    """Points for the damage Protect actually keeps off this Pokémon."""
    total = 0.0
    knocked_out = False
    for foe in foes:
        if not foe or is_fainted(foe):
            continue
        if _we_move_first(user, foe, observation) and _our_hit_kos(user, foe, observation):
            continue
        raw = _incoming_fraction(foe, user, observation)
        through = _incoming_fraction(foe, user, observation, blocked_by_protect=True)
        prevented = max(0.0, raw - through)
        if prevented <= 0:
            continue
        total += prevented
        if prevented >= 1:
            knocked_out = True
    if total <= 0:
        return 0.0
    points = 100.0 * min(total, 1.5)
    if knocked_out:
        points += 35.0
    return points


def _tailwind_protect_bonus(
    first: dict,
    second: dict,
    actor_a: dict | None,
    actor_b: dict | None,
    foes: list[dict],
    observation: dict,
) -> float:
    """Protect beside Tailwind only when the hit it stops is worth the attack it gives up.

    The bonus is the incoming damage Protect keeps off this Pokémon, minus the
    damage that Pokémon would deal by attacking instead. A speed flip after
    Tailwind adds a small amount on top. It can be negative, so a knockout
    wins the slot.
    """
    if _folded_move(first) == "tailwind" and _folded_move(second) in PROTECT:
        user, choice = actor_b, second
    elif _folded_move(second) == "tailwind" and _folded_move(first) in PROTECT:
        user, choice = actor_a, first
    else:
        return 0.0
    if not user or is_fainted(user) or _protect_is_repeated(observation, int(choice.get("slot") or 0)):
        return 0.0
    live = [foe for foe in foes if foe and not is_fainted(foe)]
    if not live:
        return 0.0
    incoming = _protect_stops_points(user, live, observation)
    outgoing = _damage_points(user, live, observation)
    if incoming <= 0 and outgoing <= 0:
        return 0.0
    bonus = incoming - outgoing
    foe_tail = side_has(observation.get("opponent_side_conditions"), "tailwind")
    before = speed(user, False)
    after = speed(user, True)
    flips = sum(1 for foe in live if before <= speed(foe, foe_tail) < after)
    if flips and incoming > 0:
        bonus += 20.0 * min(flips, 2)
    return bonus


def _torkoal_protect_room(
    first: dict,
    second: dict,
    actor_a: dict | None,
    actor_b: dict | None,
    foes: list[dict],
    observation: dict,
) -> float:
    """Torkoal Protects on the turn Trick Room goes up, then Eruption is full."""
    if _trick_room_up(observation):
        return 0.0
    plan = _battle_plan(observation)
    if not plan or plan.get("mode") != "trickroom":
        return 0.0
    for protect_choice, protect_actor, other in (
        (first, actor_a, second),
        (second, actor_b, first),
    ):
        if _folded_move(protect_choice) not in PROTECT or _folded_move(other) != "trickroom":
            continue
        if _species_key(protect_actor) != "torkoal":
            continue
        # A faster foe hits first and cuts Eruption. Protect spends the turn
        # so the next one is at full HP under the room.
        if not any(
            foe and not is_fainted(foe) and _acts_before(foe, 0, protect_actor, 0, observation)
            for foe in foes
        ):
            return 0.0
        return TORKOAL_PROTECT_ROOM
    return 0.0


def _synergy(
    first: dict,
    second: dict,
    actor_a: dict | None = None,
    actor_b: dict | None = None,
    foes: list[dict] | None = None,
    observation: dict | None = None,
) -> float:
    bonus = 0.0
    ids = {_folded_move(first), _folded_move(second)}
    # Two Tailwinds set the same field. One of the moves does nothing.
    if _folded_move(first) == "tailwind" and _folded_move(second) == "tailwind":
        bonus -= 700
    # Two Trick Rooms toggle the field off. The second click undoes the first.
    if _folded_move(first) == "trickroom" and _folded_move(second) == "trickroom":
        bonus -= 700
    powers = [
        (first.get("info") or {}).get("base_power", 0) if first["kind"] == "move" else 0,
        (second.get("info") or {}).get("base_power", 0) if second["kind"] == "move" else 0,
    ]
    if ids & PROTECT and max(powers) > 0:
        bonus += 16
    if "coaching" in ids and max(powers) > 0:
        bonus += 20
    bonus += _torkoal_protect_room(first, second, actor_a, actor_b, foes or [], observation or {})
    if "fakeout" in ids and max(powers) > 0:
        bonus += 12
    bonus += _tailwind_protect_bonus(first, second, actor_a, actor_b, foes or [], observation or {})
    bonus -= _tailwind_into_their_room(first, second, actor_a, actor_b, foes or [], observation or {})
    if (
        first["kind"] == "move"
        and second["kind"] == "move"
        and first.get("target", 0) > 0
        and first.get("target") == second.get("target")
    ):
        bonus += 8
    bonus += _ko_coverage(first, second, actor_a, actor_b, foes or [], observation or {})
    if first["kind"] == "switch" and second["kind"] == "switch":
        bonus -= 8
        bonus -= _setter_double_switch_penalty(first, second, observation)
    return bonus


def _single_foe(choice: dict, foes: list[dict]) -> dict | None:
    """The one opposing Pokémon a single-target damaging move is aimed at."""
    if choice.get("kind") != "move":
        return None
    target = int(choice.get("target") or 0)
    if target not in (1, 2) or target > len(foes):
        return None
    info = choice.get("info") or {}
    move_id = fold_species(info.get("move_id") or choice.get("move_id"))
    if float(info.get("base_power") or 0) <= 0 and move_id not in PERCENT_HP_MOVES:
        return None
    foe = foes[target - 1]
    if not foe or is_fainted(foe):
        return None
    return foe


def _targeted_damage(
    actor: dict,
    foe: dict,
    choice: dict,
    foes: list[dict],
    observation: dict,
    *,
    protect: bool,
) -> tuple[float, float]:
    """Damage fraction into this foe, and the points that hit adds to the move.

    ``protect`` applies the same 0.15 factor the move score uses when this foe
    is expected to Protect. The fraction itself does not change.
    """
    info = choice.get("info") or {}
    move_id = fold_species(info.get("move_id") or choice.get("move_id"))
    target = int(choice.get("target") or 0)
    if _priority_blocked(info, actor, target, foes, observation):
        return 0.0, 0.0
    if move_id == "suckerpunch" and not _sucker_punch_lands(foe, foes, observation):
        return 0.0, 0.0
    if _psychic_terrain_blocks(_move_priority(info, actor, observation), foe, observation):
        return 0.0, 0.0
    category = str(info.get("category") or "")
    power = float(info.get("base_power") or 0)
    screens = observation.get("opponent_side_conditions")
    stamina_hits = _stamina_multihit_fraction(
        actor, foe, str(info.get("move_type") or ""), category, power, 1.0, observation, screens, move_id,
    )
    fraction = _hit_fraction(
        actor, foe, str(info.get("move_type") or ""), category, power, 1.0, observation, screens, move_id=move_id,
    ) if stamina_hits is None else stamina_hits
    if stamina_hits is not None and fraction < 1:
        return 0.0, 0.0
    fraction *= _spread_scale(move_id, target, [foe], observation)
    if fraction <= 0:
        return 0.0, 0.0
    weight = float(info.get("accuracy") or 1) * _threat_weights(foes).get(id(foe), 1.0)
    if protect and id(foe) in _expected_protect_ids(foes, observation) and not _hits_through_protect(actor, move_id, category):
        weight *= PROTECT_CONNECT_FACTOR
    capped = _hits_partner(move_id) and _partner_alive(observation)
    piece = 100 * (min(fraction, 1.0) if capped else fraction)
    value = piece * weight
    if fraction >= 1:
        value += 35 * weight
    value -= _recoil_cost(move_id, actor, foe, fraction) * weight
    if move_id == "knockoff":
        value += _knock_off_bonus(foe) * weight
    if value > 0:
        priority = _move_priority(info, actor, observation)
        value *= 1.0 - _faint_chance_before_move(actor, priority, foes, observation)
    return fraction, value


def _ko_coverage(
    first: dict,
    second: dict,
    actor_a: dict | None,
    actor_b: dict | None,
    foes: list[dict],
    observation: dict,
) -> float:
    """One knockout is enough. The other attack hits the other foe.

    Two single-target moves that both knock out the same foe lose the smaller
    hit, because that damage does not land twice. A split that keeps one of
    those knockouts and damages the remaining foe counts the knockout in full,
    so a likely Protect does not make both slots leave it.
    """
    if actor_a is None or actor_b is None:
        return 0.0
    foe_a = _single_foe(first, foes)
    foe_b = _single_foe(second, foes)
    if foe_a is None or foe_b is None:
        return 0.0
    if foe_a is foe_b:
        fraction_a, value_a = _targeted_damage(actor_a, foe_a, first, foes, observation, protect=True)
        fraction_b, value_b = _targeted_damage(actor_b, foe_b, second, foes, observation, protect=True)
        if fraction_a >= 1 and fraction_b >= 1:
            return -min(max(value_a, 0.0), max(value_b, 0.0))
        return 0.0
    bonus = 0.0
    for stay, stay_actor, stay_foe, other, other_actor, other_foe in (
        (first, actor_a, foe_a, second, actor_b, foe_b),
        (second, actor_b, foe_b, first, actor_a, foe_a),
    ):
        stay_fraction, discounted = _targeted_damage(stay_actor, stay_foe, stay, foes, observation, protect=True)
        if stay_fraction < 1:
            continue
        partner_fraction, _partner_value = _targeted_damage(
            other_actor, stay_foe, other, foes, observation, protect=True,
        )
        if partner_fraction < 1:
            continue
        other_fraction, _other_value = _targeted_damage(
            other_actor, other_foe, other, foes, observation, protect=True,
        )
        if other_fraction <= 0:
            continue
        _full_fraction, full = _targeted_damage(stay_actor, stay_foe, stay, foes, observation, protect=False)
        bonus = max(bonus, full - discounted)
    return max(0.0, bonus)


def _spread_scale(move_id: object, target: int, recipients: list[dict], observation: dict) -> float:
    """Doubles spread modifier. Earthquake stays at 0.75 while a partner is out.

    A target of 0 reaches every live foe. A named foe slot is one foe, but an
    all-adjacent move still hits the partner, so it is a spread whenever that
    partner is on the field. One Pokémon and no partner is full power.
    """
    live_foes = sum(1 for foe in recipients if foe and not is_fainted(foe))
    foe_hits = live_foes if target == 0 else min(live_foes, 1)
    partner = _hits_partner(move_id) and _partner_alive(observation)
    if foe_hits + (1 if partner else 0) > 1:
        return 0.75
    return 1.0


def _partner_alive(observation: dict | None) -> bool:
    actives = (observation or {}).get("active_pokemon") or []
    if not isinstance(actives, list):
        return False
    return sum(1 for mon in actives if isinstance(mon, dict) and not is_fainted(mon)) >= 2


def _friendly_fire(choice: dict, ally: dict | None, observation: dict) -> float:
    """Expected damage this move deals our partner, weighed against clicking it.

    Absorb abilities, Levitate, and type immunities take nothing. Telepathy
    ignores every hit from its partner. Earthquake, Surf, and the other
    all-adjacent moves hit the partner whichever foe slot the template names.
    A small splash costs its damage percent. A chunk of the partner is
    weighed again, so a safer move wins unless the spread is doing much more.
    Knocking the partner out costs as much as losing that Pokémon.
    """
    if choice["kind"] != "move" or is_fainted(ally):
        return 0.0
    info = choice.get("info") or {}
    move_id = info.get("move_id") or ""
    target = choice.get("target") or 0
    spread = _hits_partner(move_id)
    hits_ally = spread or (target < 0 and info.get("base_power", 0) > 0 and move_id not in ALLY_BENEFIT)
    if not hits_ally or ability_of(ally) == "telepathy":
        return 0.0
    fraction = _hit_fraction(
        info.get("_actor") or {},
        ally,
        info.get("move_type") or "",
        info.get("category") or "",
        float(info.get("base_power") or 0),
        float(info.get("accuracy") or 1),
        observation,
        observation.get("side_conditions"),
        move_id=move_id,
        allied=True,
    )
    if spread:
        fraction *= 0.75
    if fraction <= 0:
        return 0.0
    dealt = min(fraction, 1.5)
    cost = 100 * dealt
    if dealt >= 0.30:
        cost += 160 * min(dealt, 1.0)
    if dealt >= 1:
        cost += 100
    return cost


def _ignores_ground(mon: dict | None) -> bool:
    if not mon:
        return False
    if "flying" in mon_types(mon):
        return True
    return ability_of(mon) in {"levitate", "eartheater"} or item_of(mon) == "airballoon"


def _multihit_spec(move_id: str) -> object:
    """The ``multihit`` field from moves.json: an int, a ``[min, max]`` pair, or None."""
    folded = fold_species(move_id)
    if "multihit" in _move_entry(folded):
        return _move_entry(folded).get("multihit")
    if folded == "surgingstrikes":
        return 3
    if folded in {"iciclespear", "scaleshot", "bulletseed", "rockblast", "pinmissile", "tailslap"}:
        return [2, 5]
    return None


def _stamina_hit_schedule(move_id: str) -> list[tuple[float, bool]]:
    """Each hit's power scale, and whether that hit is a critical hit.

    A 2–5 hit move is checked at five hits, because that is the roll that
    gives Stamina five Defense stages. Surging Strikes is three critical hits.
    Triple Axel and Triple Kick climb in power. Population Bomb and Dragon
    Darts use the fixed count from moves.json.
    """
    folded = fold_species(move_id)
    if folded == "surgingstrikes":
        return [(1.5, True), (1.5, True), (1.5, True)]
    spec = _multihit_spec(move_id)
    if folded in {"tripleaxel", "triplekick"}:
        hits = spec if isinstance(spec, int) else 3
        return [(float(hit), False) for hit in range(1, hits + 1)]
    if isinstance(spec, list):
        return [(1.0, False)] * 5
    if isinstance(spec, int) and spec > 1:
        return [(1.0, False)] * spec
    return []


def _multi_hit_multiplier(move_id: str, attacker: dict | None) -> float:
    """Turns a one-hit catalog power into the hits this card actually deals.

    Surging Strikes is always three hits and always a critical hit. Loaded Dice
    makes a 2–5 hit move strike 4 or 5 times; without it the average is 3.
    A fixed count comes from moves.json: Dragon Darts is 2, Population Bomb is
    10 hits that each check accuracy and stop on a miss. Triple Axel hits at
    1x, then 2x, then 3x the listed power.
    """
    folded = fold_species(move_id)
    if folded == "surgingstrikes":
        return 3 * 1.5
    spec = _multihit_spec(move_id)
    if isinstance(spec, list):
        return 4.5 if item_of(attacker) == "loadeddice" else 3
    if folded in {"tripleaxel", "triplekick"}:
        hits = spec if isinstance(spec, int) else 3
        return float(sum(range(1, hits + 1)))
    if folded == "populationbomb" and isinstance(spec, int) and spec > 1:
        accuracy = _move_entry(folded).get("accuracy")
        chance = 0.9 if accuracy in (None, True) else float(accuracy) / (100.0 if float(accuracy) > 1 else 1.0)
        chance = max(0.0, min(0.99, chance))
        return chance * (1 - chance ** spec) / (1 - chance)
    if isinstance(spec, int) and spec > 1:
        return float(spec)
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


def _flail_power(ratio: float) -> float:
    """Flail and Reversal power from the user's remaining HP.

    The steps are the ones the game uses: 20 above 33/48 HP, then 40, 80,
    100, 150, and 200 below 2/48.
    """
    p = int(max(0.0, min(1.0, ratio)) * 48)
    if p < 2:
        return 200.0
    if p < 5:
        return 150.0
    if p < 10:
        return 100.0
    if p < 17:
        return 80.0
    if p < 33:
        return 40.0
    return 20.0


def _with_hp_ratio(mon: dict, ratio: float) -> dict:
    """A copy of this Pokémon at a new remaining-HP fraction."""
    copied = dict(mon)
    copied["current_hp_fraction"] = max(0.0, min(1.0, ratio))
    if copied.get("current_hp") == 0:
        copied.pop("current_hp", None)
    return copied


def _hp_power_moves(mon: dict | None) -> list[str]:
    """Moves this Pokémon has whose power depends on its own HP."""
    if not mon:
        return []
    found = set(_mon_move_ids(mon))
    raw = mon.get("moves") or mon.get("known_moves") or []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str):
                found.add(fold_species(entry))
            elif isinstance(entry, dict):
                found.add(fold_species(entry.get("id") or entry.get("name") or entry.get("move")))
    found.discard("")
    return [move for move in found if move in USER_HP_POWER or move in LOW_HP_POWER]


def _hp_scaled_output(attacker: dict, allies: list[dict], observation: dict | None) -> float:
    """Best HP-scaled move, as bars of HP it removes from our side.

    Eruption, Water Spout, and Dragon Energy hit both Pokémon at the doubles
    0.75. Each Pokémon can contribute at most one bar. Flail and Reversal hit
    one Pokémon, so only the harder target counts.
    """
    screens = (observation or {}).get("side_conditions")
    live = [ally for ally in allies if ally and not is_fainted(ally)]
    if not live:
        return 0.0
    best = 0.0
    for move_id in _hp_power_moves(attacker):
        if move_id in USER_HP_POWER:
            move_type, category, power = USER_HP_POWER[move_id]
            spread = 0.75 if len(live) > 1 else 1.0
            parts = []
            for ally in live:
                fraction = _hit_fraction(
                    attacker, ally, move_type, category, power, 1.0, observation, screens, move_id=move_id,
                )
                parts.append(min(max(fraction, 0.0) * spread, 1.0))
            side = sum(parts)
        else:
            move_type, category = LOW_HP_POWER[move_id]
            power = _flail_power(hp_fraction(attacker))
            side = 0.0
            for ally in live:
                fraction = _hit_fraction(
                    attacker, ally, move_type, category, power, 1.0, observation, screens, move_id=move_id,
                )
                side = max(side, min(max(fraction, 0.0), 1.0))
        best = max(best, side)
    return best


def _hp_cut_bonus(foe: dict | None, dealt: float, observation: dict | None, actor: dict | None = None) -> float:
    """Points for the HP-scaled damage a chip removes, or adds, on this foe.

    A knockout adds nothing here. Removing the Pokémon is already in the
    knockout bonus. Crush Grip, Wring Out, and Hard Press scale with the
    target's HP, so chipping the user does not change them.
    """
    if not foe or is_fainted(foe) or dealt <= 0 or dealt >= 1 or not _hp_power_moves(foe):
        return 0.0
    allies = _live_side(observation or {})
    if not allies and actor and not is_fainted(actor):
        allies = [actor]
    if not allies:
        return 0.0
    before = _hp_scaled_output(foe, allies, observation)
    after = _hp_scaled_output(_with_hp_ratio(foe, hp_fraction(foe) * (1.0 - dealt)), allies, observation)
    return 100.0 * HP_CUT_TURNS * (before - after)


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
    allied: bool = False,
) -> float:
    """Estimated damage as a fraction of the defender's remaining HP.

    The result is multiplied by ``accuracy``. Pass 1 when the question is
    whether a hit that lands knocks the defender out. ``allied`` marks a hit
    on our own partner, whose Intimidate does not lower the attacker.
    """
    if fold_species(move_id) in PERCENT_HP_MOVES:
        if is_fainted(defender) or _type_effect(move_id, move_type, mon_types(defender)) == 0:
            return 0.0
        return 0.5 * max(0.0, min(1.0, accuracy))
    if not attacker or is_fainted(defender) or power <= 0:
        return 0.0
    move_type, power = _move_as_used(attacker, move_id, move_type, power, observation)
    folded_move = fold_species(move_id)
    if folded_move in USER_HP_POWER:
        power *= hp_fraction(attacker)
    elif folded_move in LOW_HP_POWER:
        power = _flail_power(hp_fraction(attacker))
    if fold_species(move_id) == "knockoff" and _removable_item(defender):
        power *= 1.5
    if power <= 0:
        return 0.0
    if category not in {"physical", "special"}:
        physical = battle_stat(attacker, "atk") / max(1.0, battle_stat(defender, "def"))
        special = battle_stat(attacker, "spa") / max(1.0, battle_stat(defender, "spd"))
        category = "physical" if physical >= special else "special"
    attack_stat, defense_stat, uses_target_attack = _attack_defense_stats(move_id, category)
    attack_source = defender if uses_target_attack else attacker
    # Unaware ignores the other Pokémon's stages. Ruin lowers one stat of every
    # other Pokémon on the field, and it does not stack with itself.
    ignore_attack_stages = ability_of(defender) == "unaware" and not uses_target_attack
    ignore_attack_stages = ignore_attack_stages or (ability_of(attacker) == "unaware" and uses_target_attack)
    ignore_defense_stages = ability_of(attacker) == "unaware"
    attack = battle_stat(attack_source, attack_stat, ignore_stages=ignore_attack_stages)
    attack *= _ruin_factor(attack_source, attack_stat, observation, (attacker, defender))
    ability = ability_of(attacker)
    guts = _guts_active(attacker) and not uses_target_attack
    if attack_stat == "atk" and not uses_target_attack and ability in {"hugepower", "purepower"}:
        attack *= 2
    if attack_stat == "atk" and guts:
        attack *= 1.5
    if (
        attack_stat == "atk"
        and not uses_target_attack
        and not allied
        and ability_of(defender) == "intimidate"
        and not isinstance((attack_source or {}).get("boosts"), dict)
    ):
        # Without reported stages, assume the Intimidate drop. Reported
        # stages already include it.
        attack *= stage_multiplier(-1)
    used_power = power * 1.5 if ability == "technician" and power <= 60 else power
    if fold_species(move_id) == "facade" and _statused(attack_source):
        used_power *= 2
    used_power *= _multi_hit_multiplier(move_id, attacker) if power_scale is None else power_scale
    effect = _type_effect(move_id, move_type, mon_types(defender))
    if move_type == "ground" and _ignores_ground(defender):
        effect = 0
    if ability_of(defender) in TYPE_IMMUNE.get(move_type, ()):
        effect = 0
    flags = _move_flags(move_id)
    if "sound" in flags and ability_of(defender) == "soundproof":
        effect = 0
    if "bullet" in flags and ability_of(defender) == "bulletproof":
        effect = 0
    if "powder" in flags and _powder_immune(defender):
        effect = 0
    if effect == 0:
        return 0.0
    defense = battle_stat(defender, defense_stat, ignore_stages=ignore_defense_stages)
    if crit and not ignore_defense_stages:
        # A critical hit ignores the defender's positive stages in the stat it hits.
        stage = boost_stage(defender, defense_stat)
        if stage > 0:
            defense /= stage_multiplier(stage)
    defense *= _ruin_factor(defender, defense_stat, observation, (attacker, defender))
    defense *= _defense_item_multiplier(item_of(defender), "physical" if defense_stat == "def" else "special")
    if defense_stat == "spd" and "rock" in mon_types(defender) and _sand_up(observation):
        defense *= 1.5
    stab = 1.5 if move_type and move_type in mon_types(attacker) else 1.0
    if stab > 1 and ability == "adaptability":
        stab = 2.0
    weather = weather_multiplier(move_type, (observation or {}).get("weather"))
    screen = screen_multiplier("physical" if defense_stat == "def" else category, screens)
    raw = ((2 * 50 / 5 + 2) * used_power * attack / max(defense, 1)) / 50 + 2
    damage = raw * DAMAGE_ROLL * stab * effect * weather * screen * accuracy
    damage *= _terrain_multiplier(move_type, attacker, observation)
    damage *= _grassy_ground_multiplier(move_id, defender, observation)
    damage *= _offense_item_multiplier(item_of(attacker), move_type, category, effect, attack_stat)
    damage *= _overlord_multiplier(attacker, observation)
    if (
        attack_stat == "atk"
        and _is_burned(attack_source)
        and not _guts_active(attack_source)
        and fold_species(move_id) != "facade"
    ):
        damage *= 0.5
    if ability_of(defender) == "multiscale" and _at_full_hp(defender):
        damage *= 0.5
    return damage / hp_remaining(defender)


_RUIN_STAT = {"tabletsofruin": "atk", "swordofruin": "def", "vesselofruin": "spa", "beadsofruin": "spd"}


def _field_pokemon(observation: dict | None) -> list[dict]:
    if not observation:
        return []
    found = []
    for key in ("active_pokemon", "opponent_active_pokemon", "opponent_active"):
        raw = observation.get(key) or []
        if isinstance(raw, dict):
            raw = list(raw.values())
        if isinstance(raw, list):
            found.extend(entry for entry in raw if isinstance(entry, dict))
    return found


def _ruin_factor(mon: dict | None, stat: str, observation: dict | None, company: tuple) -> float:
    """0.75 when another Pokémon on the field has the Ruin ability that lowers this stat."""
    ruin = next((ability for ability, lowered in _RUIN_STAT.items() if lowered == stat), "")
    if not ruin or not mon or ability_of(mon) == ruin:
        return 1.0
    for other in list(company) + _field_pokemon(observation):
        if other and other is not mon and not is_fainted(other) and ability_of(other) == ruin:
            return 0.75
    return 1.0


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
    category_filter: str = "",
    spread_only: bool = False,
) -> float:
    if _immobilized(attacker):
        return 0.0
    screens = (observation or {}).get("side_conditions")
    best = 0.0
    for move in moves_for(attacker):
        move_id = str(move.get("id") or move.get("name") or "")
        if fold_species(move_id) == "fakeout" and not _fake_out_ready(observation, attacker, side="foe"):
            continue
        if spread_only and not _move_hits_both_foes(move):
            continue
        category = str(move.get("category") or "")
        if category_filter and category != category_filter:
            continue
        if blocked_by_protect and _hits_through_protect(attacker, move_id, category):
            continue
        priority = _priority_from_move(attacker, move, observation)
        if _priority_fails_against(priority, defender, observation):
            continue
        best = max(best, _hit_fraction(
            attacker,
            defender,
            str(move.get("type") or ""),
            category,
            float(move.get("base_power") or 0),
            1.0,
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
    return max(_incoming_fraction(foe, mon, observation) for foe in live) + _sand_chip(mon, observation)


def _helping_hand_bonus(first: dict, second: dict, solo: dict[int, float]) -> float:
    """Helping Hand makes the partner's damaging hit 1.5×. That half is added here."""
    for support, attack in ((first, second), (second, first)):
        if _folded_move(support) != "helpinghand":
            continue
        if attack.get("kind") != "move":
            continue
        info = attack.get("info") or {}
        power = float(info.get("base_power") or 0)
        if power <= 0 and _folded_move(attack) not in PERCENT_HP_MOVES:
            continue
        return 0.5 * max(0.0, solo.get(id(attack), 0.0))
    return 0.0


def _redirect_adjustment(
    first: dict,
    second: dict,
    actor_a: dict | None,
    actor_b: dict | None,
    foes: list[dict],
    observation: dict,
    solo: dict[int, float],
) -> float:
    """Follow Me puts single-target hits on the redirector, so the partner is rescored."""
    for support, attack, actor in (
        (first, second, actor_b),
        (second, first, actor_a),
    ):
        if _folded_move(support) not in REDIRECT or attack.get("kind") != "move" or not actor:
            continue
        move = _folded_move(attack)
        if move in REDIRECT:
            continue
        info = attack.get("info") or {}
        slot = int(attack.get("slot") or 0)
        target = int(attack.get("target") or 0)
        if move in PROTECT or float(info.get("base_power") or 0) > 0 or move in PERCENT_HP_MOVES:
            rescored = _score_move(info, target, actor, foes, observation, slot, redirected=True)
            return rescored - solo.get(id(attack), 0.0)
    return 0.0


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
