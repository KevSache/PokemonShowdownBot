"""Start a match from this folder.

Uses whichever Python is running this file. That Python needs the AltruAgent
starter installed (``pip install -e`` the starter). The Official Agent Key is
read from ``.env`` in this folder, or from the environment if it is already set.

    python run_agent.py
    python run_agent.py --tournament
    python run_agent.py --check-tournament
    python run_agent.py --groq
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AGENT_SPEC = "showdown_agent:create_agent"
GROQ_SPEC = "groq_agent:create_agent"


def launch_args(argv: list[str]) -> list[str]:
    """Flags for ``python -m agent``. Defaults to a Testing match and this repo's agent.

    ``--groq`` or ``--gemini`` selects the model agent. An explicit ``--agent`` still wins.
    """
    llm = "--groq" in argv or "--gemini" in argv
    args = [arg for arg in argv if arg not in {"--groq", "--gemini"}]
    spec = GROQ_SPEC if llm else AGENT_SPEC
    if not args:
        args = ["--match"]
    if "--agent" not in args:
        args = ["--agent", spec, *args]
    return args


def main() -> None:
    os.environ["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT), os.environ.get("PYTHONPATH", "")) if part
    )
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        from dotenv import load_dotenv
    except ModuleNotFoundError:
        sys.exit(
            "The AltruAgent starter is not installed for this Python.\n"
            "Clone the starter, then from that folder run: python -m pip install -e .\n"
            "Copy .env.example to .env in this folder and set your own Official Agent Key."
        )
    load_dotenv(ROOT / ".env")
    sys.argv = [sys.argv[0], *launch_args(sys.argv[1:])]
    try:
        import runpy

        runpy.run_module("agent", run_name="__main__")
    except ImportError as exc:
        if getattr(exc, "name", None) not in {None, "agent"} and "agent" not in str(exc):
            raise
        sys.exit(
            "The AltruAgent starter is not installed for this Python.\n"
            "Clone the starter, then from that folder run: python -m pip install -e .\n"
            "Copy .env.example to .env in this folder and set your own Official Agent Key."
        )


if __name__ == "__main__":
    main()
