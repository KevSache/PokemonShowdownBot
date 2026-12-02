"""A VGC agent that asks a model what to do.

Every draft pick, Team Preview, and doubles turn is one chat completion.
Nothing in this file ranks Pokemon or moves. The scored policy in
``battle_agent.py`` is used only to fill the same facts it plays from:
the draft card's ability, item, and moves, then types and base stats, then
the level-50 stats. The model chooses.

    python run_agent.py --groq

``LLM_API_KEY`` is sent to Gemini when it is a Gemini key, and to Groq when
it starts with ``gsk_``. ``GEMINI_API_KEY`` and ``GROQ_API_KEY`` override it.
The Gemini model defaults to ``gemini-3.5-flash-lite``.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from battle_agent import (
    ATE_ABILITIES,
    TYPE_IMMUNE,
    USER_HP_POWER,
    _catalog_move,
    _draft_options,
    _known_card,
    _major_status,
    _named_id,
    _species_prior,
    _trick_room_field,
    ability_of,
    base_stat,
    battle_stat,
    ev_of,
    fold_species,
    hp_fraction,
    is_fainted,
    item_of,
    mon_types,
    side_has,
    speed,
    with_known_set,
)

ROOT = Path(__file__).resolve().parent
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_TEMPERATURE = 0.4
MAX_ATTEMPTS = 2
REASONING_CHAR_LIMIT = 280
# gpt-oss-120b on this key rejects a request whose prompt plus max_tokens
# exceeds 8000. A doubles prompt is about 5600 tokens, so the reply reserve
# has to stay small. The JSON answer itself is short.
MAX_TOKENS = 1280
# Draft picks have 15 seconds. Team Preview has 90, and each battle
# decision has 55, taken out of a 7-minute bank. These leave time to send.
DRAFT_TIMEOUT = 10.0
PREVIEW_TIMEOUT = 25.0
BATTLE_TIMEOUT = 20.0
# Gemini refills a token window about once a minute. Draft picks only have
# 15 seconds, so that pause stays short. Preview has 90 seconds and each
# battle decision has 55, so those wait long enough for the window to move.
DRAFT_GAP = 3.0
BATTLE_GAP = 20.0
DRAFT_RATE_WAIT = 4.0
PREVIEW_RATE_WAIT = 35.0
BATTLE_RATE_WAIT = 30.0

_WEIGHT_MOVES = {"lowkick": 80, "grassknot": 80}
_STAT_NAMES = ("hp", "atk", "def", "spa", "spd", "spe")


class ChoiceError(ValueError):
    """The model's JSON was not one of the legal actions."""


