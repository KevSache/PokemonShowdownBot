"""Download the species and move tables this agent reads.

Writes ``cache/pokedex.json`` and ``cache/moves.json`` next to this file.
Run it once after cloning. The battle clock is too short to download them
during a match.
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

CACHE = Path(__file__).resolve().parent / "cache"
FILES = {
    "pokedex.json": "https://play.pokemonshowdown.com/data/pokedex.json",
    "moves.json": "https://play.pokemonshowdown.com/data/moves.json",
}


def main() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    for name, url in FILES.items():
        destination = CACHE / name
        request = urllib.request.Request(url, headers={"User-Agent": "414Final-set-loader"})
        with urllib.request.urlopen(request, timeout=60) as response:
            destination.write_bytes(response.read())
        print(f"Wrote {destination} ({destination.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
