"""Ask Groq whether the chosen action does nothing, then keep a legal reply.

The scorer has already picked a legal action. Groq may replace it only by
naming one failure from a fixed list and returning another legal action.
A missing key, a slow request, or an illegal reply keeps the scorer's action.
Cloudflare answers Python's default client with 403 before Groq counts the
call, so the request names a Groq client.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request

from battle_agent import (
    _catalog_move,
    _choice_payload,
    _slot_choices,
    fold_species,
    previous_move,
)

FAILURES = {"no_damage", "no_ally", "fakeout", "repeat_protect", "stamina_multihit"}
DEFAULT_BASE = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "openai/gpt-oss-20b"


class CheckFailed(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def review_decision(decision: dict, state: dict, post=None) -> dict:
    """Return the action to play and print the options Groq was shown."""
    packet = _packet(decision, state)
    opinion = _start_draft_opinion(packet, post) if packet["kind"] == "draft" else None
    action, reason = _verdict(packet, state, post)
    if opinion is not None:
        packet["opinion"] = opinion()
    return _finish(decision, packet, action, reason)


def _verdict(packet: dict, state: dict, post) -> tuple[dict, str]:
    """The action to play and the model's sentence about it."""
    program = packet["program"]
    try:
        reply = (post or _post_groq)(packet["prompt"])
    except CheckFailed as exc:
        sys.stderr.write(f"[ai] groq skipped: {exc.reason}\n")
        sys.stderr.flush()
        return program, ""
    parsed = _parse_json(reply)
    if not isinstance(parsed, dict) or parsed.get("verdict") not in {"ok", "fail"}:
        return program, ""
    reason = str(parsed.get("reason") or "")
    if parsed.get("verdict") != "fail":
        return program, reason
    if str(parsed.get("failure") or "") not in FAILURES:
        return program, reason
    replacement = _accept(parsed.get("replacement"), packet)
    if replacement is None:
        return program, reason
    if _drops_turn_one_fake_out(program, replacement, (state or {}).get("observation") or {}):
        return program, reason
    return replacement, reason


def _start_draft_opinion(packet: dict, post):
    """Ask for the model's own pick on a second thread.

    The opinion and the check overlap, so the draft clock pays for one
    request instead of two. Returns a function that waits for the answer.
    """
    result = {"text": "none"}

    def run() -> None:
        try:
            result["text"] = _draft_opinion(packet, post)
        except Exception:
            result["text"] = "none"

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def finish() -> str:
        thread.join(_timeout() + 1.0)
        return result["text"]

    return finish


def _finish(decision: dict, packet: dict, action: dict, model_reason: str) -> dict:
    explanation = _explain(action, packet, model_reason)
    lines = [
        f"[ai] {packet['phase']}",
        "options:",
        *packet["options"],
    ]
    if packet.get("opinion"):
        lines.append(f"ai draft choice: {packet['opinion']}")
    lines.append(explanation)
    _emit(lines)
    updated = dict(decision)
    updated["action"] = action
    updated["reasoning_summary"] = explanation
    return updated


def _explain(action: dict, packet: dict, model_reason: str) -> str:
    """A sentence the platform can show as the agent's thinking."""
    spoken = _usable_reason(model_reason)
    if spoken:
        return spoken
    kind = action.get("type")
    if kind == "doubles_turn":
        return _explain_turn(action, packet.get("observation") or {})
    if kind == "draft_pick":
        name = _draft_name(action, packet)
        return f"Taking {name}."
    if kind == "select_lineup":
        bring = ", ".join(action.get("bring") or [])
        leads = " and ".join(action.get("leads") or [])
        return f"Bringing {bring}, and leading {leads}."
    return "Playing the chosen action."


def _usable_reason(text: str) -> str:
    if not isinstance(text, str):
        return ""
    cleaned = " ".join(text.split())
    lowered = cleaned.lower()
    blocked = ("http", "kept (", "verdict", "json", "api key", "timeout", "unreadable", "program action")
    if any(word in lowered for word in blocked):
        return ""
    if len(cleaned) < 12 or len(cleaned) > 240:
        return ""
    if cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


def _explain_turn(action: dict, observation: dict) -> str:
    parts = []
    for index in (0, 1):
        sentence = _explain_slot(action.get(f"slot_{index}") or {}, observation)
        if sentence:
            parts.append(sentence)
    if not parts:
        return "Passing the turn."
    if len(parts) == 1:
        text = parts[0]
    else:
        text = f"{parts[0]}, and {parts[1]}"
    if text[-1] not in ".!?":
        text += "."
    return text[0].upper() + text[1:]