class GroqError(RuntimeError):
    """The Groq request failed. The message never includes the API key."""

    def __init__(self, message: str, *, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def create_agent():
    """Return this match's decision function.

    The AltruAgent starter calls it as ``choose_action(state, context)``.
    """
    try:
        from dotenv import load_dotenv
    except ModuleNotFoundError:
        load_dotenv = None
    if load_dotenv is not None:
        load_dotenv(ROOT / ".env", override=True)
    label, api_key, model, url = llm_settings()
    temperature = _temperature(os.environ.get("GEMINI_TEMPERATURE") or os.environ.get("GROQ_TEMPERATURE"))
    client = GroqClient(api_key, model, base_url=url, label=label)
    agent = GroqBattleAgent(client, temperature=temperature, call_gap=_call_gap())
    sys.stdout.write(f"[{label.lower()}] model {model}\n")
    sys.stdout.flush()
    return agent.choose_action


def llm_settings(environ: dict | None = None) -> tuple[str, str, str, str]:
    """Which service, key, model, and URL this process calls.

    A Gemini key in ``LLM_API_KEY`` selects Gemini. A ``gsk_`` key selects Groq.
    """
    env = os.environ if environ is None else environ
    gemini = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")
    groq = env.get("GROQ_API_KEY")
    shared = env.get("LLM_API_KEY") or ""
    if gemini or (shared and not groq and not shared.startswith("gsk_")):
        key = gemini or shared
        model = env.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        url = env.get("GEMINI_BASE_URL") or GEMINI_URL
        return "Gemini", key, model, url
    if groq or shared.startswith("gsk_"):
        key = groq or shared
        model = env.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL
        url = env.get("GROQ_BASE_URL") or GROQ_URL
        return "Groq", key, model, url
    raise RuntimeError(
        "GEMINI_API_KEY is not set. Add it to .env in this folder. LLM_API_KEY is also accepted."
    )


class GroqClient:
    """One Chat Completions call. The key stays in the Authorization header."""

    def __init__(self, api_key: str, model: str, *, base_url: str = GEMINI_URL, label: str = "Gemini") -> None:
        self.model = model
        self.label = label
        self._api_key = api_key
        self._url = base_url

    def __repr__(self) -> str:
        return f"GroqClient(model={self.model!r})"

    def complete(self, messages: list[dict], *, timeout: float, temperature: float, max_tokens: int) -> str:
        body = json.dumps(
            {
                "model": self.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            self._url,
            data=body,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": "414final-groq-agent",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = _read_error(exc)
            wait = _retry_delay(exc.headers, raw, exc.code)
            raise GroqError(
                f"{self.label} request failed (HTTP {exc.code}: {_detail_from_body(raw)})",
                retry_after=wait,
            ) from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise GroqError(f"{self.label} request failed ({type(exc).__name__})") from None
        try:
            message = payload["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise GroqError(f"{self.label} response had no message") from None
        content = str(message.get("content") or "").strip()
        if content:
            return content
        reasoning = str(message.get("reasoning") or "").strip()
        if reasoning:
            return reasoning
        raise GroqError(f"{self.label} response was empty")


class GroqBattleAgent:
    """Holds this match's draft so later turns still show all six on each side."""

    def __init__(
        self,
        client: GroqClient,
        *,
        temperature: float = DEFAULT_TEMPERATURE,
        call_gap: float = BATTLE_GAP,
        log=None,
        sleep=None,
        now=None,
    ) -> None:
        self.client = client
        self.temperature = temperature
        self.call_gap = call_gap
        self.memory = MatchMemory()
        self._log = log or _write
        self._sleep = sleep or time.sleep
        self._now = now or time.monotonic
        self._next_call_at = 0.0

    def _tag(self) -> str:
        return str(getattr(self.client, "label", "model")).lower()

    def choose_action(self, state, context):
        from altruagent import WithReasoning

        raw = _raw_state(state)
        phase = raw.get("phase")
        if phase == "moving" and (raw.get("observation") or {}).get("is_doubles") is False:
            return None
        self.memory.observe(raw)
        kind = _decision_kind(raw)
        if kind is None:
            return None
        messages = [
            {"role": "system", "content": system_prompt()},
            {"role": "user", "content": json.dumps(_prune(situation(raw, self.memory)), ensure_ascii=False, default=str)},
        ]
        timeout = _timeout(kind)
        action = None
        parsed: dict = {}
        self._pace(kind)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                reply = self.client.complete(
                    messages,
                    timeout=timeout,
                    temperature=self.temperature,
                    max_tokens=MAX_TOKENS,
                )
                parsed = parse_json_object(reply)
                action = action_from_reply(raw, parsed)
                break
            except (GroqError, ChoiceError, ValueError) as exc:
                self._log(f"[{self._tag()}] {kind}: invalid reply (attempt {attempt}/{MAX_ATTEMPTS}): {_safe(str(exc))}")
                action = None
                if isinstance(exc, GroqError) and _oversized(exc):
                    break
                if isinstance(exc, GroqError) and _rate_limited(exc) and attempt < MAX_ATTEMPTS:
                    self._pause(_rate_wait(kind, exc), kind, "after a rate limit")
                    continue
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"That answer was invalid: {exc}. "
                            "Reply again with one JSON object, using only the legal options in the previous message."
                        ),
                    }
                )
        if action is None:
            from showdown_agent import fallback_action

            action = fallback_action(type("View", (), {"raw": raw, "legal_actions": []})())
            summary = "The model gave no legal action, so the first legal action was sent."
            self._log(f"[{self._tag()}] {kind}: FALLBACK")
            if not isinstance(action, dict):
                self._mark_sent(kind)
                return action
        else:
            summary = _summary(action, parsed)
        self.memory.remember(action, (raw.get("observation") or {}).get("turn"))
        text = str(summary or "").strip()[:REASONING_CHAR_LIMIT]
        self._mark_sent(kind)
        self._log(f"[{self._tag()}] {kind}: {text}")
        return WithReasoning(action, text)

    def _pace(self, kind: str) -> None:
        self._pause(self._next_call_at - self._now(), kind, "so the token limit can recover")

    def _mark_sent(self, kind: str) -> None:
        gap = DRAFT_GAP if kind == "draft" else self.call_gap
        self._next_call_at = self._now() + gap

    def _pause(self, seconds: float, kind: str, reason: str) -> None:
        if seconds < 0.5:
            if seconds > 0:
                self._sleep(seconds)
            return
        self._log(f"[{self._tag()}] {kind}: waiting {seconds:.0f}s {reason}")
        self._sleep(seconds)


class MatchMemory:
    """Cards seen this match. A later battle view often omits the six drafts."""

    def __init__(self) -> None:
        self.session_id = ""
        self.ours: dict[str, dict] = {}
        self.theirs: dict[str, dict] = {}
        self.seen: dict[str, dict] = {}
        self.pool: list[dict] = []
        self.bring: list[str] = []
        self.leads: list[str] = []
        self.their_bring: list[str] | None = None
        self.history: list[str] = []

    def observe(self, state: dict) -> None:
        session = str(state.get("session_id") or "")
        if session and self.session_id and session != self.session_id:
            fresh = MatchMemory()
            fresh.session_id = session
            self.__dict__ = fresh.__dict__
        elif session:
            self.session_id = session
        observation = state.get("observation") or {}
        self.pool = []
        for blob in observation.get("available_cards") or []:
            card = _as_mon(blob)
            if card is None:
                continue
            key = _mon_key(card)
            if not key:
                continue
            self.seen[key] = _merge_mon(self.seen.get(key), card)
            self.pool.append(self.seen[key])
        seat = _seat(state)
        rosters = observation.get("rosters") or {}
        if isinstance(rosters, dict):
            for key, roster in rosters.items():
                side = "ours" if seat and key == seat else "theirs" if seat else ""
                if side:
                    self._take_many(roster, side)
        self._take_many(observation.get("your_roster"), "ours")
        self._take_many(observation.get("team"), "ours")
        self._take_many(observation.get("active_pokemon"), "ours")
        self._take_many(observation.get("opponent_roster"), "theirs")
        self._take_many(observation.get("opponent_team"), "theirs")
        self._take_many(observation.get("opponent_active_pokemon") or observation.get("opponent_active"), "theirs")
        if state.get("phase") == "moving":
            names = _roster_names(observation.get("opponent_roster"))
            if names and (len(names) <= 4 or len(names) < len(self.theirs)):
                self.their_bring = names

    def remember(self, action: dict, turn: object) -> None:
        kind = action.get("type")
        if kind == "draft_pick":
            self.history.append(f"Drafted {action.get('card_id')}.")
        elif kind == "select_lineup":
            self.bring = [str(name) for name in action.get("bring") or []]
            self.leads = [str(name) for name in action.get("leads") or []]
            leads = " and ".join(self.leads)
            self.history.append(f"Brought {', '.join(self.bring)}. Led {leads}.")
        elif kind == "doubles_turn":
            label = turn if turn is not None else "?"
            slot_0 = _slot_text(action.get("slot_0"))
            slot_1 = _slot_text(action.get("slot_1"))
            self.history.append(f"Turn {label}: slot 0 {slot_0}; slot 1 {slot_1}.")

    def _take_many(self, entries: object, side: str) -> None:
        if isinstance(entries, dict):
            entries = list(entries.values())
        if not isinstance(entries, list):
            return
        for blob in entries:
            card = _as_mon(blob)
            if card is None:
                continue
            key = _mon_key(card)
            if not key:
                continue
            self.seen[key] = _merge_mon(self.seen.get(key), card)
            bucket = self.ours if side == "ours" else self.theirs
            bucket[key] = _merge_mon(bucket.get(key), self.seen[key])


def system_prompt() -> str:
    """Rules of the format and how to read the JSON. No recommended action."""
    immunities = "; ".join(
        f"{', '.join(sorted(abilities))} immune to {typing}" for typing, abilities in TYPE_IMMUNE.items()
    )
    ate = "; ".join(f"{ability} turns Normal moves into {typing} at 1.2x" for ability, typing in ATE_ABILITIES.items())
    return (
        "You play one seat in a Generation 9 VGC doubles draft on Pokemon Showdown. "
        "Level 50. Two players snake-draft six Pokemon each from one shared pool. "
        "Item Clause is already enforced: the server only offers cards whose item you do not hold. "
        "At Team Preview you bring 4 of your 6 and lead with 2 of those 4. "
        "The battle is doubles. Each turn you choose one action for slot 0 and one for slot 1. "
        "Both of your Pokemon act and both of the opponent's act, in priority order and then Speed order. "
        "A speed tie is not a win for either side.\n\n"
        "The user message is one JSON object with the whole draft. "
        "Each Pokemon in your_draft, opponent_draft, and pool is one line. "
        "Sections are separated by ' | '. Moves come after ' || ', each as name, type, category, power, "
        "then acc and pri only when accuracy is not 100 or priority is not 0. "
        "base and lv50 are hp/atk/def/spa/spd/spe. spe is the Speed that acts this turn. "
        "hp is current/max. "
        "Those facts are the same ones the local card file and Pokedex supply: "
        "a revealed ability, item, or move is marked revealed and wins; "
        "otherwise the recorded draft card for that species is used; "
        "a species with no recorded card uses the replay prior when that prior is common. "
        "Types and base stats come from the live Pokemon or the Pokedex. "
        "Level-50 stats use 31 IVs, the EVs on the Pokemon (0 when omitted), and the nature (1.1 and 0.9). "
        "Stat stages and a Booster Energy boost on Protosynthesis or Quark Drive are already in the level-50 stats. "
        "Booster Energy raises the highest stat other than HP, by 1.3, or by 1.5 for Speed. "
        "speed_now also applies Choice Scarf (x1.5), Tailwind (x2), and paralysis (x0.5). "
        "Trick Room does not change speed_now. When trick_room is true, the slower Pokemon moves first inside a priority bracket.\n\n"
        "Move power, type, category, accuracy (a percent), and priority come from the move catalog. "
        "Accuracy omitted means the catalog has no number. "
        "Low Kick and Grass Knot have no fixed power and are shown as 80. "
        "Eruption, Water Spout, and Dragon Energy are shown at 150, their power at full HP; the real power falls as HP falls. "
        "Ruin moves deal about half the target's remaining HP.\n\n"
        "Damage facts, for your own judgment: same-type attack bonus is 1.5x. "
        "A burn halves physical Attack unless the attacker has Guts. "
        "Life Orb is 1.3x. Choice Band is 1.5x physical and Choice Specs is 1.5x special; either locks the holder into one move. "
        "Choice Scarf is the Speed boost above and also locks the move. "
        "Expert Belt is 1.2x when the hit is super effective. A type-boosting item is 1.2x for its type. "
        "Assault Vest is 1.5x Special Defense and blocks status moves. Eviolite is 1.5x Defense and Special Defense. "
        "Focus Sash survives one hit from full HP. "
        "Rain is 1.5x Water and 0.5x Fire. Sun is 1.5x Fire and 0.5x Water. "
        "Hurricane, Thunder, and Bleakwind Storm do not miss in rain. "
        "Sandstorm removes 1/16 HP from a Pokemon that is not Rock, Ground, or Steel, "
        "unless it has Overcoat, Magic Guard, or Safety Goggles. "
        "Reflect, Light Screen, and Aurora Veil cut the matching attacks to 2/3. "
        f"Ability immunities: {immunities}. {ate}. "
        "Earthquake, Magnitude, Bulldoze, Surf, Discharge, and similar all-adjacent moves also hit your ally. "
        "Protect, Detect, Spiky Shield, Baneful Bunker, King's Shield, Silk Trap, Burning Bulwark, and Obstruct "
        "block most attacks for one turn and fail more often when used on consecutive turns. "
        "Fake Out flinches on the first turn that user is on the field, and it fails into Inner Focus, Shield Dust, or Covert Cloak. "
        "Armor Tail, Queenly Majesty, and Dazzling stop priority moves aimed at that side. "
        "Follow Me and Rage Powder pull single-target moves onto that Pokemon. "
        "Type chart: use the standard chart. A pairing that is not a usual immunity or resistance is 1x, and immunities are x0. "
        "trick_room, your_tailwind, and opponent_tailwind appear only when they are up. A Pokemon is marked fainted only when it is.\n\n"
        "You are not given a recommended Pokemon or move. Choose yourself from the legal options in the message. "
        "Do not invent a card, a species, a move, or a target. "
        "Targets: 1 and 2 are the opponent's slot 0 and slot 1, -1 and -2 are your slot 0 and slot 1, "
        "and 0 means the move needs no target. The option lists the legal target integers and who stands there. "
        "Answer with one JSON object of the shape in the message's reply field and nothing else. "
        "reasoning_summary is shown to spectators. Write one or two sentences that name the Pokemon and the action."
    )


def situation(state: dict, memory: MatchMemory) -> dict:
    """The user message: both drafts, the pool while it is open, the board, and the legal reply."""
    observation = state.get("observation") or {}
    kind = _decision_kind(state)
    yours = _active_where(observation.get("active_pokemon"))
    theirs = _active_where(observation.get("opponent_active_pokemon") or observation.get("opponent_active"))
    our_bring = {_fold_name(name) for name in memory.bring} if memory.bring else None
    their_bring = {_fold_name(name) for name in memory.their_bring} if memory.their_bring else None
    payload = {
        "phase": state.get("phase"),
        "decision": kind,
        "field": _field(observation),
        "your_draft": [
            _sheet_line(_describe(mon, side="yours", observation=observation, where=_where(key, yours, our_bring)))
            for key, mon in memory.ours.items()
        ],
        "opponent_draft": [
            _sheet_line(_describe(mon, side="opponent", observation=observation, where=_where(key, theirs, their_bring)))
            for key, mon in memory.theirs.items()
        ],
        "your_previous_decisions": list(memory.history),
    }
    if memory.leads:
        payload["your_leads"] = list(memory.leads)
    if kind == "draft":
        payload["pool"] = [
            _sheet_line(_describe(mon, side="pool", observation=observation, where="still in the pool")) for mon in memory.pool
        ]
        payload["reply"] = _draft_reply(state)
    elif kind == "lineup":
        payload["reply"] = _lineup_reply(state)
    elif kind == "doubles":
        payload["board"] = {
            "your_slots": _board_slots(observation.get("active_pokemon")),
            "opponent_slots": _board_slots(observation.get("opponent_active_pokemon") or observation.get("opponent_active")),
            "target_legend": {
                "1": "opponent slot 0",
                "2": "opponent slot 1",
                "-1": "your slot 0",
                "-2": "your slot 1",
                "0": "no target",
            },
        }
        payload["reply"] = _doubles_reply(state)
    return payload


def action_from_reply(state: dict, reply: dict) -> dict:
    """Turn the model's object into the dict the server accepts, or raise ChoiceError."""
    if not isinstance(reply, dict):
        raise ChoiceError("the reply was not a JSON object")
    if isinstance(reply.get("reply"), dict) and not any(key in reply for key in ("card_id", "bring", "slot_0")):
        reply = reply["reply"]
    if isinstance(reply.get("shape"), dict) and not any(key in reply for key in ("card_id", "bring", "slot_0")):
        reply = reply["shape"]
    if isinstance(reply.get("action"), dict):
        nested = dict(reply["action"])
        if reply.get("reasoning_summary") and "reasoning_summary" not in nested:
            nested["reasoning_summary"] = reply["reasoning_summary"]
        reply = nested
    kind = _decision_kind(state)
    if kind == "draft":
        return _draft_action(state, reply)
    if kind == "lineup":
        return _lineup_action(state, reply)
    if kind == "doubles":
        return _doubles_action(state, reply)
    raise ChoiceError(f"there is no decision to make in phase {state.get('phase')!r}")


def parse_json_object(text: str) -> dict:
    """The last JSON object in the reply. Reasoning models sometimes talk before it."""
    found: list[dict] = []
    decoder = json.JSONDecoder()
    index = 0
    while index < len(text):
        start = text.find("{", index)
        if start < 0:
            break
        try:
            data, consumed = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            index = start + 1
            continue
        if isinstance(data, dict):
            found.append(data)
        index = start + max(consumed, 1)
    if not found:
        raise ChoiceError("the reply did not contain a JSON object")
    return found[-1]


def _describe(mon: dict, *, side: str, observation: dict, where: str) -> dict:
    original = mon if isinstance(mon, dict) else {"species": str(mon)}
    filled = with_known_set(dict(original)) or dict(original)
    species = str(filled.get("species") or filled.get("name") or original.get("species") or "")
    tailwind = False
    if side == "yours":
        tailwind = side_has(observation.get("side_conditions"), "tailwind")
    elif side == "opponent":
        tailwind = side_has(observation.get("opponent_side_conditions"), "tailwind")
    level = {stat: round(battle_stat(filled, stat), 1) for stat in _STAT_NAMES if stat != "hp"}
    current, maximum = _hp_pair(filled)
    level["hp"] = maximum
    sheet = {
        "species": species,
        "where": where,
        "types": mon_types(filled),
        "ability": _ability_name(original),
        "ability_source": _fact_source(original, "ability"),
        "item": _item_name(original),
        "item_source": _fact_source(original, "item"),
        "nature": filled.get("nature") or None,
        "moves": _move_sheet(original),
        "moves_source": _moves_source(original),
        "base_stats": {stat: base_stat(filled, stat) for stat in _STAT_NAMES},
        "level_50_stats": level,
        "speed_now": round(speed(filled, tailwind), 1),
        "hp": {"current": current, "max": maximum, "fraction": round(hp_fraction(filled), 3)},
        "status": _major_status(filled) or None,
    }
    if side != "pool" and is_fainted(filled):
        sheet["fainted"] = True
    card_id = original.get("card_id") or filled.get("card_id")
    if card_id:
        sheet["card_id"] = card_id
    boosts = _boosts(filled)
    if boosts:
        sheet["boosts"] = boosts
    evs = _evs(filled)
    if evs:
        sheet["evs"] = evs
    tera = filled.get("tera_type") or filled.get("tera")
    if tera:
        sheet["tera_type"] = tera
    return sheet


def _sheet_line(sheet: dict) -> str:
    """One Pokemon, packed so a full draft still fits Groq's 8000-token request cap."""
    order = ("hp", "atk", "def", "spa", "spd", "spe")

    def num(value: object) -> str:
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)

    base = sheet.get("base_stats") or {}
    level = sheet.get("level_50_stats") or {}
    hp = sheet.get("hp") or {}
    parts = [
        str(sheet.get("species") or ""),
        str(sheet.get("where") or ""),
        "/".join(sheet.get("types") or []),
        f"ability {sheet.get('ability') or '?'} ({sheet.get('ability_source') or '?'})",
        f"item {sheet.get('item') or '?'} ({sheet.get('item_source') or '?'})",
    ]
    if sheet.get("nature"):
        parts.append(str(sheet["nature"]))
    if sheet.get("card_id"):
        parts.append(str(sheet["card_id"]))
    parts.append("base " + "/".join(num(base.get(stat, "?")) for stat in order))
    parts.append("lv50 " + "/".join(num(level.get(stat, "?")) for stat in order))
    parts.append(f"spe {num(sheet.get('speed_now'))}")
    if hp:
        parts.append(f"hp {hp.get('current')}/{hp.get('max')}")
    if sheet.get("status"):
        parts.append(f"status {sheet['status']}")
    if sheet.get("fainted"):
        parts.append("fainted")
    if sheet.get("boosts"):
        parts.append("boosts " + " ".join(f"{name}{value:+d}" for name, value in sheet["boosts"].items()))
    moves = []
    for move in sheet.get("moves") or []:
        bits = [str(move.get("name") or ""), str(move.get("type") or ""), str(move.get("category") or ""), num(move.get("power", 0))]
        accuracy = move.get("accuracy")
        if accuracy is not None and float(accuracy) != 100:
            bits.append(f"acc {num(accuracy)}")
        if move.get("priority"):
            bits.append(f"pri {move['priority']}")
        if move.get("note"):
            bits.append(str(move["note"]))
        moves.append(" ".join(bit for bit in bits if bit))
    text = " | ".join(part for part in parts if part)
    if moves:
        text += " || " + " | ".join(moves)
    return text


