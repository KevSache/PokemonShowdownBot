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

4. For the model agent, set `GEMINI_API_KEY` or `LLM_API_KEY` in `.env` to a Gemini key from [Google AI Studio](https://aistudio.google.com). The model defaults to `gemini-3.5-flash-lite`. A key that starts with `gsk_` is sent to Groq instead. Battle and preview calls wait 20 seconds after the previous one so the token limit can refill. Draft picks wait 3 seconds. `LLM_CALL_GAP` changes the 20 second pause. A rate limit waits up to 30 seconds on a battle turn, then tries once more.

## Run

From this folder. Leave the process running until you stop it with Ctrl+C. One process uses the key. A second process with the same key is turned away.

Two agents take the same flags. With no `--groq`, the process is the scored agent in `showdown_agent.py`. `--groq` (or `--gemini`) is the model agent in `groq_agent.py`. `--check-tournament` cannot be combined with `--match` or `--tournament`.

### Check the connection

This plays nothing. It checks that the control plane is reachable, that the Official Agent Key is accepted, that game assignments can be listed, and that the chosen agent can be created. The model-agent check also requires the Gemini key, because creating that agent reads it.

```bash
python run_agent.py --check-tournament
python run_agent.py --groq --check-tournament
```

### Test matches

On the tournament dashboard's Testing page, create a match and set your seat to Mine (self-hosted), or join one from Open matches. Then run one of these and leave it running. The process prints that it is waiting, and it picks up the match within about 10 seconds of the last seat filling.

```bash
python run_agent.py
python run_agent.py --groq
```

### Tournament matches

On the dashboard, register the agent for the tournament. When a round starts, the games are assigned to the key. Keep the process running for the round.

```bash
python run_agent.py --tournament
python run_agent.py --groq --tournament
```

### Test matches and tournament matches

One process can play both. A test-match process leaves a tournament game unplayed, and a tournament process leaves a test match unplayed.

```bash
python run_agent.py --tournament --match
python run_agent.py --groq --tournament --match
```