def _explain_slot(slot: dict, observation: dict) -> str:
    kind = slot.get("type")
    if kind == "pass" or not kind:
        return ""
    if kind == "switch":
        return f"switching to {slot.get('species') or 'the bench'}"
    move_id = fold_species(slot.get("move_id"))
    name = _move_name(move_id)
    target = _target_name(slot.get("target"), observation)
    if move_id == "fakeout":
        foe = target or "the foe who would hit us hardest"
        return f"Fake Out flinches {foe} before they can attack"
    if move_id == "tailwind":
        return "Tailwind doubles our Speed"
    if move_id in {"protect", "detect", "spikyshield", "banefulbunker", "kingsshield", "silktrap", "burningbulwark", "obstruct"}:
        return f"{name} blocks the damage coming in"
    if move_id in {"followme", "ragepowder"}:
        return f"{name} pulls both attacks onto this Pokémon"
    if move_id in {"helpinghand", "coaching"}:
        return f"{name} makes the partner's move stronger"
    if move_id == "trickroom":
        return "Trick Room reverses who moves first"
    if target:
        return f"{name} into {target}"
    return name


def _move_name(move_id: str) -> str:
    entry = _catalog_move(move_id) or {}
    return str(entry.get("name") or move_id)


def _target_name(target: object, observation: dict) -> str:
    try:
        index = int(target) - 1
    except (TypeError, ValueError):
        return ""
    if index not in (0, 1):
        return ""
    raw = observation.get("opponent_active_pokemon") or observation.get("opponent_active") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list) or index >= len(raw) or not isinstance(raw[index], dict):
        return ""
    if raw[index].get("fainted"):
        return ""
    return str(raw[index].get("species") or raw[index].get("name") or "")


def _draft_name(action: dict, packet: dict) -> str:
    card_id = str(action.get("card_id") or "")
    names = packet.get("names") or {}
    if card_id in names:
        return names[card_id]
    return card_id or "this card"


def _draft_opinion(packet: dict, post) -> str:
    """Ask which card to take before the check is shown our pick."""
    prompt = "\n".join([
        "Phase: draft",
        "Choose the one card you would draft. No other pick has been made.",
        "Legal options:",
        *packet["options"],
        'Reply with JSON only: {"card_id":"<one id from the list>"}',
    ])
    try:
        reply = (post or _post_groq)(prompt)
    except CheckFailed:
        return "none"
    parsed = _parse_json(reply)
    if not isinstance(parsed, dict):
        return "none"
    legal = packet.get("legal") or set()
    names = packet.get("names") or {}
    card_id = str(parsed.get("card_id") or "")
    if card_id not in legal:
        wanted = fold_species(parsed.get("species") or card_id)
        card_id = next(
            (cid for cid, name in names.items() if fold_species(name) == wanted or fold_species(cid) == wanted),
            "",
        )
    if card_id not in legal:
        return "none"
    return names.get(card_id, card_id)


def _emit(lines: list[str]) -> None:
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def _timeout() -> float:
    try:
        return float(os.environ.get("LLM_TIMEOUT") or "4")
    except ValueError:
        return 4.0


def _post_groq(prompt: str) -> str:
    key = (os.environ.get("LLM_API_KEY") or os.environ.get("GROQ_API_KEY") or "").strip()
    if not key:
        raise CheckFailed("no API key")
    base = (os.environ.get("LLM_BASE_URL") or DEFAULT_BASE).rstrip("/")
    model = (os.environ.get("LLM_MODEL") or DEFAULT_MODEL).strip()
    request_body = {
        "model": model,
        "temperature": 0,
        "max_tokens": 1000,
        "messages": [
            {"role": "system", "content": _RULES},
            {"role": "user", "content": prompt},
        ],
    }
    if "gpt-oss" in model:
        # Reasoning tokens count toward max_tokens. Keep them short so the
        # JSON answer arrives inside the timeout.
        request_body["reasoning_effort"] = "low"
    body = json.dumps(request_body).encode("utf-8")
    timeout = _timeout()
    request = urllib.request.Request(
        f"{base}/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            # Cloudflare rejects urllib's default client with error 1010 and
            # Groq never sees the call.
            "User-Agent": "groq-python/0.11.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise CheckFailed(f"HTTP {exc.code}") from exc
    except TimeoutError:
        raise CheckFailed("timeout")
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise CheckFailed("timeout") from exc
        raise CheckFailed("request failed") from exc
    except json.JSONDecodeError as exc:
        raise CheckFailed("request failed") from exc
    message = ((payload.get("choices") or [{}])[0].get("message") or {})
    # Only the answer. The reasoning text can quote JSON that is not the verdict.
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part) for part in content
        )
    if not str(content).strip():
        raise CheckFailed("empty reply")
    return str(content)