def _move_sheet(original: dict) -> list[dict]:
    rows = []
    seen: set[str] = set()
    for name, live in _move_entries(original):
        key = fold_species(name)
        if not key or key in seen:
            continue
        seen.add(key)
        catalog = _catalog_move(name) or {}
        power = catalog.get("base_power")
        if not power:
            power = live.get("base_power") if isinstance(live, dict) else None
        if not power:
            power = _WEIGHT_MOVES.get(key, 0)
        accuracy = catalog.get("accuracy")
        if accuracy is None and isinstance(live, dict):
            accuracy = live.get("accuracy")
        if isinstance(accuracy, (int, float)) and not isinstance(accuracy, bool):
            accuracy = round(float(accuracy) * 100, 1) if float(accuracy) <= 1 else round(float(accuracy), 1)
        row = {
            "name": catalog.get("name") or (name if isinstance(name, str) else key),
            "type": catalog.get("type") or (live.get("move_type") if isinstance(live, dict) else "") or "",
            "category": catalog.get("category") or (live.get("category") if isinstance(live, dict) else "") or "",
            "power": float(power or 0),
        }
        if accuracy is not None:
            row["accuracy"] = accuracy
        priority = int(catalog.get("priority") or (live.get("priority") if isinstance(live, dict) else 0) or 0)
        if priority:
            row["priority"] = priority
        target = catalog.get("target") or ""
        if target:
            row["target"] = target
        if key in USER_HP_POWER:
            row["note"] = "power scales with the user's remaining HP; 150 is full HP"
        elif key in {"ruination", "naturesmadness", "superfang"}:
            row["note"] = "deals about half the target's remaining HP"
        elif key in _WEIGHT_MOVES:
            row["note"] = "no fixed power; shown as 80"
        rows.append(row)
    return rows


