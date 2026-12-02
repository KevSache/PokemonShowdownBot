"""The Groq agent asks the model. These tests never call Groq."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from battle_agent import speed, use_known_sets
from groq_agent import (
    BATTLE_GAP,
    BATTLE_RATE_WAIT,
    DRAFT_GAP,
    DRAFT_RATE_WAIT,
    MAX_TOKENS,
    GroqBattleAgent,
    GroqError,
    _retry_seconds_from_text,
    llm_settings,
    parse_json_object,
    system_prompt,
)


PELI = {
    "card_id": "vgc-pelipper",
    "species": "Pelipper",
    "item": "Choice Scarf",
    "ability": "Drizzle",
    "nature": "Modest",
    "types": ["water", "flying"],
    "base_stats": {"hp": 60, "atk": 50, "def": 100, "spa": 95, "spd": 70, "spe": 65},
    "moves": ["Hurricane", "Weather Ball", "Tailwind", "Protect"],
}
ARCH = {"species": "Archaludon"}
BASC = {"species": "Basculegion"}
FARIG = {"species": "Farigiraf"}
AMOONG = {"species": "Amoonguss"}
INCIN = {
    "species": "Incineroar",
    "item": "Safety Goggles",
    "ability": "Intimidate",
    "moves": ["Fake Out", "Knock Off", "Flare Blitz", "Parting Shot"],
    "base_stats": {"hp": 95, "atk": 115, "def": 90, "spa": 80, "spd": 90, "spe": 60},
}
RILLA = {"species": "Rillaboom"}
KARP = {"card_id": "vgc-magikarp", "species": "Magikarp", "item": "Focus Sash", "ability": "Swift Swim", "moves": ["Splash"]}
OURS = [PELI, ARCH, BASC, FARIG, AMOONG]


def setUpModule():
    use_known_sets(
        {
            "archaludon": {
                "species": "Archaludon",
                "item": "Leftovers",
                "ability": "Stamina",
                "moves": ["Electro Shot", "Flash Cannon", "Draco Meteor", "Protect"],
            },
            "basculegion": {
                "species": "Basculegion",
                "item": "Choice Band",
                "ability": "Swift Swim",
                "moves": ["Wave Crash", "Last Respects", "Aqua Jet", "Protect"],
            },
            "farigiraf": {
                "species": "Farigiraf",
                "item": "Sitrus Berry",
                "ability": "Armor Tail",
                "moves": ["Trick Room", "Psychic", "Helping Hand", "Protect"],
            },
            "amoonguss": {
                "species": "Amoonguss",
                "item": "Rocky Helmet",
                "ability": "Regenerator",
                "moves": ["Spore", "Rage Powder", "Pollen Puff", "Protect"],
            },
            "rillaboom": {
                "species": "Rillaboom",
                "item": "Assault Vest",
                "ability": "Grassy Surge",
                "moves": ["Fake Out", "Grassy Glide", "Wood Hammer", "U-turn"],
            },
        }
    )


def tearDownModule():
    use_known_sets(None)


class FakeGroq:
    model = "fake"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def complete(self, messages, *, timeout, temperature, max_tokens):
        self.calls.append(
            {"messages": messages, "timeout": timeout, "temperature": temperature, "max_tokens": max_tokens}
        )
        item = self.answers.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _agent(client):
    return GroqBattleAgent(client, log=lambda _message: None)


def _payload(client, index=0):
    return json.loads(client.calls[index]["messages"][1]["content"])


def _line(rows, species):
    return next(row for row in rows if row.startswith(species + " |") or row.startswith(species + "|"))


def _speed(line):
    header = line.split(" || ", 1)[0]
    part = next(bit for bit in header.split(" | ") if bit.startswith("spe "))
    return float(part.split()[1])


def _draft_state():
    cards = [KARP, PELI]
    return {
        "session_id": "match-1",
        "phase": "draft",
        "current_actor": {"agent_id": "us"},
        "observation": {
            "current_seat": "us",
            "available_cards": cards,
            "rosters": {"us": [ARCH], "them": [INCIN, RILLA]},
        },
        "legal_actions": {
            "actions": [
                {"action_id": f"draft_pick:{card['card_id']}", "input": {"action": {"type": "draft_pick", "card_id": card["card_id"]}}}
                for card in cards
            ]
        },
    }


def _lineup_state():
    return {
        "session_id": "match-1",
        "phase": "team_preview",
        "observation": {"your_roster": OURS, "opponent_roster": [INCIN, RILLA, {"species": "Kingambit"}, {"species": "Gholdengo"}, {"species": "Dragonite"}, {"species": "Garchomp"}]},
        "legal_actions": {
            "actions": [
                {
                    "input": {
                        "action": {
                            "type": "select_lineup",
                            "roster": [mon["species"] for mon in OURS],
                            "bring_count": 4,
                            "lead_count": 2,
                        }
                    }
                }
            ]
        },
    }


def _battle_state():
    pelipper = dict(PELI, current_hp=40, max_hp=135)
    foe = dict(INCIN, current_hp=80, max_hp=170)
    return {
        "session_id": "match-1",
        "phase": "moving",
        "observation": {
            "turn": 4,
            "is_doubles": True,
            "weather": "rain",
            "side_conditions": ["tailwind"],
            "fields": ["trickroom"],
            "active_pokemon": [pelipper, {"species": "Archaludon", "fainted": True, "current_hp": 0}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
            "opponent_roster": [INCIN, {"species": "Gholdengo"}, {"species": "Dragonite"}, {"species": "Kingambit"}],
        },
        "legal_actions": {
            "actions": [
                {
                    "input": {
                        "action": {
                            "type": "doubles_turn",
                            "slots": [
                                {
                                    "slot": 0,
                                    "active": {"species": "Pelipper"},
                                    "options": [
                                        {"type": "move", "move_id": "Hurricane", "targets": [1, 2]},
                                        {"type": "move", "move_id": "Protect", "targets": [0]},
                                    ],
                                },
                                {"slot": 1, "options": [{"type": "pass"}]},
                            ],
                        }
                    }
                }
            ]
        },
    }


class PromptTests(unittest.TestCase):
    def test_the_prompt_carries_the_draft_sets_and_the_same_stats(self):
        client = FakeGroq('{"card_id": "vgc-magikarp", "reasoning_summary": "Magikarp is the pick."}')
        decision = _agent(client).choose_action(_draft_state(), None)

        self.assertEqual(decision.action["card_id"], "vgc-magikarp")
        self.assertIn("not given a recommended", client.calls[0]["messages"][0]["content"])
        self.assertEqual(client.calls[0]["temperature"], 0.4)
        self.assertEqual(client.calls[0]["timeout"], 10.0)
        payload = _payload(client)
        pelipper = _line(payload["pool"], "Pelipper")
        self.assertIn("item Choice Scarf (revealed)", pelipper)
        self.assertIn("ability Drizzle", pelipper)
        self.assertIn("Hurricane", pelipper)
        self.assertIn("Weather Ball", pelipper)
        self.assertIn("Tailwind", pelipper)
        self.assertIn("Protect", pelipper)
        self.assertIn("base 60/50/100/95/70/65", pelipper)
        self.assertIn(f"lv50 ", pelipper)
        self.assertIn("/63/", pelipper)
        self.assertIn("/126/", pelipper)
        self.assertEqual(_speed(pelipper), round(speed(PELI, False), 1))
        self.assertEqual(_speed(pelipper), 127.5)
        arch = _line(payload["your_draft"], "Archaludon")
        self.assertIn("item Leftovers (draft_card)", arch)
        self.assertIn("ability Stamina", arch)
        self.assertIn("Electro Shot", arch)
        theirs = payload["opponent_draft"]
        self.assertIn("ability Intimidate", _line(theirs, "Incineroar"))
        rilla = _line(theirs, "Rillaboom")
        self.assertIn("item Assault Vest", rilla)
        self.assertIn("Wood Hammer", rilla)
        self.assertNotIn("score", json.dumps(payload))

    def test_a_later_turn_still_has_the_whole_draft(self):
        client = FakeGroq(
            '{"card_id": "vgc-pelipper", "reasoning_summary": "Take Pelipper."}',
            '{"bring": ["Pelipper", "Archaludon", "Basculegion", "Farigiraf"], "leads": ["Pelipper", "Farigiraf"], "reasoning_summary": "Leave Amoonguss."}',
            '{"slot_0": {"type": "move", "move_id": "Hurricane", "target": 1}, "slot_1": {"type": "pass"}, "reasoning_summary": "Hurricane the Incineroar."}',
        )
        agent = _agent(client)
        opening = _draft_state()
        opening["observation"]["rosters"]["us"] = OURS
        opening["observation"]["available_cards"] = [PELI]
        opening["legal_actions"]["actions"] = opening["legal_actions"]["actions"][1:]
        agent.choose_action(opening, None)
        agent.choose_action(_lineup_state(), None)
        decision = agent.choose_action(_battle_state(), None)

        self.assertEqual(decision.action["slot_0"], {"type": "move", "move_id": "Hurricane", "target": 1})
        payload = _payload(client, 2)
        ours = payload["your_draft"]
        self.assertEqual(
            {_line(ours, name).split(" | ", 1)[0] for name in ("Pelipper", "Archaludon", "Basculegion", "Farigiraf", "Amoonguss")},
            {"Pelipper", "Archaludon", "Basculegion", "Farigiraf", "Amoonguss"},
        )
        amoong = _line(ours, "Amoonguss")
        self.assertIn("not brought", amoong)
        self.assertIn("Rocky Helmet", amoong)
        self.assertIn("Spore", amoong)
        self.assertIn("benched", _line(ours, "Farigiraf"))
        self.assertIn("Choice Band", _line(ours, "Basculegion"))
        pelipper = _line(ours, "Pelipper")
        self.assertIn("active slot 0", pelipper)
        self.assertIn("hp 40/", pelipper)
        self.assertGreater(_speed(pelipper), 200)
        rilla = _line(payload["opponent_draft"], "Rillaboom")
        self.assertIn("not brought", rilla)
        self.assertIn("ability Grassy Surge", rilla)
        self.assertTrue(payload["field"]["trick_room"])
        self.assertTrue(payload["field"]["your_tailwind"])
        self.assertEqual(payload["board"]["opponent_slots"][0]["species"], "Incineroar")
        self.assertIn("Brought", payload["your_previous_decisions"][1])
        hurricane = next(option for option in payload["reply"]["slots"][0]["options"] if option["move_id"] == "Hurricane")
        self.assertEqual(hurricane["targets"][0]["who"], "opponent slot 0 Incineroar")

    def test_an_illegal_target_is_retried_and_a_dead_model_uses_the_first_legal_action(self):
        client = FakeGroq(
            '{"slot_0": {"type": "move", "move_id": "Hurricane", "target": -1}, "slot_1": {"type": "pass"}}',
            "I like slot 0 Hurricane at 1. {\"slot_0\": {\"type\": \"move\", \"move_id\": \"Hurricane\", \"target\": 1}, \"slot_1\": {\"type\": \"pass\"}, \"reasoning_summary\": \"Hit Incineroar.\"}",
        )
        agent = _agent(client)
        decision = agent.choose_action(_battle_state(), None)
        self.assertEqual(decision.action["slot_0"]["target"], 1)
        self.assertIn("invalid", client.calls[1]["messages"][-1]["content"])

        failed = FakeGroq(GroqError("down"), GroqError("still down"))
        fallback = _agent(failed).choose_action(_battle_state(), None)
        self.assertEqual(fallback.action["slot_0"], {"type": "move", "move_id": "Hurricane", "target": 1})
        self.assertIn("first legal action", fallback.reasoning_summary)

    def test_the_model_choice_is_not_replaced_by_the_scored_policy(self):
        client = FakeGroq('{"card_id": "vgc-magikarp", "reasoning_summary": "Splash."}')
        with mock.patch("battle_agent.choose_draft", side_effect=AssertionError("scored draft")), mock.patch(
            "battle_agent.choose_lineup", side_effect=AssertionError("scored lineup")
        ), mock.patch("battle_agent.choose_doubles_turn", side_effect=AssertionError("scored turn")):
            decision = _agent(client).choose_action(_draft_state(), None)
        self.assertEqual(decision.action, {"type": "draft_pick", "card_id": "vgc-magikarp"})

    def test_launch_flag_selects_this_agent(self):
        from run_agent import launch_args

        self.assertEqual(launch_args(["--groq"]), ["--agent", "groq_agent:create_agent", "--match"])
        self.assertEqual(launch_args(["--gemini"]), ["--agent", "groq_agent:create_agent", "--match"])
        self.assertEqual(launch_args(["--groq", "--tournament"]), ["--agent", "groq_agent:create_agent", "--tournament"])
        self.assertEqual(launch_args([]), ["--agent", "showdown_agent:create_agent", "--match"])

    def test_an_oversized_groq_request_is_not_retried(self):
        client = FakeGroq(GroqError("Groq request failed (HTTP 413: Request too large tokens per minute Limit 8000, Requested 9739)"))
        decision = _agent(client).choose_action(_battle_state(), None)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["max_tokens"], MAX_TOKENS)
        self.assertLessEqual(MAX_TOKENS, 1600)
        self.assertIn("first legal action", decision.reasoning_summary)

    def test_json_is_taken_from_the_end_of_a_reasoning_trace(self):
        parsed = parse_json_object('thinking {"card_id": "nope"} then {"card_id": "vgc-pelipper"}')
        self.assertEqual(parsed["card_id"], "vgc-pelipper")
        self.assertIn("Type chart", system_prompt())
        self.assertEqual(
            llm_settings({"LLM_API_KEY": "AQ.test-key", "GEMINI_MODEL": "gemini-3.5-flash-lite"}),
            (
                "Gemini",
                "AQ.test-key",
                "gemini-3.5-flash-lite",
                "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            ),
        )
        self.assertEqual(llm_settings({"LLM_API_KEY": "gsk_test"})[0], "Groq")
        self.assertEqual(_retry_seconds_from_text("Please retry in 12.5s."), 12.5)
        self.assertEqual(_retry_seconds_from_text('{"retryDelay": "8s"}'), 8.0)

    def test_later_decisions_wait_so_the_token_window_can_refill(self):
        sleeps = []
        clock = {"t": 100.0}

        def now():
            return clock["t"]

        def sleep(seconds):
            sleeps.append(seconds)
            clock["t"] += seconds

        answer = '{"card_id": "vgc-magikarp", "reasoning_summary": "Splash."}'
        agent = GroqBattleAgent(FakeGroq(answer, answer), log=lambda _message: None, sleep=sleep, now=now)
        agent.choose_action(_draft_state(), None)
        agent.choose_action(_draft_state(), None)
        self.assertEqual(sleeps, [DRAFT_GAP])

        battle = (
            '{"slot_0": {"type": "move", "move_id": "Hurricane", "target": 1}, '
            '"slot_1": {"type": "pass"}, "reasoning_summary": "Hit."}'
        )
        battle_agent = GroqBattleAgent(FakeGroq(battle, battle), log=lambda _message: None, sleep=sleep, now=now)
        battle_agent.choose_action(_battle_state(), None)
        battle_agent.choose_action(_battle_state(), None)
        self.assertEqual(sleeps, [DRAFT_GAP, BATTLE_GAP])

    def test_a_rate_limit_waits_out_the_window_and_retries_the_same_prompt(self):
        sleeps = []
        clock = {"t": 0.0}

        def now():
            return clock["t"]

        def sleep(seconds):
            sleeps.append(seconds)
            clock["t"] += seconds

        client = FakeGroq(
            GroqError("Gemini request failed (HTTP 429: quota exceeded. Please retry in 45s)", retry_after=45),
            '{"slot_0": {"type": "move", "move_id": "Hurricane", "target": 1}, "slot_1": {"type": "pass"}, "reasoning_summary": "Waited."}',
        )
        decision = GroqBattleAgent(client, log=lambda _message: None, sleep=sleep, now=now).choose_action(
            _battle_state(), None
        )
        self.assertEqual(decision.action["slot_0"]["target"], 1)
        self.assertEqual(sleeps, [BATTLE_RATE_WAIT])
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(client.calls[1]["messages"]), 2)

        draft = FakeGroq(
            GroqError("HTTP 429: quota", retry_after=45),
            '{"card_id": "vgc-magikarp", "reasoning_summary": "Splash."}',
        )
        GroqBattleAgent(draft, log=lambda _message: None, sleep=sleep, now=now).choose_action(_draft_state(), None)
        self.assertEqual(sleeps[-1], DRAFT_RATE_WAIT)


if __name__ == "__main__":
    unittest.main()