_RULES = """You check one decision in a Pokémon doubles draft match. Reply with JSON only, no markdown.
{"verdict":"ok","reason":"<one sentence>"} when the program action does something.
{"verdict":"fail","failure":"<name>","replacement":<one legal action>,"reason":"<one sentence>"} when it does nothing.
The reason is what a player would say about the action that should be played. No scores, no mention of a program, and no mention of an error.

failure is exactly one of:
- no_damage: the chosen damaging move cannot damage its target
- no_ally: Helping Hand, Coaching, Follow Me, Rage Powder, After You, Ally Switch, Aromatic Mist, Hold Hands, or Decorate while that slot's partner is fainted and is not switching in
- fakeout: Fake Out from a Pokémon that was already on the field. A lead's Fake Out fails when the battle turn is greater than 1. Fake Out is fine on the turn that Pokémon switches in
- repeat_protect: Protect, Detect, Spiky Shield, Baneful Bunker, King's Shield, Silk Trap, Burning Bulwark, or Obstruct in a slot whose previous move was one of those
- stamina_multihit: Scale Shot, Icicle Spear, Bullet Seed, Rock Blast, Pin Missile, or Tail Slap into a Stamina target when the program action is not knocking that target out

Do not reject a move over a type-chart hunch, a damage guess, or a target you merely like less.
The replacement must be copied from the legal options. An action that is not listed is ignored.
"""


def _packet(decision: dict, state: dict) -> dict:
    state = state or {}
    action = decision.get("action") or {}
    phase = str(state.get("phase") or action.get("type") or "decision")
    observation = state.get("observation") or {}
    kind, options, legal, names = _legal(action, state, observation)
    program_text = _describe(action)
    prompt = "\n".join([
        f"Phase: {phase}",
        *_board_lines(observation, action, state.get("session_id")),
        "Legal options:",
        *options,
        f"Program action: {program_text}",
        "Reply with JSON only.",
    ])
    return {
        "phase": phase,
        "kind": kind,
        "options": options,
        "legal": legal,
        "program": action,
        "program_text": program_text,
        "prompt": prompt,
        "observation": observation,
        "names": names,
    }


def _legal(action: dict, state: dict, observation: dict) -> tuple[str, list[str], object, dict]:
    kind = action.get("type")
    if kind == "doubles_turn":
        template = _template(state) or {"slots": []}
        slots = list(template.get("slots") or [])
        parsed = [_slot_choices(slot, index, observation) for index, slot in enumerate(slots[:2])]
        while len(parsed) < 2:
            parsed.append([{"kind": "pass", "slot": len(parsed)}])
        columns = [[_choice_payload(choice) for choice in column] for column in parsed]
        lines = []
        for index, column in enumerate(columns):
            shown = " | ".join(_describe_slot(option) for option in column) or "pass"
            lines.append(f"  slot {index}: {shown}")
        return "doubles", lines, columns, {}
    if kind == "draft_pick":
        labels = {}
        for card in observation.get("available_cards") or []:
            if isinstance(card, dict) and card.get("card_id"):
                labels[str(card["card_id"])] = str(card.get("species") or card.get("name") or card["card_id"])
            elif isinstance(card, str):
                labels[card] = card
        ids = []
        for entry in (state.get("legal_actions") or {}).get("actions") or []:
            payload = ((entry.get("input") or {}).get("action")) or {}
            card_id = str(payload.get("card_id") or "")
            if payload.get("type") == "draft_pick" and card_id:
                ids.append(card_id)
        if not ids and action.get("card_id"):
            ids.append(str(action["card_id"]))
        shown = " | ".join(f"{labels.get(card_id, card_id)} {card_id}" for card_id in ids)
        return "draft", [f"  cards: {shown}"], set(ids), labels
    if kind == "select_lineup":
        roster = _template(state).get("roster") or action.get("bring") or []
        names = []
        for entry in roster:
            if isinstance(entry, str):
                names.append(entry)
            elif isinstance(entry, dict):
                names.append(str(entry.get("species") or entry.get("name") or ""))
        names = [name for name in names if name]
        return "lineup", [f"  roster: {' | '.join(names)}"], names, {}
    return "other", [f"  { _describe(action) }"], None, {}


def _template(state: dict) -> dict:
    actions = (state.get("legal_actions") or {}).get("actions") or []
    if not actions:
        return {}
    return ((actions[0].get("input") or {}).get("action")) or {}


def _board_lines(observation: dict, action: dict, session_id: object) -> list[str]:
    if action.get("type") != "doubles_turn":
        return []
    lines = [f"Turn: {observation.get('turn') or 1}"]
    lines.append("Us: " + _side(observation.get("active_pokemon")))
    lines.append("Them: " + _side(observation.get("opponent_active_pokemon") or observation.get("opponent_active")))
    for slot in (0, 1):
        lines.append(f"Slot {slot} previous move: {previous_move(session_id, slot, observation) or 'none'}")
    return lines


