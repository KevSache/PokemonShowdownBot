"""Tournament entry point for the battle code in this folder.

The AltruAgent starter imports ``create_agent`` by module name. This file
lives next to ``battle_agent.py``, so a teammate does not point the starter
at a path on someone else's computer.

    python -m agent --match --agent showdown_agent:create_agent
"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def create_agent():
    """Return the decision function for one match."""

    def choose_action(state, context):
        from altruagent import WithReasoning

        raw = getattr(state, "raw", None) or {}
        try:
            from battle_agent import battle_action

            decision = battle_action(raw, commit=False)
        except Exception:
            # An exception here would forfeit the decision. Any legal action is better.
            _report("battle_action failed; playing a safe legal action instead")
            return fallback_action(state)
        if decision is None:
            legal = getattr(state, "legal_actions", None) or []
            return legal[0] if legal else None
        try:
            from move_check import review_decision

            decision = review_decision(decision, raw)
        except Exception:
            _report("review_decision failed; keeping the scorer's action")
        try:
            from battle_agent import commit_action

            commit_action(raw, decision["action"])
        except Exception:
            _report("commit_action failed; this turn is not remembered")
        return WithReasoning(decision["action"], decision.get("reasoning_summary") or "")

    return choose_action


def fallback_action(state):
    """A legal action built straight from the template, used when the scorer fails.

    The Team Preview and doubles templates list options rather than an action,
    so those are filled in: the first four of the roster with the first two
    leading, and each slot's first move at a foe, else a switch, else pass.
    """
    raw = getattr(state, "raw", None) or {}
    legal = (raw.get("legal_actions") or {}).get("actions") or []
    template = ((legal[0].get("input") or {}).get("action")) or {} if legal else {}
    if template.get("type") == "select_lineup":
        entries = template.get("roster") or (raw.get("observation") or {}).get("your_roster") or []
        roster = [_name(entry) for entry in entries]
        roster = [name for name in dict.fromkeys(roster) if name]
        return {"type": "select_lineup", "bring": roster[:4], "leads": roster[:2]}
    if template.get("type") == "doubles_turn":
        return _fallback_turn(template)
    offered = getattr(state, "legal_actions", None) or []
    if offered:
        return offered[0]
    # A draft pick template already names one card.
    return template or None


def _fallback_turn(template: dict) -> dict:
    slots = sorted(template.get("slots") or [], key=lambda slot: slot.get("slot", 0))
    chosen = []
    for index in (0, 1):
        options = slots[index].get("options") or [] if index < len(slots) else []
        taken = {choice.get("species") for choice in chosen if choice["type"] == "switch"}
        chosen.append(_fallback_slot(options, taken))
    return {"type": "doubles_turn", "slot_0": chosen[0], "slot_1": chosen[1]}


def _fallback_slot(options: list[dict], taken: set) -> dict:
    for option in options:
        if option.get("type") == "move" and option.get("move_id"):
            targets = [int(target) for target in option.get("targets") or []]
            target = next((value for value in targets if value > 0), targets[0] if targets else 0)
            return {"type": "move", "move_id": option["move_id"], "target": target}
    for option in options:
        if option.get("type") == "switch" and option.get("species") and option["species"] not in taken:
            return {"type": "switch", "species": option["species"]}
    return {"type": "pass"}


def _name(entry: object) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return str(entry.get("species") or entry.get("name") or "")
    return ""


def _report(message: str) -> None:
    sys.stderr.write(f"[agent] {message}.\n")
    traceback.print_exc()
    sys.stderr.flush()