def _move_entries(original: dict) -> list[tuple[object, dict]]:
    found: list[tuple[object, dict]] = []
    card = _known_card(original)
    if card:
        found.extend((name, {}) for name in _move_names(card.get("moves")))
    found.extend(_live_moves(original.get("moves")))
    found.extend(_live_moves(original.get("known_moves")))
    if found:
        return found
    prior = []
    for row in (_species_prior(original) or {}).get("moves") or []:
        if not isinstance(row, dict) or row.get("share", 0) < 0.12:
            continue
        name = row.get("name") or row.get("id")
        if name:
            prior.append((name, row))
        if len(prior) == 4:
            break
    return prior


def _live_moves(raw: object) -> list[tuple[object, dict]]:
    if isinstance(raw, dict):
        raw = list(raw.values())
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.replace("/", ",").split(",") if part.strip()]
    if not isinstance(raw, list):
        return []
    found = []
    for entry in raw:
        if isinstance(entry, str) and entry.strip():
            found.append((entry.strip(), {}))
        elif isinstance(entry, dict):
            name = entry.get("name") or entry.get("id") or entry.get("move")
            if name:
                found.append((name, entry))
    return found


def _move_names(raw: object) -> list[str]:
    return [str(name) for name, _live in _live_moves(raw)]


def _fact_source(original: dict, field: str) -> str:
    if field == "ability" and _named_id(original.get("ability")):
        return "revealed"
    if field == "item" and original.get("item"):
        return "revealed"
    card = _known_card(original) or {}
    if card.get(field):
        return "draft_card"
    if field == "ability" and ability_of(original):
        return "replay_prior"
    if field == "item" and item_of(original):
        return "replay_prior"
    return "unknown"