def _side(raw: object) -> str:
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list) or not raw:
        return "unknown"
    parts = []
    for mon in raw:
        if not isinstance(mon, dict) or mon.get("fainted"):
            parts.append("fainted")
            continue
        species = mon.get("species") or mon.get("name") or "?"
        ability = mon.get("ability") or ""
        current, maximum = mon.get("current_hp"), mon.get("max_hp")
        hp = f" {current}/{maximum}" if current is not None and maximum else ""
        extra = f" ability {ability}" if ability else ""
        parts.append(f"{species}{hp}{extra}")
    return ", ".join(parts)


def _drops_turn_one_fake_out(program: dict, replacement: dict, observation: dict) -> bool:
    """A connecting turn-1 Fake Out is not something the check may take away."""
    if int(observation.get("turn") or 1) > 1 or program.get("type") != "doubles_turn":
        return False
    for key in ("slot_0", "slot_1"):
        old = program.get(key) or {}
        new = replacement.get(key) or {}
        if fold_species(old.get("move_id")) != "fakeout" or old.get("type") != "move":
            continue
        if fold_species(new.get("move_id")) != "fakeout" or new.get("type") != "move":
            return True
    return False


def _accept(replacement: object, packet: dict) -> dict | None:
    if not isinstance(replacement, dict):
        return None
    kind = packet["kind"]
    if kind == "doubles":
        return _accept_doubles(replacement, packet["legal"])
    if kind == "draft":
        card_id = str(replacement.get("card_id") or "")
        if card_id not in (packet["legal"] or set()):
            return None
        return {"type": "draft_pick", "card_id": card_id}
    if kind == "lineup":
        return _accept_lineup(replacement, packet["legal"] or [])
    return None


def _accept_doubles(replacement: dict, columns: list[list[dict]]) -> dict | None:
    picked = []
    for index in (0, 1):
        raw = replacement.get(f"slot_{index}")
        if raw is None and isinstance(replacement.get("slots"), list) and index < len(replacement["slots"]):
            raw = replacement["slots"][index]
        if not isinstance(raw, dict):
            return None
        match = next((option for option in columns[index] if _same_slot(option, raw)), None)
        if match is None:
            return None
        picked.append(match)
    if picked[0].get("type") == "pass" and picked[1].get("type") == "pass":
        return None
    if (
        picked[0].get("type") == "switch"
        and picked[1].get("type") == "switch"
        and fold_species(picked[0].get("species")) == fold_species(picked[1].get("species"))
    ):
        return None
    return {"type": "doubles_turn", "slot_0": picked[0], "slot_1": picked[1]}


def _accept_lineup(replacement: dict, roster: list[str]) -> dict | None:
    by_fold = {fold_species(name): name for name in roster}
    bring_in = replacement.get("bring")
    leads_in = replacement.get("leads")
    if not isinstance(bring_in, list) or not isinstance(leads_in, list):
        return None
    bring = []
    seen = set()
    for name in bring_in:
        key = fold_species(str(name))
        if key not in by_fold or key in seen:
            return None
        seen.add(key)
        bring.append(by_fold[key])
    if len(bring) != min(4, len(roster)):
        return None
    leads = []
    lead_seen = set()
    brought = {fold_species(name) for name in bring}
    for name in leads_in:
        key = fold_species(str(name))
        if key not in brought or key in lead_seen:
            return None
        lead_seen.add(key)
        leads.append(by_fold[key])
    if len(leads) != min(2, len(bring)):
        return None
    rest = [name for name in bring if fold_species(name) not in lead_seen]
    return {"type": "select_lineup", "bring": leads + rest, "leads": leads}


def _same_slot(offered: dict, picked: dict) -> bool:
    if offered.get("type") != picked.get("type"):
        return False
    if offered["type"] == "move":
        return (
            fold_species(offered.get("move_id")) == fold_species(picked.get("move_id"))
            and int(offered.get("target") or 0) == int(picked.get("target") or 0)
        )
    if offered["type"] == "switch":
        return fold_species(offered.get("species")) == fold_species(picked.get("species"))
    return True


def _describe(action: dict) -> str:
    kind = action.get("type")
    if kind == "doubles_turn":
        return " | ".join(
            f"slot {index} {_describe_slot(action.get(f'slot_{index}') or {})}" for index in (0, 1)
        )
    if kind == "draft_pick":
        return f"draft {action.get('card_id')}"
    if kind == "select_lineup":
        bring = ", ".join(action.get("bring") or [])
        leads = ", ".join(action.get("leads") or [])
        return f"bring {bring}; lead {leads}"
    return json.dumps(action, sort_keys=True, default=str)


def _describe_slot(slot: dict) -> str:
    if slot.get("type") == "move":
        return f"move {slot.get('move_id')} target {slot.get('target')}"
    if slot.get("type") == "switch":
        return f"switch {slot.get('species')}"
    return "pass"


def _parse_json(text: str) -> dict | None:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None
