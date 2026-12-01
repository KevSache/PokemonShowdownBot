"""Tournament entry point for the battle code in this folder.

The AltruAgent starter imports ``create_agent`` by module name. This file
lives next to ``battle_agent.py``, so a teammate does not point the starter
at a path on someone else's computer.

    python -m agent --match --agent showdown_agent:create_agent
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def create_agent():
    """Return the decision function for one match."""

    def choose_action(state, context):
        from altruagent import WithReasoning

        from battle_agent import battle_action

        raw = getattr(state, "raw", None) or {}
        decision = battle_action(raw)
        if decision is None:
            legal = getattr(state, "legal_actions", None) or []
            return legal[0] if legal else None
        from move_check import review_decision

        decision = review_decision(decision, raw)
        return WithReasoning(decision["action"], decision.get("reasoning_summary") or "")

    return choose_action