def _moves_source(original: dict) -> str:
    live = bool(original.get("moves") or original.get("known_moves"))
    card = bool((_known_card(original) or {}).get("moves"))
    if live and card:
        return "draft_card_plus_revealed"
    if live:
        return "revealed"
    if card:
        return "draft_card"
    if (_species_prior(original) or {}).get("moves"):
        return "replay_prior"
    return "unknown"


def _ability_name(original: dict) -> str | None:
    raw = original.get("ability")
    if isinstance(raw, dict):
        raw = raw.get("name") or raw.get("id")
    if raw:
        return str(raw)
    card = _known_card(original)
    if card and card.get("ability"):
        return str(card["ability"])
    prior = ability_of(original)
    return prior or None


def _item_name(original: dict) -> str | None:
    raw = original.get("item")
    if isinstance(raw, dict):
        raw = raw.get("name") or raw.get("id")
    if raw:
        return str(raw)
    card = _known_card(original)
    if card and card.get("item"):
        return str(card["item"])
    prior = item_of(original)
    return prior or None


def _hp_pair(mon: dict) -> tuple[int, int]:
    base = base_stat(mon, "hp")
    estimated = (2 * base + 31 + ev_of(mon, "hp") // 4) * 50 // 100 + 60
    maximum = mon.get("max_hp")
    max_hp = int(maximum) if isinstance(maximum, (int, float)) and not isinstance(maximum, bool) and maximum else estimated
    current = mon.get("current_hp")
    if isinstance(current, (int, float)) and not isinstance(current, bool):
        return int(current), max_hp
    return int(round(hp_fraction(mon) * max_hp)), max_hp


def _boosts(mon: dict) -> dict[str, int]:
    raw = mon.get("boosts") or {}
    if not isinstance(raw, dict):
        return {}
    found = {}
    for stat in ("atk", "def", "spa", "spd", "spe", "accuracy", "evasion"):
        value = raw.get(stat)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value:
            found[stat] = int(value)
    return found


def _evs(mon: dict) -> dict[str, int]:
    found = {}
    for stat in _STAT_NAMES:
        value = ev_of(mon, stat)
        if value:
            found[stat] = value
    return found


def _field(observation: dict) -> dict:
    field = {
        "turn": observation.get("turn"),
        "weather": observation.get("weather"),
        "terrain": observation.get("terrain"),
        "your_side_conditions": observation.get("side_conditions"),
        "opponent_side_conditions": observation.get("opponent_side_conditions"),
        "fields": observation.get("fields") if "fields" in observation else observation.get("field"),
    }
    if _trick_room_field(observation):
        field["trick_room"] = True
    if side_has(observation.get("side_conditions"), "tailwind"):
        field["your_tailwind"] = True
    if side_has(observation.get("opponent_side_conditions"), "tailwind"):
        field["opponent_tailwind"] = True
    return field


def _prune(value: object) -> object:
    """Drop empty values so the request stays inside Groq's token cap."""
    if isinstance(value, dict):
        pruned = {}
        for key, item in value.items():
            if item is None or item == "":
                continue
            child = _prune(item)
            if child is None or child == "" or child == {} or child == []:
                continue
            pruned[key] = child
        return pruned
    if isinstance(value, list):
        return [_prune(item) for item in value]
    return value


def _oversized(exc: GroqError) -> bool:
    text = str(exc).lower()
    return "413" in text or "too large" in text


def _rate_limited(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "quota" in text or "resource exhausted" in text


def _rate_wait(kind: str | None, exc: GroqError) -> float:
    """How long to sit after a 429 without missing the phase clock."""
    if kind == "draft":
        cap = DRAFT_RATE_WAIT
    elif kind == "lineup":
        cap = PREVIEW_RATE_WAIT
    else:
        cap = BATTLE_RATE_WAIT
    asked = exc.retry_after if exc.retry_after else cap
    return min(asked, cap)


def _call_gap() -> float:
    raw = os.environ.get("LLM_CALL_GAP")
    if raw and str(raw).strip():
        try:
            return max(0.0, float(raw))
        except ValueError:
            return BATTLE_GAP
    return BATTLE_GAP


def _retry_delay(headers, body: str, code: int) -> float:
    if code != 429:
        return 0.0
    wait = _retry_seconds(headers)
    if wait:
        return wait
    return _retry_seconds_from_text(body)


def _retry_seconds_from_text(text: str) -> float:
    import re

    match = re.search(r"retry in\s+([0-9]+(?:\.[0-9]+)?)\s*s", text, re.IGNORECASE)
    if match:
        return float(match.group(1))
    match = re.search(r'"retryDelay"\s*:\s*"([0-9]+(?:\.[0-9]+)?)s"', text)
    if match:
        return float(match.group(1))
    return 0.0


def _retry_seconds(headers) -> float:
    raw = ""
    if headers is not None:
        raw = headers.get("retry-after") or headers.get("x-ratelimit-reset-tokens") or ""
    text = str(raw).strip().lower()
    if not text:
        return 0.0
    try:
        if text.endswith("ms"):
            return float(text[:-2]) / 1000
        if text.endswith("s"):
            return float(text[:-1])
        return float(text)
    except ValueError:
        return 0.0


def _draft_reply(state: dict) -> dict:
    cards = []
    for card in _draft_options(state):
        cards.append({"card_id": card.get("card_id"), "species": card.get("species") or card.get("name")})
    return {
        "legal_cards": cards,
        "shape": {"card_id": "one card_id from legal_cards", "reasoning_summary": "one or two public sentences"},
    }


def _lineup_reply(state: dict) -> dict:
    template, _legal = _template(state)
    roster = template.get("roster") or []
    names = []
    for entry in roster:
        if isinstance(entry, str):
            names.append(entry)
        elif isinstance(entry, dict) and (entry.get("species") or entry.get("name")):
            names.append(entry.get("species") or entry.get("name"))
    bring = int(template.get("bring_count") or 4)
    leads = int(template.get("lead_count") or 2)
    return {
        "roster": names,
        "bring_count": bring,
        "lead_count": leads,
        "instructions": template.get("instructions"),
        "shape": {
            "bring": f"{bring} different species from roster",
            "leads": f"{leads} different species from bring",
            "reasoning_summary": "one or two public sentences",
        },
    }


def _doubles_reply(state: dict) -> dict:
    template, _legal = _template(state)
    slots = sorted(template.get("slots") or [], key=lambda slot: slot.get("slot", 0))
    board = _target_names(state.get("observation") or {})
    described = []
    for slot in slots:
        options = []
        for option in slot.get("options") or []:
            options.append(_describe_option(option, board))
        active = slot.get("active") if isinstance(slot.get("active"), dict) else {}
        described.append(
            {
                "slot": slot.get("slot"),
                "active": active.get("species") or active.get("name"),
                "force_switch": bool(slot.get("force_switch")),
                "options": options,
            }
        )
    return {
        "slots": described,
        "instructions": template.get("instructions"),
        "shape": {
            "slot_0": {"type": "move", "move_id": "a move_id from slot 0 options", "target": "one listed target, or omit it when the move has none"},
            "slot_1": {"type": "move | switch | pass", "move_id": "when type is move", "species": "when type is switch", "target": "when the move lists targets"},
            "reasoning_summary": "one or two public sentences",
        },
    }


def _describe_option(option: dict, board: dict[int, str]) -> dict:
    if option.get("type") == "pass":
        return {"type": "pass"}
    if option.get("type") == "switch":
        return {"type": "switch", "species": option.get("species")}
    named = option.get("target_options")
    if isinstance(named, list) and named:
        targets = [{"target": entry.get("target"), "who": _named_target(entry)} for entry in named if isinstance(entry, dict)]
    else:
        targets = [{"target": target, "who": board.get(int(target), _bare_target(target))} for target in option.get("targets") or []]
    row = {"type": "move", "move_id": option.get("move_id"), "targets": targets}
    if option.get("current_pp") is not None:
        row["pp"] = option["current_pp"]
    return row


def _named_target(entry: dict) -> str:
    side = str(entry.get("side") or "")
    species = entry.get("species") or "empty position"
    if side == "self":
        return f"SELF {species}"
    if side == "ally":
        return f"ALLY {species}, your other Pokemon"
    if side == "opponent":
        return f"OPPONENT {species}"
    if side == "none":
        return "no target"
    return f"target {entry.get('target')} {species}"


def _bare_target(target: object) -> str:
    return {
        1: "opponent slot 0",
        2: "opponent slot 1",
        -1: "your slot 0",
        -2: "your slot 1",
        0: "no target",
    }.get(int(target) if _as_int(target) is not None else 99, f"target {target}")


def _target_names(observation: dict) -> dict[int, str]:
    names: dict[int, str] = {0: "no target"}
    yours = observation.get("active_pokemon") or []
    theirs = observation.get("opponent_active_pokemon") or observation.get("opponent_active") or []
    mapping = ((-1, yours, 0, "your slot 0"), (-2, yours, 1, "your slot 1"), (1, theirs, 0, "opponent slot 0"), (2, theirs, 1, "opponent slot 1"))
    for target, entries, index, label in mapping:
        mon = entries[index] if isinstance(entries, list) and index < len(entries) and isinstance(entries[index], dict) else {}
        species = mon.get("species") or mon.get("name")
        names[target] = f"{label} {species}" if species else label
    return names


def _draft_action(state: dict, reply: dict) -> dict:
    allowed = {str(card.get("card_id")): card for card in _draft_options(state) if card.get("card_id")}
    card_id = str(reply.get("card_id") or "")
    if card_id not in allowed:
        raise ChoiceError(f"card_id {card_id!r} is not one of {list(allowed)}")
    return {"type": "draft_pick", "card_id": card_id}


def _lineup_action(state: dict, reply: dict) -> dict:
    spec = _lineup_reply(state)
    roster = [str(name) for name in spec["roster"]]
    by_fold = {fold_species(name): name for name in roster}
    bring = _species_choice(reply.get("bring"), by_fold, spec["bring_count"], "bring")
    lead_fold = {fold_species(name): name for name in bring}
    leads = _species_choice(reply.get("leads"), lead_fold, spec["lead_count"], "leads")
    return {"type": "select_lineup", "bring": bring, "leads": leads}


def _species_choice(value: object, allowed: dict[str, str], count: int, label: str) -> list[str]:
    if not isinstance(value, list):
        raise ChoiceError(f"{label} must be a list of {count} species")
    chosen = []
    for entry in value:
        key = fold_species(entry)
        if key not in allowed or allowed[key] in chosen:
            raise ChoiceError(f"{label} entry {entry!r} is not an available species")
        chosen.append(allowed[key])
    if len(chosen) != count:
        raise ChoiceError(f"{label} must contain {count} different species, got {chosen}")
    return chosen


def _doubles_action(state: dict, reply: dict) -> dict:
    template, _legal = _template(state)
    slots = sorted(template.get("slots") or [], key=lambda slot: slot.get("slot", 0))
    if len(slots) < 2:
        raise ChoiceError("the doubles template did not list two slots")
    chosen = [_slot_action(reply.get(f"slot_{index}"), slots[index].get("options") or [], index) for index in (0, 1)]
    if chosen[0].get("type") == chosen[1].get("type") == "switch" and fold_species(chosen[0].get("species")) == fold_species(chosen[1].get("species")):
        raise ChoiceError(f"both slots cannot switch to {chosen[0].get('species')}")
    return {"type": "doubles_turn", "slot_0": chosen[0], "slot_1": chosen[1]}


def _slot_action(reply: object, options: list[dict], number: int) -> dict:
    if not isinstance(reply, dict):
        raise ChoiceError(f"slot_{number} must be an object")
    kind = reply.get("type")
    if kind == "pass":
        if any(option.get("type") == "pass" for option in options):
            return {"type": "pass"}
        raise ChoiceError(f"slot_{number} cannot pass")
    if kind == "switch":
        for option in options:
            if option.get("type") == "switch" and fold_species(option.get("species")) == fold_species(reply.get("species")):
                return {"type": "switch", "species": option["species"]}
        raise ChoiceError(f"slot_{number} cannot switch to {reply.get('species')!r}")
    if kind != "move":
        raise ChoiceError(f"slot_{number} type must be move, switch, or pass")
    wanted = fold_species(reply.get("move_id"))
    target = _as_int(reply.get("target"))
    for option in options:
        if option.get("type") != "move" or fold_species(option.get("move_id")) != wanted:
            continue
        targets = [_as_int(value) for value in option.get("targets") or []]
        targets = [value for value in targets if value is not None]
        if not targets:
            return {"type": "move", "move_id": option["move_id"]}
        if target is None and targets == [0]:
            return {"type": "move", "move_id": option["move_id"], "target": 0}
        if target in targets:
            return {"type": "move", "move_id": option["move_id"], "target": target}
    legal = [
        {"move_id": option.get("move_id"), "targets": option.get("targets")}
        for option in options
        if option.get("type") == "move"
    ]
    raise ChoiceError(f"slot_{number} cannot use {reply.get('move_id')!r} at target {reply.get('target')!r}; legal moves are {legal}")


def _decision_kind(state: dict) -> str | None:
    phase = state.get("phase")
    template, legal = _template(state)
    if phase == "draft" or template.get("type") == "draft_pick" or any(str(action.get("action_id") or "").startswith("draft_pick:") for action in legal):
        return "draft" if _draft_options(state) else None
    if template.get("type") == "select_lineup" or phase == "team_preview":
        return "lineup" if legal else None
    if template.get("type") == "doubles_turn" or (phase == "moving" and (state.get("observation") or {}).get("is_doubles", True)):
        return "doubles" if legal else None
    return None


def _template(state: dict) -> tuple[dict, list]:
    legal = (state.get("legal_actions") or {}).get("actions") or []
    if not legal or not isinstance(legal[0], dict):
        return {}, legal
    template = ((legal[0].get("input") or {}).get("action")) or {}
    return template if isinstance(template, dict) else {}, legal


def _timeout(kind: str | None) -> float:
    if kind == "draft":
        return DRAFT_TIMEOUT
    if kind == "lineup":
        return PREVIEW_TIMEOUT
    return BATTLE_TIMEOUT


def _where(key: str, actives: dict[str, str], bring: set[str] | None) -> str:
    if key in actives:
        return actives[key]
    if bring is None:
        return "not on the field"
    if key not in bring:
        return "not brought"
    return "benched"


def _active_where(entries: object) -> dict[str, str]:
    found: dict[str, str] = {}
    if not isinstance(entries, list):
        return found
    for index, mon in enumerate(entries[:2]):
        if not isinstance(mon, dict):
            continue
        key = _mon_key(mon)
        if not key:
            continue
        found[key] = f"fainted in slot {index}" if is_fainted(mon) else f"active slot {index}"
    return found


def _board_slots(entries: object) -> list[dict]:
    rows = list(entries) if isinstance(entries, list) else []
    slots = []
    for index in range(2):
        mon = rows[index] if index < len(rows) and isinstance(rows[index], dict) else None
        species = (mon or {}).get("species") or (mon or {}).get("name")
        slots.append(
            {
                "slot": index,
                "species": species,
                "fainted": True if mon is None else is_fainted(mon),
                "hp_fraction": None if mon is None else round(hp_fraction(mon), 3),
            }
        )
    return slots


def _summary(action: dict, reply: dict) -> str:
    nested = reply.get("action") if isinstance(reply.get("action"), dict) else {}
    text = str(reply.get("reasoning_summary") or nested.get("reasoning_summary") or "").strip()
    if text:
        return text
    if action.get("type") == "draft_pick":
        return f"Draft {action.get('card_id')}."
    if action.get("type") == "select_lineup":
        return "Bring " + ", ".join(action.get("bring") or []) + ". Lead " + " and ".join(action.get("leads") or []) + "."
    return "Slot 0 " + _slot_text(action.get("slot_0")) + ". Slot 1 " + _slot_text(action.get("slot_1")) + "."


def _slot_text(slot: object) -> str:
    if not isinstance(slot, dict):
        return "does nothing"
    if slot.get("type") == "move":
        target = slot.get("target")
        aimed = f" at {target}" if target is not None else ""
        return f"uses {slot.get('move_id')}{aimed}"
    if slot.get("type") == "switch":
        return f"switches to {slot.get('species')}"
    return "passes"


def _as_mon(blob: object) -> dict | None:
    if isinstance(blob, str) and blob.strip():
        return {"species": blob.strip()}
    if isinstance(blob, dict) and (blob.get("species") or blob.get("name") or blob.get("card_id")):
        return blob
    return None


def _mon_key(mon: dict) -> str:
    return fold_species(mon.get("species") or mon.get("name") or mon.get("id"))


def _fold_name(name: object) -> str:
    return fold_species(name)


def _merge_mon(current: dict | None, new: dict) -> dict:
    if current is None:
        merged = dict(new)
    else:
        merged = dict(current)
        for field in ("card_id", "species", "item", "ability", "nature", "tera_type", "tera"):
            if new.get(field) in (None, "", {}):
                continue
            if field == "species":
                current_name = str(merged.get("species") or "")
                if not current_name or (_has_upper(str(new[field])) and not _has_upper(current_name)):
                    merged["species"] = new[field]
                continue
            if not merged.get(field) or field in {"item", "ability", "nature", "tera_type", "tera"}:
                merged[field] = new[field]
        for field in ("current_hp", "max_hp", "current_hp_fraction", "status", "boosts", "fainted", "types", "base_stats", "evs", "condition"):
            if new.get(field) not in (None, "", [], {}):
                merged[field] = new[field]
    names = _move_names(merged.get("moves"))
    seen = {fold_species(name) for name in names}
    for name in _move_names(new.get("moves")) + _move_names(new.get("known_moves")):
        if fold_species(name) not in seen:
            names.append(name)
            seen.add(fold_species(name))
    if names:
        merged["moves"] = names
    return merged


def _has_upper(text: str) -> bool:
    return any(character.isupper() for character in text)


def _roster_names(entries: object) -> list[str]:
    names = []
    if not isinstance(entries, list):
        return names
    for entry in entries:
        card = _as_mon(entry)
        if card is None:
            continue
        name = card.get("species") or card.get("name")
        if name:
            names.append(str(name))
    return names


def _seat(state: dict) -> str:
    observation = state.get("observation") or {}
    actor = state.get("current_actor") or {}
    return str(actor.get("agent_id") or observation.get("current_seat") or "")


def _raw_state(state: object) -> dict:
    if isinstance(state, dict):
        return state
    raw = getattr(state, "raw", None)
    return raw if isinstance(raw, dict) else {}


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("-").isdigit():
            return int(text)
    return None


def _temperature(raw: str | None) -> float:
    if raw is None or not str(raw).strip():
        return DEFAULT_TEMPERATURE
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_TEMPERATURE


def _read_error(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read().decode("utf-8", "replace")
    except Exception:
        return ""


def _detail_from_body(raw: str) -> str:
    raw = _safe(raw)
    try:
        message = json.loads(raw).get("error", {}).get("message")
    except (ValueError, AttributeError):
        message = raw[:180]
    return _safe(str(message or "no body"))[:180]


def _safe(text: str) -> str:
    import re

    cleaned = re.sub(r"gsk_[A-Za-z0-9]+", "[key]", str(text))
    cleaned = re.sub(r"eak_live_[A-Za-z0-9]+", "[key]", cleaned)
    cleaned = re.sub(r"AIza[0-9A-Za-z_-]+", "[key]", cleaned)
    cleaned = re.sub(r"AQ\.[0-9A-Za-z_-]+", "[key]", cleaned)
    return cleaned


def _write(message: str) -> None:
    sys.stdout.write(message + "\n")
    sys.stdout.flush()
