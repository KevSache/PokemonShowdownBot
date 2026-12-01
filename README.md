# Pokémon draft agent

Draft, team preview, and doubles decisions are made in this folder. Connecting to a match uses the [AltruAgent starter](https://github.com/UCLA-Trustworthy-AI-Lab/altruagent-starter), installed as a Python package. This repo does not store a path to anyone's computer.

## Setup

1. Install the starter into the Python you will use to run the agent:

```bash
git clone https://github.com/UCLA-Trustworthy-AI-Lab/altruagent-starter
cd altruagent-starter
python -m pip install -e .
```

2. In this folder, copy `.env.example` to `.env` and set `ALTRUAGENT_OFFICIAL_AGENT_KEY` to your own key. One key belongs to one person.

3. Download the species and move tables once:

```bash
python fetch_cache.py
```

## Run

From this folder:

```bash
python run_agent.py
```

That plays a Testing match. `python run_agent.py --tournament` plays scored games. `python run_agent.py --check-tournament` checks the key and stops.

Each person runs their own process. Two processes cannot use the same key.
