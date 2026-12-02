"""Tests for the doubles battle policy."""

from __future__ import annotations

import csv
import io
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from battle_agent import (
    battle_action,
    choose_doubles_turn,
    choose_lineup,
    effectiveness,
    usage_score,
    use_dataset,
    use_draft_pool_log,
    use_draft_prior,
    use_known_sets,
    use_squads,
)


def setUpModule():
    use_dataset(None)
    use_draft_prior(None)
    use_draft_pool_log(None)
    use_known_sets(None)


class LaunchTests(unittest.TestCase):
    def test_launch_uses_this_repo_without_a_local_path(self):
        from run_agent import AGENT_SPEC, launch_args

        self.assertEqual(launch_args([]), ["--agent", AGENT_SPEC, "--match"])
        self.assertEqual(launch_args(["--tournament"]), ["--agent", AGENT_SPEC, "--tournament"])
        self.assertEqual(
            launch_args(["--agent", "examples.llm_agent", "--match"]),
            ["--agent", "examples.llm_agent", "--match"],
        )
        self.assertNotIn("Users", AGENT_SPEC)


def mon(species: str, types: list[str], **stats: int) -> dict:
    base = {"hp": 90, "atk": 100, "def": 90, "spa": 100, "spd": 90, "spe": 80}
    base.update(stats)
    return {"species": species, "types": types, "base_stats": base}


class TypeChartTests(unittest.TestCase):
    def test_standard_matchups(self):
        self.assertEqual(effectiveness("water", ["fire"]), 2)
        self.assertEqual(effectiveness("electric", ["ground"]), 0)
        self.assertEqual(effectiveness("ground", ["steel"]), 2)
        self.assertEqual(effectiveness("ground", ["fighting"]), 2)
        self.assertEqual(effectiveness("electric", ["steel"]), 0.5)
        self.assertEqual(effectiveness("dragon", ["fairy"]), 0)


class LineupTests(unittest.TestCase):
    def test_damage_taken_benches_an_equal_type(self):
        from battle_agent import _lineup_score

        frail = mon("snorlax", ["normal"], hp=160, spd=40, spe=80)
        frail["moves"] = ["Body Slam"]
        sturdy = mon("blissey", ["normal"], hp=255, spd=135, spe=80)
        sturdy["moves"] = ["Body Slam"]
        others = [mon(f"n{i}", ["normal"], spe=80) for i in range(3)]
        foe = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        foe["moves"] = ["Moonblast"]
        leads = tuple(others[:2])
        frail_score = _lineup_score(tuple(others + [frail]), leads, [foe])
        sturdy_score = _lineup_score(tuple(others + [sturdy]), leads, [foe])
        self.assertGreater(sturdy_score, frail_score)

    def test_water_leads_into_a_fire_roster(self):
        ours = [
            mon("blastoise", ["water"], spa=105, spe=78),
            mon("charizard", ["fire", "flying"]),
            mon("arcanine", ["fire"]),
            mon("talonflame", ["fire", "flying"], spe=126),
            mon("pyroar", ["fire", "normal"]),
            mon("typhlosion", ["fire"]),
        ]
        theirs = [mon(f"fire{i}", ["fire"]) for i in range(6)]
        action = choose_lineup(
            {"your_roster": ours, "opponent_roster": theirs},
            {"type": "select_lineup", "roster": [entry["species"] for entry in ours]},
        )
        self.assertEqual(action["type"], "select_lineup")
        self.assertEqual(len(action["bring"]), 4)
        self.assertEqual(len(set(action["bring"])), 4)
        self.assertEqual(len(action["leads"]), 2)
        self.assertTrue(set(action["leads"]).issubset(action["bring"]))
        self.assertIn("blastoise", action["leads"])

    def test_a_bulky_attacker_brings_its_one_answer(self):
        from battle_agent import _preview_answers

        def make(species, types, hp=90, atk=100, de=90, spa=100, spd=90, spe=80, moves=None):
            card = {
                "species": species,
                "types": types,
                "base_stats": {"hp": hp, "atk": atk, "def": de, "spa": spa, "spd": spd, "spe": spe},
            }
            if moves:
                card["moves"] = moves
            return card

        fires = [
            make("typhlosion", ["fire"], spa=109, spe=100, moves=["Flamethrower"]),
            make("arcanine", ["fire"], atk=110, spe=95, moves=["Flare Blitz"]),
            make("charizard", ["fire", "flying"], spa=109, spe=100, moves=["Flamethrower"]),
            make("pyroar", ["fire", "normal"], spa=109, spe=68, moves=["Flamethrower"]),
        ]
        raichu = make("raichu", ["electric"], hp=60, spa=110, de=55, spd=80, spe=110, moves=["Thunderbolt"])
        blastoise = make("blastoise", ["water"], spa=105, de=100, spd=105, moves=["Hydro Pump"])
        wall = make(
            "dondozo",
            ["water"],
            hp=150,
            atk=100,
            de=115,
            spd=65,
            spe=35,
            moves=["Wave Crash", "Liquidation"],
        )
        grasses = [make(f"grass{i}", ["grass"], hp=80, de=70, spd=70) for i in range(5)]
        ours = fires + [blastoise, raichu]
        self.assertEqual(_preview_answers(ours, grasses + [wall]), ["raichu"])
        action = choose_lineup(
            {"your_roster": ours, "opponent_roster": grasses + [wall]},
            {"roster": [card["species"] for card in ours]},
        )
        self.assertIn("raichu", action["bring"])

        rillaboom = make("rillaboom", ["grass"], hp=100, atk=125, de=90, spd=70, spe=85, moves=["Wood Hammer"])
        both = fires + [rillaboom, raichu]
        self.assertEqual(set(_preview_answers(both, grasses + [wall])), {"raichu", "rillaboom"})
        brought = choose_lineup(
            {"your_roster": both, "opponent_roster": grasses + [wall]},
            {"roster": [card["species"] for card in both]},
        )
        self.assertIn("raichu", brought["bring"])
        self.assertIn("rillaboom", brought["bring"])

    def test_battle_action_packages_the_lineup(self):
        roster = [mon("blastoise", ["water"]), mon("charizard", ["fire"]), mon("venusaur", ["grass"]), mon("pikachu", ["electric"]), mon("snorlax", ["normal"]), mon("garchomp", ["dragon", "ground"])]
        state = {
            "session_id": "game-1",
            "state_version": 4,
            "phase": "team_preview",
            "observation": {
                "your_roster": roster,
                "opponent_roster": [mon("klefki", ["steel"])] * 6,
            },
            "legal_actions": {"actions": [{"input": {"action": {"type": "select_lineup", "roster": [m["species"] for m in roster]}}}]},
        }
        call = battle_action(state)
        self.assertEqual(call["session_id"], "game-1")
        self.assertEqual(call["state_version"], 4)
        self.assertEqual(call["action"]["type"], "select_lineup")
        self.assertIn("garchomp", call["action"]["bring"])

    def test_preview_brings_one_support_and_both_attacker_styles(self):
        from battle_agent import _preview_style

        def card(species, types, moves, **stats):
            built = mon(species, types, **stats)
            built["moves"] = moves
            return built

        support_a = card("whimsicott", ["grass", "fairy"], ["Tailwind", "Moonblast"], spa=77, hp=60, **{"def": 75, "spd": 75})
        support_b = card("amoonguss", ["grass", "poison"], ["Spore", "Pollen Puff"], spa=85, hp=114, **{"def": 70, "spd": 80})
        frail_a = card("fluttermane", ["ghost", "fairy"], ["Moonblast", "Shadow Ball"], spa=165, hp=55, **{"def": 55, "spd": 55})
        frail_b = card("chienpao", ["dark", "ice"], ["Icicle Crash", "Sucker Punch"], atk=120, hp=80, **{"def": 80, "spd": 63})
        tank_a = card("dondozo", ["water"], ["Wave Crash", "Liquidation"], atk=100, hp=150, **{"def": 115, "spd": 65})
        tank_b = card("snorlax", ["normal"], ["Body Slam", "Earthquake"], atk=110, hp=160, **{"def": 65, "spd": 110})
        roster = [support_a, support_b, frail_a, frail_b, tank_a, tank_b]
        self.assertEqual(_preview_style(support_a), "support")
        self.assertEqual(_preview_style(support_b), "support")
        self.assertEqual(_preview_style(frail_a), "heavy")
        self.assertEqual(_preview_style(tank_a), "steady")
        action = choose_lineup(
            {"your_roster": roster, "opponent_roster": [mon("incineroar", ["fire", "dark"])]},
            {"roster": [entry["species"] for entry in roster]},
        )
        brought = [next(entry for entry in roster if entry["species"] == name) for name in action["bring"]]
        styles = [_preview_style(entry) for entry in brought]
        self.assertEqual(styles.count("support"), 1)
        self.assertGreaterEqual(styles.count("heavy"), 1)
        self.assertGreaterEqual(styles.count("steady"), 1)
        self.assertLessEqual(abs(styles.count("heavy") - styles.count("steady")), 1)

    def test_archaludon_brings_a_special_attacker(self):
        from battle_agent import _is_archaludon_answer

        def card(species, types, moves, **stats):
            built = mon(species, types, **stats)
            built["moves"] = moves
            return built

        chi_yu = card("Chi-Yu", ["dark", "fire"], ["Overheat", "Heat Wave", "Dark Pulse"], spa=135, hp=55, spe=100, **{"def": 80, "spd": 120})
        chi_yu["ability"] = "Beads of Ruin"
        chi_yu["item"] = "Choice Specs"
        garchomp = card("Garchomp", ["dragon", "ground"], ["Earthquake", "Dragon Claw"], atk=130, hp=108, **{"def": 95, "spd": 85})
        support = card("Whimsicott", ["grass", "fairy"], ["Tailwind", "Encore"], spa=77, hp=60, **{"def": 75, "spd": 75})
        tank_a = card("Dondozo", ["water"], ["Wave Crash"], atk=100, hp=150, **{"def": 115, "spd": 65})
        tank_b = card("Snorlax", ["normal"], ["Body Slam"], atk=110, hp=160, **{"def": 65, "spd": 110})
        other = card("Incineroar", ["fire", "dark"], ["Flare Blitz", "Knock Off"], atk=115, hp=95, **{"def": 90, "spd": 90})
        self.assertTrue(_is_archaludon_answer(chi_yu))
        self.assertFalse(_is_archaludon_answer(garchomp))
        roster = [chi_yu, garchomp, support, tank_a, tank_b, other]
        action = choose_lineup(
            {"your_roster": roster, "opponent_roster": [mon("Archaludon", ["steel", "dragon"])]},
            {"roster": [entry["species"] for entry in roster]},
        )
        self.assertIn("Chi-Yu", action["bring"])
        self.assertEqual(len(action["bring"]), 4)

    def test_archaludon_without_an_answer_still_brings_four(self):
        roster = [
            mon("Garchomp", ["dragon", "ground"], atk=130),
            mon("Incineroar", ["fire", "dark"], atk=115),
            mon("Rillaboom", ["grass"], atk=125),
            mon("Amoonguss", ["grass", "poison"], hp=114),
            mon("Snorlax", ["normal"], hp=160),
            mon("Dondozo", ["water"], hp=150),
        ]
        for entry, moves in zip(roster, [
            ["Earthquake"], ["Flare Blitz"], ["Wood Hammer"], ["Pollen Puff"], ["Body Slam"], ["Wave Crash"],
        ]):
            entry["moves"] = moves
        action = choose_lineup(
            {"your_roster": roster, "opponent_roster": [{"species": "Archaludon"}]},
            {"roster": [entry["species"] for entry in roster]},
        )
        self.assertEqual(len(action["bring"]), 4)
        self.assertEqual(len(action["leads"]), 2)

    def test_draft_with_no_cards_returns_nothing(self):
        self.assertIsNone(battle_action({"phase": "draft", "legal_actions": {"actions": [{"input": {}}]}}))


class DoublesTests(unittest.TestCase):
    def test_the_last_pokemon_does_not_use_an_ally_move(self):
        actor = mon("cresselia", ["psychic"], spa=75, spe=85)
        foe = mon("incineroar", ["fire", "dark"], spd=90, spe=60)
        observation = {
            "turn": 6,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "helpinghand", "targets": [-1]},
                    {"type": "move", "move_id": "followme", "targets": [0]},
                    {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "moonblast")

        partner = mon("incineroar", ["dark", "fire"], atk=115)
        fairy = mon("fluttermane", ["ghost", "fairy"], spd=135)
        observation["active_pokemon"] = [actor, partner]
        observation["opponent_active_pokemon"] = [fairy, {"fainted": True}]
        template["slots"][0]["options"] = [
            {"type": "move", "move_id": "helpinghand", "targets": [-1]},
            {"type": "move", "move_id": "outrage", "move_type": "dragon", "category": "physical", "base_power": 120, "targets": [1]},
        ]
        template["slots"][1] = {"slot": 1, "options": [
            {"type": "move", "move_id": "knockoff", "move_type": "dark", "category": "physical", "base_power": 65, "targets": [1]},
        ]}
        supported = choose_doubles_turn(observation, template)
        self.assertEqual(supported["slot_0"]["move_id"], "helpinghand")

    def test_picks_the_super_effective_move_and_not_the_ally(self):
        actor = mon("charizard", ["fire", "flying"], spa=109)
        partner = mon("blastoise", ["water"])
        foe = mon("ferrothorn", ["grass", "steel"], hp=74, spd=116)
        observation = {
            "turn": 4,
            "is_doubles": True,
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": [foe, mon("pelipper", ["water", "flying"])],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {
                    "slot": 0,
                    "options": [
                        {"type": "move", "move_id": "Ember", "move_type": "fire", "category": "special", "base_power": 40, "accuracy": 100, "targets": [-2, 1, 2]},
                        {"type": "move", "move_id": "Water Gun", "move_type": "water", "category": "special", "base_power": 40, "accuracy": 100, "targets": [1, 2]},
                    ],
                },
                {"slot": 1, "options": [{"type": "move", "move_id": "Protect", "targets": [0]}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"], {"type": "move", "move_id": "Ember", "target": 1})
        self.assertEqual(action["slot_1"]["type"], "move")
        self.assertEqual(action["slot_1"]["move_id"], "Protect")

    def test_two_knockouts_on_one_foe_cover_the_other(self):
        left = mon("rhydon", ["ground", "rock"], atk=180, spe=120, hp=160)
        right = mon("snorlax", ["normal"], atk=180, spe=110, hp=160)
        frail = mon("lickitung", ["normal"], hp=80, spd=40, spe=30)
        frail["base_stats"]["def"] = 40
        frail["current_hp"] = 30
        frail["max_hp"] = 180
        frail["moves"] = ["Protect", "Tackle"]
        bulky = mon("chansey", ["normal"], hp=250, spd=40, spe=30)
        bulky["base_stats"]["def"] = 40
        bulky["current_hp"] = 400
        bulky["max_hp"] = 400
        bulky["moves"] = ["Tackle"]
        observation = {
            "turn": 4,
            "_session_id": "coverage",
            "active_pokemon": [left, right],
            "opponent_active_pokemon": [frail, bulky],
        }
        strike = {
            "type": "move",
            "move_id": "bodyslam",
            "move_type": "normal",
            "category": "physical",
            "base_power": 85,
            "targets": [1, 2],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [strike]},
                {"slot": 1, "options": [dict(strike)]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual({action["slot_0"]["target"], action["slot_1"]["target"]}, {1, 2})

        ghost = mon("gengar", ["ghost", "poison"], hp=80, spe=30)
        ghost["base_stats"]["def"] = 40
        ghost["current_hp"] = 400
        ghost["max_hp"] = 400
        ghost["moves"] = ["Tackle"]
        observation["opponent_active_pokemon"] = [frail, ghost]
        observation["_session_id"] = "coverage-immune"
        piled = choose_doubles_turn(observation, template)
        self.assertEqual(piled["slot_0"]["target"], 1)
        self.assertEqual(piled["slot_1"]["target"], 1)

    def test_a_free_switch_does_not_pivot_to_the_other_bench_pokemon(self):
        use_squads(None)
        pelipper = mon("pelipper", ["water", "flying"], spa=90, spe=65, hp=60)
        pelipper["ability"] = "Drizzle"
        pelipper["moves"] = ["Hurricane", "Weather Ball", "Tailwind", "Protect"]
        arch = mon("archaludon", ["steel", "dragon"], spa=140, spe=86, hp=90)
        arch["moves"] = ["Electro Shot", "Flash Cannon", "Draco Meteor", "Protect"]
        basc = mon("basculegion", ["water", "ghost"], atk=150, spe=78, hp=120)
        basc["moves"] = ["Wave Crash", "Last Respects", "Aqua Jet", "Protect"]
        partner = mon("amoonguss", ["grass", "poison"], spa=85, spe=30, hp=114)
        partner["moves"] = ["Spore", "Pollen Puff", "Protect"]
        foe = mon("rillaboom", ["grass"], atk=130, spe=85, hp=100)
        foe["moves"] = ["Wood Hammer", "Grassy Glide"]
        foe["current_hp"] = 160
        foe["max_hp"] = 200
        foe2 = mon("incineroar", ["fire", "dark"], atk=120, spe=70, hp=95)
        foe2["moves"] = ["Flare Blitz", "Fake Out"]
        team = [pelipper, arch, basc, partner]
        brought = choose_doubles_turn({
            "turn": 4,
            "_session_id": "no-pivot",
            "active_pokemon": [{"species": "tornadus", "fainted": True}, partner],
            "opponent_active_pokemon": [foe, foe2],
            "team": team,
            "your_roster": team,
        }, {
            "slots": [
                {"slot": 0, "options": [
                    {"type": "switch", "species": "pelipper"},
                    {"type": "switch", "species": "archaludon"},
                    {"type": "switch", "species": "basculegion"},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "spore", "targets": [1]},
                    {"type": "move", "move_id": "pollenpuff", "move_type": "bug", "category": "special", "base_power": 90, "targets": [1, 2]},
                    {"type": "switch", "species": "pelipper"},
                    {"type": "switch", "species": "archaludon"},
                    {"type": "switch", "species": "basculegion"},
                ]},
            ],
        })
        self.assertEqual(brought["slot_0"], {"type": "switch", "species": "pelipper"})
        self.assertEqual(brought["slot_1"]["type"], "move")
        nxt = choose_doubles_turn({
            "turn": 5,
            "_session_id": "no-pivot",
            "active_pokemon": [pelipper, partner],
            "opponent_active_pokemon": [foe, foe2],
            "team": team,
            "your_roster": team,
        }, {
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "hurricane", "move_type": "flying", "category": "special", "base_power": 110, "targets": [1, 2]},
                    {"type": "move", "move_id": "protect", "targets": [0]},
                    {"type": "switch", "species": "archaludon"},
                    {"type": "switch", "species": "basculegion"},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "spore", "targets": [1]},
                    {"type": "move", "move_id": "pollenpuff", "move_type": "bug", "category": "special", "base_power": 90, "targets": [1, 2]},
                    {"type": "switch", "species": "archaludon"},
                    {"type": "switch", "species": "basculegion"},
                ]},
            ],
        }, commit=False)
        self.assertNotEqual(nxt["slot_0"]["type"], "switch")

    def test_immune_move_loses_to_a_move_that_hits(self):
        actor = mon("pikachu", ["electric"], spa=90)
        ground = mon("garchomp", ["dragon", "ground"], spd=80)
        observation = {
            "turn": 3,
            "active_pokemon": [actor, mon("blastoise", ["water"])],
            "opponent_active_pokemon": [ground, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {
                    "slot": 0,
                    "options": [
                        {"type": "move", "move_id": "thunderbolt", "move_type": "electric", "category": "special", "base_power": 90, "targets": [1]},
                        {"type": "move", "move_id": "grassknot", "move_type": "grass", "category": "special", "base_power": 80, "targets": [1]},
                    ],
                },
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "grassknot")
        self.assertEqual(action["slot_1"], {"type": "pass"})

    def test_fake_out_is_used_on_turn_one(self):
        actor = mon("incineroar", ["fire", "dark"], atk=120, spe=60)
        foe = mon("rillaboom", ["grass"], hp=100, spe=110)
        foe["current_hp"] = 280
        foe["max_hp"] = 280
        observation = {
            "turn": 1,
            "active_pokemon": [actor, mon("amoonguss", ["grass", "poison"], spe=30)],
            "opponent_active_pokemon": [foe, mon("pelipper", ["water", "flying"], spe=65)],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {
                    "slot": 0,
                    "options": [
                        {"type": "move", "move_id": "fakeout", "move_type": "normal", "category": "physical", "base_power": 40, "priority": 3, "targets": [1, 2]},
                        {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1, 2]},
                    ],
                },
                {
                    "slot": 1,
                    "options": [
                        {"type": "move", "move_id": "spore", "category": "status", "targets": [1, 2]},
                    ],
                },
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "fakeout")
        self.assertIn(action["slot_0"]["target"], (1, 2))

    def test_iron_hands_fake_out_turn_one_uses_the_move_catalog(self):
        hands = mon("ironhands", ["fighting", "electric"], atk=140, spd=70, spe=50)
        hands["ability"] = "Quark Drive"
        hands["item"] = "Assault Vest"
        rillaboom = mon("rillaboom", ["grass"], atk=125, spe=85)
        rillaboom["moves"] = ["Wood Hammer"]
        mane = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        mane["moves"] = ["Moonblast"]
        observation = {
            "turn": 1,
            "active_pokemon": [hands, mon("incineroar", ["fire", "dark"], spe=60)],
            "opponent_active_pokemon": [mane, rillaboom],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "fakeout", "targets": [1, 2]},
                    {"type": "move", "move_id": "closecombat", "move_type": "fighting", "category": "physical", "base_power": 120, "targets": [1, 2]},
                    {"type": "move", "move_id": "wildcharge", "move_type": "electric", "category": "physical", "base_power": 90, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"], {"type": "move", "move_id": "fakeout", "target": 2})
        observation["field"] = {"terrain": "Psychic Terrain"}
        blocked = choose_doubles_turn(observation, template)
        self.assertNotEqual(blocked["slot_0"]["move_id"], "fakeout")

    def test_fake_out_aims_at_the_attack_it_flinches(self):
        from battle_agent import _fake_out_prevented

        use_dataset({
            "moves": {
                "tackle": _move("Tackle", "tackle", "normal", "physical", 40),
                "moonblast": _move("Moonblast", "moonblast", "fairy", "special", 95),
            },
            "species": {},
        })
        try:
            actor = mon("incineroar", ["fire", "dark"], atk=160, spd=90, spe=60)
            partner = mon("amoonguss", ["grass", "poison"], hp=114, spd=80, spe=30)
            frail = mon("whimsicott", ["grass", "fairy"], atk=40, spe=40)
            frail["base_stats"]["def"] = 40
            frail["current_hp"] = 50
            frail["max_hp"] = 50
            frail["moves"] = ["Tackle"]
            threat = mon("ironvaliant", ["fairy", "fighting"], spa=200, spe=80)
            threat["base_stats"]["def"] = 140
            threat["current_hp"] = 400
            threat["max_hp"] = 400
            threat["moves"] = ["Moonblast"]
            observation = {
                "turn": 1,
                "active_pokemon": [actor, partner],
                "opponent_active_pokemon": [frail, threat],
            }
            stopped = _fake_out_prevented(actor, threat, 3, observation)
            ignored = _fake_out_prevented(actor, frail, 3, observation)
            self.assertGreater(stopped, ignored + 50)
            template = {
                "type": "doubles_turn",
                "slots": [
                    {"slot": 0, "options": [
                        {"type": "move", "move_id": "fakeout", "move_type": "normal", "category": "physical", "base_power": 40, "priority": 3, "targets": [1, 2]},
                        {"type": "move", "move_id": "closecombat", "move_type": "fighting", "category": "physical", "base_power": 120, "targets": [1, 2]},
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }
            action = choose_doubles_turn(observation, template)
            self.assertEqual(action["slot_0"], {"type": "move", "move_id": "fakeout", "target": 2})

            # Inner Focus cannot flinch, so the aim bonus moves to the foe that can.
            threat["ability"] = "Inner Focus"
            shielded = choose_doubles_turn(observation, template)
            self.assertEqual(shielded["slot_0"], {"type": "move", "move_id": "fakeout", "target": 1})
        finally:
            use_dataset(None)

    def test_one_reserve_sends_one_switch_and_one_pass(self):
        observation = {
            "turn": 6,
            "force_switch": [True, True],
            "active_pokemon": [{"species": "a", "fainted": True}, {"species": "b", "fainted": True}],
            "opponent_active_pokemon": [mon("landorus", ["ground", "flying"]), mon("urshifu", ["fighting", "water"])],
            "team": [mon("pikachu", ["electric"])],
        }
        switch = {"type": "switch", "species": "pikachu"}
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [switch, {"type": "pass"}, {"type": "move", "move_id": "tackle", "base_power": 40, "targets": [1]}]},
                {"slot": 1, "options": [dict(switch), {"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        kinds = {action["slot_0"]["type"], action["slot_1"]["type"]}
        self.assertEqual(kinds, {"switch", "pass"})
        switched = action["slot_0"] if action["slot_0"]["type"] == "switch" else action["slot_1"]
        self.assertEqual(switched["species"], "pikachu")

    def test_earthquake_is_not_used_into_a_grounded_partner(self):
        actor = mon("garchomp", ["dragon", "ground"], atk=130)
        partner = mon("incineroar", ["fire", "dark"], hp=95)
        observation = {
            "turn": 2,
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": [mon("rillaboom", ["grass"], hp=100), mon("amoonguss", ["grass", "poison"])],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {
                    "slot": 0,
                    "options": [
                        {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [0]},
                        {"type": "move", "move_id": "rockslide", "move_type": "rock", "category": "physical", "base_power": 75, "targets": [0]},
                    ],
                },
                {"slot": 1, "options": [{"type": "move", "move_id": "fakeout", "move_type": "normal", "category": "physical", "base_power": 40, "priority": 3, "targets": [1]}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "rockslide")

    def test_earthquake_is_skipped_when_the_partner_takes_a_chunk(self):
        actor = mon("garchomp", ["dragon", "ground"], atk=130)
        partner = mon("incineroar", ["fire", "dark"], hp=95)
        bulky = mon("snorlax", ["normal"], hp=160)
        bulky["base_stats"]["def"] = 110
        bulky["current_hp"] = 400
        bulky["max_hp"] = 400
        other = mon("blissey", ["normal"], hp=255)
        other["base_stats"]["def"] = 80
        other["current_hp"] = 400
        other["max_hp"] = 400
        observation = {
            "turn": 3,
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": [bulky, other],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [1, 2]},
                    {"type": "move", "move_id": "dragonclaw", "move_type": "dragon", "category": "physical", "base_power": 80, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [{"type": "move", "move_id": "snarl", "move_type": "dark", "category": "special", "base_power": 55, "targets": [1]}]},
            ],
        }
        self.assertEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "dragonclaw")

        steels = mon("heatran", ["fire", "steel"], hp=91)
        steels["base_stats"]["def"] = 106
        observation["opponent_active_pokemon"] = [steels, dict(steels)]
        flying = mon("pelipper", ["water", "flying"])
        observation["active_pokemon"] = [actor, flying]
        self.assertEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "earthquake")

        tank = mon("blissey", ["normal"], hp=255)
        tank["base_stats"]["def"] = 200
        tank["current_hp"] = 700
        tank["max_hp"] = 700
        observation["active_pokemon"] = [actor, tank]
        self.assertEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "earthquake")

    def test_ting_lu_does_not_earthquake_beside_incineroar_into_tornadus(self):
        ting = mon("tinglu", ["dark", "ground"], hp=155, atk=110, spe=45)
        partner = mon("incineroar", ["fire", "dark"], hp=95)
        tornadus = mon("tornadus", ["flying"], hp=79, spe=111)
        basculegion = mon("basculegion", ["water", "ghost"], hp=120, spe=78)
        basculegion["base_stats"]["def"] = 65
        basculegion["current_hp"] = 40
        basculegion["max_hp"] = 200
        observation = {
            "turn": 5,
            "active_pokemon": [ting, partner],
            "opponent_active_pokemon": [tornadus, basculegion],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [1, 2]},
                    {"type": "move", "move_id": "ruination", "move_type": "dark", "category": "special", "base_power": 0, "targets": [1, 2]},
                    {"type": "move", "move_id": "protect", "targets": [0]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "fakeout", "move_type": "normal", "category": "physical", "base_power": 40, "priority": 3, "targets": [1, 2]},
                ]},
            ],
        }
        self.assertNotEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "earthquake")

    def test_protect_is_not_repeated_into_a_bad_trade(self):
        actor = mon("incineroar", ["fire", "dark"], hp=95, spd=90)
        actor["current_hp"] = 50
        actor["max_hp"] = 200
        foe = mon("fluttermane", ["ghost", "fairy"], spa=165)
        observation = {
            "turn": 6,
            "_protected_slots": [True, False],
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "protect", "move_type": "normal", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "flareblitz")

    def test_a_slow_attack_is_discounted_when_faster_foes_ko_first(self):
        from battle_agent import _faint_chance_before_move, _hit_fraction

        use_dataset({
            "moves": {
                "moonblast": {
                    "name": "Moonblast",
                    "id": "moonblast",
                    "type": "fairy",
                    "category": "special",
                    "base_power": 95,
                    "priority": 0,
                    "accuracy": 1,
                }
            },
            "species": {},
        })
        try:
            actor = mon("garchomp", ["dragon", "ground"], atk=160, spd=50, spe=80)
            partner = mon("incineroar", ["fire", "dark"], spe=40)
            frail = mon("ironvaliant", ["fairy", "fighting"], spa=220, spe=160)
            frail["base_stats"]["def"] = 70
            frail["current_hp"] = 60
            frail["max_hp"] = 60
            frail["moves"] = ["Moonblast"]
            other = mon("whimsicott", ["grass", "fairy"], spa=220, spe=140)
            other["moves"] = ["Moonblast"]
            observation = {
                "turn": 4,
                "active_pokemon": [actor, partner],
                "opponent_active_pokemon": [frail, other],
            }
            for foe in (frail, other):
                self.assertGreaterEqual(
                    _hit_fraction(foe, actor, "fairy", "special", 95, 1, observation, None, move_id="moonblast"),
                    1.0,
                )
            # Each foe picks one of the two live Pokémon. Both Moonblasts KO,
            # so Garchomp faints unless both of them aim at the partner.
            self.assertAlmostEqual(_faint_chance_before_move(actor, 0, [frail, other], observation), 0.75)
            alone = dict(observation)
            alone["active_pokemon"] = [actor, {"fainted": True}]
            self.assertAlmostEqual(_faint_chance_before_move(actor, 0, [frail, other], alone), 1.0)
            # Extreme Speed's priority goes before either Moonblast.
            self.assertAlmostEqual(_faint_chance_before_move(actor, 2, [frail, other], observation), 0.0)

            attack = {
                "type": "move",
                "move_id": "ironhead",
                "move_type": "steel",
                "category": "physical",
                "base_power": 80,
                "targets": [1],
            }
            template = {
                "type": "doubles_turn",
                "slots": [
                    {"slot": 0, "options": [
                        attack,
                        {"type": "move", "move_id": "protect", "move_type": "normal", "category": "status", "base_power": 0, "targets": [0]},
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }
            slow = choose_doubles_turn(observation, template)
            self.assertEqual(slow["slot_0"]["move_id"], "protect")

            actor["base_stats"]["spe"] = 250
            fast = choose_doubles_turn(observation, template)
            self.assertEqual(fast["slot_0"]["move_id"], "ironhead")

            actor["base_stats"]["spe"] = 80
            template["slots"][0]["options"] = [
                attack,
                {"type": "move", "move_id": "extremespeed", "move_type": "normal", "category": "physical", "base_power": 80, "priority": 2, "targets": [1]},
                {"type": "move", "move_id": "protect", "move_type": "normal", "category": "status", "base_power": 0, "targets": [0]},
            ]
            priority = choose_doubles_turn(observation, template)
            self.assertEqual(priority["slot_0"]["move_id"], "extremespeed")
        finally:
            use_dataset(None)

    def test_aqua_jet_lands_when_a_normal_attack_would_not(self):
        use_dataset({
            "moves": {"moonblast": _move("Moonblast", "moonblast", "fairy", "special", 95)},
            "species": {},
        })
        try:
            actor = mon("urshifu", ["fighting", "water"], atk=130, spe=97)
            partner = mon("incineroar", ["fire", "dark"], spe=60)
            foe = mon("ironvaliant", ["fairy", "fighting"], spa=200, spe=160)
            foe["base_stats"]["def"] = 90
            foe["current_hp"] = 45
            foe["max_hp"] = 250
            foe["moves"] = ["Moonblast"]
            observation = {
                "turn": 4,
                "active_pokemon": [actor, partner],
                "opponent_active_pokemon": [foe, {"fainted": True}],
            }
            template = {
                "type": "doubles_turn",
                "slots": [
                    {"slot": 0, "options": [
                        {"type": "move", "move_id": "closecombat", "move_type": "fighting", "category": "physical", "base_power": 120, "targets": [1]},
                        {"type": "move", "move_id": "aquajet", "move_type": "water", "category": "physical", "base_power": 40, "priority": 1, "targets": [1]},
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }
            doomed = choose_doubles_turn(observation, template)
            self.assertEqual(doomed["slot_0"]["move_id"], "aquajet")

            foe["base_stats"]["spe"] = 40
            safe = choose_doubles_turn(observation, template)
            self.assertEqual(safe["slot_0"]["move_id"], "closecombat")
        finally:
            use_dataset(None)

    def test_urshifu_hits_through_protect(self):
        use_dataset({
            "moves": {
                "surgingstrikes": _move("Surging Strikes", "surgingstrikes", "water", "physical", 25),
                "tackle": _move("Tackle", "tackle", "normal", "physical", 40),
                "earthquake": _move("Earthquake", "earthquake", "ground", "physical", 100),
            },
            "species": {},
        })
        try:
            actor = mon("urshifurapidstrike", ["fighting", "water"], atk=180, spe=97)
            actor["ability"] = "Unseen Fist"
            actor["moves"] = ["Surging Strikes"]
            fragile = mon("incineroar", ["fire", "dark"], spe=40)
            fragile["base_stats"]["def"] = 80
            fragile["current_hp"] = 160
            fragile["max_hp"] = 160
            fragile["moves"] = ["Protect", "Tackle"]
            bulky = mon("snorlax", ["normal"], spe=30)
            bulky["base_stats"]["def"] = 100
            bulky["current_hp"] = 300
            bulky["max_hp"] = 300
            bulky["moves"] = ["Protect", "Tackle"]
            observation = {
                "turn": 1,
                "_session_id": "urshifu-protect",
                "active_pokemon": [actor, {"fainted": True}],
                "opponent_active_pokemon": [fragile, bulky],
            }
            template = {
                "type": "doubles_turn",
                "slots": [
                    {"slot": 0, "options": [
                        {"type": "move", "move_id": "surgingstrikes", "move_type": "water", "category": "physical", "base_power": 25, "targets": [1, 2]},
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }
            action = choose_doubles_turn(observation, template)
            self.assertEqual(action["slot_0"], {"type": "move", "move_id": "surgingstrikes", "target": 1})

            victim = mon("garchomp", ["dragon", "ground"], atk=130, spe=40)
            victim["current_hp"] = 40
            victim["max_hp"] = 200
            striker = mon("urshifurapidstrike", ["fighting", "water"], atk=180, spe=120)
            striker["ability"] = "Unseen Fist"
            striker["moves"] = ["Surging Strikes"]
            striker["current_hp"] = 200
            striker["max_hp"] = 200
            facing = {
                "turn": 3,
                "active_pokemon": [victim, {"fainted": True}],
                "opponent_active_pokemon": [striker, {"fainted": True}],
            }
            stay = {
                "type": "doubles_turn",
                "slots": [
                    {"slot": 0, "options": [
                        {"type": "move", "move_id": "protect", "targets": [0]},
                        {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [1]},
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }
            answered = choose_doubles_turn(facing, stay)
            self.assertEqual(answered["slot_0"]["move_id"], "earthquake")
        finally:
            use_dataset(None)

    def test_prankster_tailwind_goes_up_on_turn_one(self):
        actor = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        actor["ability"] = "Prankster"
        partner = mon("garchomp", ["dragon", "ground"], spe=102)
        observation = {
            "turn": 1,
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": [
                mon("fluttermane", ["ghost", "fairy"], spe=135),
                mon("regieleki", ["electric"], spe=200),
            ],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1, 2]},
                    {"type": "move", "move_id": "encore", "move_type": "normal", "category": "status", "base_power": 0, "targets": [1, 2]},
                    {"type": "move", "move_id": "protect", "move_type": "normal", "category": "status", "base_power": 0, "targets": [0]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [0]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "tailwind")

        slow = mon("pelipper", ["water", "flying"], spa=90, spd=50, spe=40)
        slow["current_hp"] = 80
        slow["max_hp"] = 80
        threat = mon("fluttermane", ["ghost", "fairy"], spa=220, spe=135)
        threat["moves"] = ["Moonblast"]
        doomed = {
            "turn": 4,
            "active_pokemon": [slow, {"fainted": True}],
            "opponent_active_pokemon": [threat, {"fainted": True}],
        }
        doomed_template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "hurricane", "move_type": "flying", "category": "special", "base_power": 110, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        self.assertEqual(choose_doubles_turn(doomed, doomed_template)["slot_0"]["move_id"], "hurricane")

        observation["turn"] = 6
        observation["side_conditions"] = ["tailwind"]
        later = choose_doubles_turn(observation, template)
        self.assertNotEqual(later["slot_0"]["move_id"], "tailwind")

    def test_tailwind_is_skipped_when_every_attacker_already_outspeeds(self):
        actor = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        actor["ability"] = "Prankster"
        actor["moves"] = ["Moonblast", "Tailwind"]
        partner = mon("garchomp", ["dragon", "ground"], atk=130, spe=102)
        partner["moves"] = ["Earthquake"]
        slow_foes = [
            mon("incineroar", ["fire", "dark"], atk=115, spe=60),
            mon("rillaboom", ["grass"], atk=125, spe=85),
        ]
        for foe in slow_foes:
            foe["moves"] = ["Fake Out"] if foe["species"] == "incineroar" else ["Wood Hammer"]
        observation = {
            "turn": 1,
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": slow_foes,
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [0]},
                ]},
            ],
        }
        self.assertNotEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "tailwind")

        # A slower attacker still on the bench does not outspeed, so Tailwind stays.
        bench = mon("ursaluna", ["ground", "normal"], atk=230, spe=50)
        bench["moves"] = ["Earthquake"]
        observation["your_roster"] = [actor, partner, bench]
        self.assertEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "tailwind")

    def test_only_one_prankster_sets_tailwind(self):
        whim = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        whim["ability"] = "Prankster"
        torn = mon("tornadus", ["flying"], spa=125, spe=111)
        torn["ability"] = "Prankster"
        observation = {
            "turn": 1,
            "active_pokemon": [whim, torn],
            "opponent_active_pokemon": [
                mon("fluttermane", ["ghost", "fairy"], spe=135),
                mon("regieleki", ["electric"], spe=200),
            ],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "bleakwindstorm", "move_type": "flying", "category": "special", "base_power": 100, "targets": [1]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        clicked = [action["slot_0"]["move_id"], action["slot_1"]["move_id"]]
        self.assertEqual(clicked.count("tailwind"), 1)

    def test_protects_next_to_tailwind_when_the_hit_is_heavy(self):
        whim = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        whim["ability"] = "Prankster"
        garchomp = mon("garchomp", ["dragon", "ground"], atk=130, spd=70, spe=80)
        garchomp["current_hp"] = 180
        garchomp["max_hp"] = 180
        threat = mon("fluttermane", ["ghost", "fairy"], spa=180, spe=140)
        threat["moves"] = ["Moonblast"]
        observation = {
            "turn": 2,
            "active_pokemon": [whim, garchomp],
            "opponent_active_pokemon": [threat, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "protect", "move_type": "normal", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [1]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "tailwind")
        self.assertEqual(action["slot_1"]["move_id"], "protect")

    def test_turn_one_tailwind_attacks_when_the_hit_is_better_than_protect(self):
        whim = mon("whimsicott", ["grass", "fairy"], spa=135, spe=116)
        whim["ability"] = "Prankster"
        garchomp = mon("garchomp", ["dragon", "ground"], atk=182, spe=102)
        garchomp["moves"] = ["Earthquake", "Protect"]
        garchomp["current_hp"] = 180
        garchomp["max_hp"] = 180
        frail = mon("regieleki", ["electric"], hp=50, spe=200, **{"def": 40, "atk": 50})
        frail["moves"] = ["Thunderbolt"]
        frail["current_hp"] = 60
        frail["max_hp"] = 120
        chip = mon("fluttermane", ["ghost", "fairy"], hp=60, spe=160, spa=80, spd=50)
        chip["moves"] = ["Moonblast"]
        chip["current_hp"] = 140
        chip["max_hp"] = 140
        observation = {
            "turn": 1,
            "active_pokemon": [whim, garchomp],
            "opponent_active_pokemon": [chip, frail],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "protect", "move_type": "normal", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [0]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_1"]["move_id"], "earthquake")

    def test_armor_tail_blocks_fake_out(self):
        actor = mon("incineroar", ["fire", "dark"], atk=115)
        foe = mon("farigiraf", ["normal", "psychic"], hp=120)
        foe["ability"] = "Armor Tail"
        foe["current_hp"] = 300
        foe["max_hp"] = 300
        observation = {
            "turn": 1,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "fakeout", "move_type": "normal", "category": "physical", "base_power": 40, "priority": 3, "targets": [1]},
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "flareblitz")

    def test_thunder_wave_is_not_aimed_at_the_partner(self):
        actor = mon("grimmsnarl", ["dark", "fairy"], atk=120, spe=60)
        actor["ability"] = "Prankster"
        partner = mon("indeedeef", ["psychic", "normal"], spe=85)
        grounded = mon("garchomp", ["dragon", "ground"], spe=102)
        other = mon("rillaboom", ["grass"], spe=85)
        observation = {
            "turn": 3,
            "field": {"terrain": "psychicterrain"},
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": [grounded, other],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "thunderwave", "move_type": "electric", "category": "status", "base_power": 0, "targets": [-2, -1, 1, 2]},
                    {"type": "move", "move_id": "spiritbreak", "move_type": "fairy", "category": "physical", "base_power": 75, "targets": [-2, -1, 1, 2]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "spiritbreak")
        self.assertIn(action["slot_0"]["target"], (1, 2))

        observation.pop("field")
        aimed = choose_doubles_turn(observation, template)
        self.assertGreater(aimed["slot_0"]["target"], 0)

    def test_a_knockout_avoids_a_foe_that_would_protect(self):
        use_dataset({
            "moves": {
                "earthquake": _move("Earthquake", "earthquake", "ground", "physical", 100),
                "tackle": _move("Tackle", "tackle", "normal", "physical", 40),
            },
            "species": {},
        })
        try:
            actor = mon("garchomp", ["dragon", "ground"], atk=180, spe=150)
            actor["moves"] = ["Earthquake"]
            fragile = mon("incineroar", ["fire", "dark"], spe=40)
            fragile["base_stats"]["def"] = 80
            fragile["current_hp"] = 160
            fragile["max_hp"] = 160
            fragile["moves"] = ["Protect", "Tackle"]
            bulky = mon("snorlax", ["normal"], spe=30)
            bulky["base_stats"]["def"] = 100
            bulky["current_hp"] = 300
            bulky["max_hp"] = 300
            bulky["moves"] = ["Protect", "Tackle"]
            observation = {
                "turn": 1,
                "_session_id": "protect-good",
                "active_pokemon": [actor, {"fainted": True}],
                "opponent_active_pokemon": [fragile, bulky],
            }
            template = {
                "type": "doubles_turn",
                "slots": [
                    {"slot": 0, "options": [
                        {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [1, 2]},
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }
            good = choose_doubles_turn(observation, template)
            self.assertEqual(good["slot_0"], {"type": "move", "move_id": "earthquake", "target": 2})

            opened = choose_doubles_turn(observation, template)
            self.assertEqual(opened["slot_0"]["target"], 2)
            fainted = dict(observation)
            fainted["turn"] = 2
            fainted["opponent_team"] = [{"species": "incineroar", "fainted": True}]
            revealed = choose_doubles_turn(fainted, template)
            self.assertEqual(revealed["slot_0"], {"type": "move", "move_id": "earthquake", "target": 1})
        finally:
            use_dataset(None)

    def test_damage_prefers_the_foe_that_hits_harder(self):
        from battle_agent import _offense_potential

        use_dataset({
            "moves": {
                "dracometeor": _move("Draco Meteor", "dracometeor", "dragon", "special", 130),
                "flashcannon": _move("Flash Cannon", "flashcannon", "steel", "special", 80),
                "bodypress": _move("Body Press", "bodypress", "fighting", "physical", 80),
                "hurricane": _move("Hurricane", "hurricane", "flying", "special", 110),
                "weatherball": _move("Weather Ball", "weatherball", "normal", "special", 50),
            },
            "species": {},
        })
        try:
            attacker = mon("garchomp", ["dragon", "ground"], atk=130)
            support = mon("pelipper", ["water", "flying"], spa=85, hp=60)
            support["moves"] = ["Hurricane", "Weather Ball"]
            threat = mon("archaludon", ["steel", "dragon"], spa=125, hp=90)
            threat["moves"] = ["Draco Meteor", "Flash Cannon", "Body Press"]
            for foe in (support, threat):
                foe["current_hp"] = 250
                foe["max_hp"] = 250
                foe["base_stats"]["def"] = 100
                foe["base_stats"]["spd"] = 100
            self.assertGreater(_offense_potential(threat), _offense_potential(support) * 1.2)
            observation = {
                "turn": 4,
                "active_pokemon": [attacker, {"fainted": True}],
                "opponent_active_pokemon": [support, threat],
            }
            template = {
                "type": "doubles_turn",
                "slots": [
                    {"slot": 0, "options": [
                        {"type": "move", "move_id": "dragonclaw", "move_type": "dragon", "category": "physical", "base_power": 80, "targets": [1, 2]},
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }
            action = choose_doubles_turn(observation, template)
            self.assertEqual(action["slot_0"], {"type": "move", "move_id": "dragonclaw", "target": 2})
        finally:
            use_dataset(None)

    def test_psychic_terrain_blocks_priority_into_grounded_targets(self):
        from battle_agent import _incoming_fraction, _priority_blocked

        actor = mon("incineroar", ["fire", "dark"], atk=115, spe=60)
        grounded = mon("rillaboom", ["grass"], hp=100, spe=50)
        grounded["current_hp"] = 280
        grounded["max_hp"] = 280
        flying = mon("pelipper", ["water", "flying"], spe=65)
        flying["current_hp"] = 280
        flying["max_hp"] = 280
        terrain = {"turn": 1, "field": {"terrain": "Psychic Terrain"}}
        fake = {"move_id": "fakeout", "base_power": 40, "priority": 3}
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "fakeout", "move_type": "normal", "category": "physical", "base_power": 40, "priority": 3, "targets": [1]},
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }

        def choose(foe, field):
            observation = {
                "turn": 1,
                "active_pokemon": [actor, {"fainted": True}],
                "opponent_active_pokemon": [foe, {"fainted": True}],
            }
            observation.update(field)
            return choose_doubles_turn(observation, template)["slot_0"]["move_id"]

        self.assertEqual(choose(grounded, terrain), "flareblitz")
        self.assertEqual(choose(flying, terrain), "fakeout")
        self.assertEqual(choose(grounded, {}), "fakeout")
        lifted = mon("rillaboom", ["grass"], hp=100, spe=50)
        lifted["ability"] = "Levitate"
        lifted["current_hp"] = 280
        lifted["max_hp"] = 280
        self.assertEqual(choose(lifted, terrain), "fakeout")
        balloon = mon("rillaboom", ["grass"], hp=100, spe=50)
        balloon["item"] = "Air Balloon"
        balloon["current_hp"] = 280
        balloon["max_hp"] = 280
        self.assertEqual(choose(balloon, terrain), "fakeout")

        self.assertTrue(_priority_blocked(fake, actor, 1, [grounded], terrain))
        self.assertFalse(_priority_blocked(fake, actor, 1, [flying], terrain))
        self.assertFalse(_priority_blocked(
            {"move_id": "protect", "base_power": 0, "priority": 4}, actor, 0, [grounded], terrain
        ))
        whim = mon("whimsicott", ["grass", "fairy"])
        whim["ability"] = "Prankster"
        self.assertTrue(_priority_blocked(
            {"move_id": "encore", "base_power": 0, "priority": 0}, whim, 1, [grounded], terrain
        ))
        self.assertFalse(_priority_blocked(
            {"move_id": "tailwind", "base_power": 0, "priority": 0}, whim, 0, [grounded], terrain
        ))

        use_dataset({
            "moves": {
                "fakeout": {
                    "name": "Fake Out",
                    "id": "fakeout",
                    "type": "normal",
                    "category": "physical",
                    "base_power": 40,
                    "priority": 3,
                    "accuracy": 1,
                }
            },
            "species": {},
        })
        try:
            hitter = mon("incineroar", ["fire", "dark"], atk=200, spe=40)
            hitter["moves"] = ["Fake Out"]
            self.assertGreater(_incoming_fraction(hitter, grounded, {"turn": 1}), 0)
            self.assertEqual(_incoming_fraction(hitter, grounded, terrain), 0)
            self.assertGreater(_incoming_fraction(hitter, flying, terrain), 0)
        finally:
            use_dataset(None)

    def test_supreme_overlord_and_ruination(self):
        from battle_agent import _hit_fraction, moves_for

        bear = mon("kingambit", ["dark", "steel"], atk=135)
        bear["ability"] = "Supreme Overlord"
        foe = mon("snorlax", ["normal"], hp=160)
        foe["current_hp"] = 400
        foe["max_hp"] = 400
        bare = _hit_fraction(bear, foe, "dark", "physical", 85, 1, {}, None, move_id="kowtowcleave")
        observation = {
            "active_pokemon": [bear, {"species": "garchomp", "fainted": True}],
            "team": [
                bear,
                {"species": "garchomp", "fainted": True},
                {"species": "incineroar", "fainted": True},
            ],
        }
        boosted = _hit_fraction(bear, foe, "dark", "physical", 85, 1, observation, None, move_id="kowtowcleave")
        self.assertGreater(boosted, bare * 1.15)
        self.assertLess(boosted, bare * 1.25)

        wall = mon("blissey", ["normal"], hp=255, spd=135)
        wall["current_hp"] = 400
        wall["max_hp"] = 400
        self.assertAlmostEqual(_hit_fraction(mon("tinglu", ["dark", "ground"], spa=85), wall, "dark", "special", 0, 1, {}, None, move_id="ruination"), 0.5)
        self.assertIn("ruination", {row["id"] for row in moves_for({"species": "Ting-Lu", "moves": ["Ruination"]})})

    def test_a_stat_drop_switches_to_a_fresh_attacker(self):
        foe = mon("snorlax", ["normal"], hp=160)
        foe["base_stats"]["def"] = 110
        foe["current_hp"] = 400
        foe["max_hp"] = 400
        actor = mon("garchomp", ["dragon", "ground"], atk=130)
        actor["moves"] = ["Earthquake"]
        actor["boosts"] = {"atk": "-1"}
        bench = mon("gabite", ["dragon", "ground"], atk=130)
        bench["moves"] = ["Earthquake"]
        observation = {
            "turn": 5,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
            "team": [bench],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [1]},
                    {"type": "switch", "species": "gabite"},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"], {"type": "switch", "species": "gabite"})

        actor["boosts"] = {}
        stayed = choose_doubles_turn(observation, template)
        self.assertEqual(stayed["slot_0"]["move_id"], "earthquake")

        actor["boosts"] = {"atk": 2}
        boosted = choose_doubles_turn(observation, template)
        self.assertEqual(boosted["slot_0"]["move_id"], "earthquake")

        actor["boosts"] = {"atk": "-1"}
        bench["moves"] = ["Protect"]
        weak = choose_doubles_turn(observation, template)
        self.assertEqual(weak["slot_0"]["move_id"], "earthquake")

    def test_the_only_check_is_saved_until_its_target_is_out(self):
        from battle_agent import _can_check

        use_dataset(None)
        hands = mon("ironhands", ["fighting", "electric"], atk=140, spd=70, spe=50)
        hands["moves"] = ["Close Combat"]
        hands["current_hp"] = 200
        hands["max_hp"] = 200
        pelipper = mon("pelipper", ["water", "flying"], spa=90, spe=65)
        pelipper["moves"] = ["Hurricane"]
        arch = mon("archaludon", ["steel", "dragon"], spa=100, spe=40)
        arch["base_stats"]["def"] = 130
        arch["base_stats"]["spd"] = 90
        arch["current_hp"] = 220
        arch["max_hp"] = 220
        arch["moves"] = ["Flash Cannon"]
        threat = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        threat["moves"] = ["Moonblast"]
        threat["current_hp"] = 150
        threat["max_hp"] = 150
        self.assertTrue(_can_check(hands, arch, {}))
        self.assertFalse(_can_check(pelipper, arch, {}))

        held = {
            "turn": 4,
            "_session_id": "checks-hold",
            "active_pokemon": [hands, {"fainted": True}],
            "team": [pelipper],
            "opponent_active_pokemon": [threat, {"fainted": True}],
            "opponent_team": [arch],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "closecombat", "move_type": "fighting", "category": "physical", "base_power": 120, "targets": [1]},
                    {"type": "switch", "species": "pelipper"},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(held, template)
        self.assertEqual(action["slot_0"], {"type": "switch", "species": "pelipper"})

        frail = mon("whimsicott", ["grass", "fairy"], spe=30)
        frail["base_stats"]["def"] = 50
        frail["current_hp"] = 80
        frail["max_hp"] = 80
        frail["moves"] = ["Energy Ball"]
        opened = {
            "turn": 5,
            "_session_id": "checks-hit",
            "active_pokemon": [hands, {"fainted": True}],
            "team": [pelipper],
            "opponent_active_pokemon": [frail, arch],
            "opponent_team": [frail, arch],
        }
        aimed = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "closecombat", "move_type": "fighting", "category": "physical", "base_power": 120, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        strike = choose_doubles_turn(opened, aimed)
        self.assertEqual(strike["slot_0"], {"type": "move", "move_id": "closecombat", "target": 2})

    def test_an_intimidate_switch_avoids_defiant(self):
        incineroar = mon("incineroar", ["fire", "dark"], atk=110, spe=80)
        incineroar["ability"] = "Intimidate"
        rillaboom = mon("rillaboom", ["grass"], atk=110, spe=80)
        defiant = mon("thundurus", ["electric", "flying"], spd=80, spe=90)
        defiant["ability"] = "Defiant"
        observation = {
            "turn": 5,
            "active_pokemon": [{"species": "pelipper", "fainted": True}, {"fainted": True}],
            "opponent_active_pokemon": [defiant, {"fainted": True}],
            "team": [incineroar, rillaboom],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "switch", "species": "incineroar"},
                    {"type": "switch", "species": "rillaboom"},
                    {"type": "pass"},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"], {"type": "switch", "species": "rillaboom"})

    def test_protect_takes_the_knockout_the_partner_still_attacks(self):
        actor = mon("incineroar", ["fire", "dark"], hp=95, spd=70, spe=40)
        partner = mon("rillaboom", ["grass"], spe=85)
        foe = mon("fluttermane", ["ghost", "fairy"], spa=200, spe=135)
        foe["moves"] = ["Moonblast"]
        observation = {
            "turn": 4,
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
                    {"type": "move", "move_id": "protect", "move_type": "normal", "category": "status", "base_power": 0, "targets": [0]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "woodhammer", "move_type": "grass", "category": "physical", "base_power": 120, "targets": [1]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "protect")
        self.assertEqual(action["slot_1"]["move_id"], "woodhammer")

    def test_last_two_cannot_both_protect(self):
        healthy = mon("incineroar", ["fire", "dark"], hp=95, spd=40, spe=40)
        healthy["current_hp"] = 200
        healthy["max_hp"] = 200
        frail = mon("rillaboom", ["grass"], hp=100, spd=40, spe=40)
        frail["current_hp"] = 40
        frail["max_hp"] = 200
        gone = mon("pelipper", ["water", "flying"])
        gone["fainted"] = True
        foe = mon("fluttermane", ["ghost", "fairy"], spa=250, spe=140)
        foe["moves"] = ["Moonblast"]
        observation = {
            "turn": 8,
            "active_pokemon": [healthy, frail],
            "team": [healthy, frail, gone],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
                    {"type": "move", "move_id": "protect", "targets": [0]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "woodhammer", "move_type": "grass", "category": "physical", "base_power": 120, "targets": [1]},
                    {"type": "move", "move_id": "protect", "targets": [0]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        clicked = [action["slot_0"]["move_id"], action["slot_1"]["move_id"]]
        self.assertEqual(clicked.count("protect"), 1)
        self.assertEqual(action["slot_1"]["move_id"], "protect")
        self.assertEqual(action["slot_0"]["move_id"], "flareblitz")

    def test_two_fake_outs_pick_different_targets(self):
        left = mon("incineroar", ["fire", "dark"], atk=120, spe=60)
        right = mon("rillaboom", ["grass"], atk=120, spe=85)
        observation = {
            "turn": 1,
            "active_pokemon": [left, right],
            "opponent_active_pokemon": [
                mon("kingambit", ["dark", "steel"], atk=135, spe=50),
                mon("pelipper", ["water", "flying"], spa=90, spe=65),
            ],
        }
        fake = {
            "type": "move",
            "move_id": "fakeout",
            "move_type": "normal",
            "category": "physical",
            "base_power": 40,
            "priority": 3,
            "targets": [1, 2],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    fake,
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [
                    dict(fake),
                    {"type": "move", "move_id": "woodhammer", "move_type": "grass", "category": "physical", "base_power": 120, "targets": [1, 2]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "fakeout")
        self.assertEqual(action["slot_1"]["move_id"], "fakeout")
        self.assertNotEqual(action["slot_0"]["target"], action["slot_1"]["target"])

    def test_tailwind_is_not_clicked_again_while_it_is_up(self):
        from battle_agent import _OUR_TAILWIND

        dragonite = mon("dragonite", ["dragon", "flying"], atk=134, spe=80)
        partner = mon("incineroar", ["fire", "dark"], spe=60)
        # Ghost/Fairy is immune to Extreme Speed and Scale Shot, so turn 1
        # spends the turn on Tailwind. The next turn must not click it again.
        foe = mon("fluttermane", ["ghost", "fairy"], spa=40, spe=135)
        observation = {
            "turn": 1,
            "_session_id": "dragonite-tailwind",
            "active_pokemon": [dragonite, partner],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "extremespeed", "move_type": "normal", "category": "physical", "base_power": 80, "priority": 2, "targets": [1]},
                    {"type": "move", "move_id": "scaleshot", "move_type": "dragon", "category": "physical", "base_power": 25, "targets": [1]},
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "protect", "targets": [0]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
                ]},
            ],
        }
        _OUR_TAILWIND.pop("dragonite-tailwind", None)
        first = choose_doubles_turn(observation, template)
        self.assertEqual(first["slot_0"]["move_id"], "tailwind")
        observation["turn"] = 2
        observation.pop("side_conditions", None)
        again = choose_doubles_turn(observation, template)
        self.assertNotEqual(again["slot_0"]["move_id"], "tailwind")

        # A second decision in turn 2 does not spend another Tailwind turn.
        repeat = choose_doubles_turn(observation, template)
        self.assertNotEqual(repeat["slot_0"]["move_id"], "tailwind")

        # Side conditions listed without Tailwind mean the click failed or it ended.
        observation["turn"] = 3
        observation["side_conditions"] = ["reflect"]
        lapsed = choose_doubles_turn(observation, template)
        self.assertEqual(lapsed["slot_0"]["move_id"], "tailwind")
        _OUR_TAILWIND.pop("dragonite-tailwind", None)

    def test_a_fake_out_flinch_is_not_remembered_as_tailwind(self):
        from battle_agent import _OUR_TAILWIND, _TAILWIND_EXPOSED, _tailwind_up

        torn = mon("tornadus", ["flying"], spa=110, spe=111)
        torn["ability"] = "Prankster"
        torn["moves"] = ["Tailwind", "Bleakwind Storm"]
        partner = mon("dragonite", ["dragon", "flying"], atk=134, spe=80)
        partner["moves"] = ["Extreme Speed"]
        incin = mon("incineroar", ["fire", "dark"], atk=115, spe=60)
        incin["moves"] = ["Fake Out", "Flare Blitz"]
        threat = mon("fluttermane", ["ghost", "fairy"], spa=135, spe=135)
        threat["moves"] = ["Moonblast"]
        observation = {
            "turn": 1,
            "_session_id": "flinch-tailwind",
            "active_pokemon": [torn, partner],
            "opponent_active_pokemon": [incin, threat],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "bleakwindstorm", "move_type": "flying", "category": "special", "base_power": 100, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "extremespeed", "move_type": "normal", "category": "physical", "base_power": 80, "priority": 2, "targets": [1]},
                ]},
            ],
        }
        try:
            _OUR_TAILWIND.pop("flinch-tailwind", None)
            _TAILWIND_EXPOSED.discard("flinch-tailwind")
            first = choose_doubles_turn(observation, template)
            self.assertEqual(first["slot_0"]["move_id"], "tailwind")
            observation["turn"] = 2
            self.assertFalse(_tailwind_up(observation))
            again = choose_doubles_turn(observation, template)
            self.assertEqual(again["slot_0"]["move_id"], "tailwind")

            # The same click with no flinch, and no side list, is still remembered.
            safe = dict(observation, turn=1, _session_id="kept-tailwind")
            safe["opponent_active_pokemon"] = [mon("snorlax", ["normal"], atk=110, spe=30), threat]
            safe["opponent_active_pokemon"][0]["moves"] = ["Body Slam"]
            _OUR_TAILWIND.pop("kept-tailwind", None)
            kept = choose_doubles_turn(safe, template)
            self.assertEqual(kept["slot_0"]["move_id"], "tailwind")
            safe["turn"] = 2
            safe.pop("side_conditions", None)
            self.assertTrue(_tailwind_up(safe))
            self.assertNotEqual(choose_doubles_turn(safe, template)["slot_0"]["move_id"], "tailwind")

            # An empty side list is a report that the flinchless click did not go up.
            safe["side_conditions"] = []
            _OUR_TAILWIND["kept-tailwind"] = (1, 4)
            self.assertFalse(_tailwind_up(safe))
        finally:
            _OUR_TAILWIND.pop("flinch-tailwind", None)
            _OUR_TAILWIND.pop("kept-tailwind", None)
            _TAILWIND_EXPOSED.discard("flinch-tailwind")
            _TAILWIND_EXPOSED.discard("kept-tailwind")

    def test_after_protect_switches_into_an_immunity(self):
        actor = mon("incineroar", ["fire", "dark"], atk=110, spe=120)
        actor["base_stats"]["def"] = 40
        immune = mon("dragonite", ["dragon", "flying"], atk=80, spe=80)
        immune["moves"] = ["Extreme Speed"]
        neutral = mon("typhlosion", ["fire"], atk=80, spe=80)
        neutral["moves"] = ["Flamethrower"]
        resist = mon("torterra", ["grass", "ground"], hp=160, spe=40)
        resist["base_stats"]["def"] = 140
        resist["moves"] = ["Earthquake"]
        foe = mon("excadrill", ["ground", "steel"], atk=200, spe=50)
        foe["moves"] = ["Earthquake"]
        observation = {
            "turn": 5,
            "_protected_slots": [True, False],
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
            "team": [immune, neutral],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
                    {"type": "switch", "species": "dragonite"},
                    {"type": "switch", "species": "typhlosion"},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"], {"type": "switch", "species": "dragonite"})

        observation["team"] = [resist]
        template["slots"][0]["options"] = [
            {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
            {"type": "switch", "species": "torterra"},
        ]
        resisted = choose_doubles_turn(observation, template)
        self.assertEqual(resisted["slot_0"], {"type": "switch", "species": "torterra"})

    def test_after_protect_attacks_when_no_switch_survives(self):
        actor = mon("incineroar", ["fire", "dark"], atk=110, spe=40)
        actor["base_stats"]["def"] = 40
        partner = mon("rillaboom", ["grass"], spe=85)
        exposed = mon("typhlosion", ["fire"], atk=80, spe=80)
        exposed["moves"] = ["Flamethrower"]
        foe = mon("excadrill", ["ground", "steel"], atk=200, spe=120)
        foe["moves"] = ["Earthquake"]
        observation = {
            "turn": 6,
            "_protected_slots": [True, False],
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": [foe, {"fainted": True}],
            "team": [exposed],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "protect", "targets": [0]},
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1]},
                    {"type": "switch", "species": "typhlosion"},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "woodhammer", "move_type": "grass", "category": "physical", "base_power": 120, "targets": [1]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "flareblitz")


def _move(name, move_id, move_type, category, power):
    return {
        "name": name,
        "id": move_id,
        "type": move_type,
        "category": category,
        "base_power": power,
        "priority": 0,
        "accuracy": 1,
        "share": 0.8,
        "count": 40,
    }


class PriorTests(unittest.TestCase):
    def tearDown(self):
        use_dataset(None)
        use_known_sets(None)

    def test_life_orb_prior_raises_damage(self):
        from battle_agent import _hit_fraction

        actor = mon("gyarados", ["water", "flying"], atk=125)
        foe = mon("incineroar", ["fire", "dark"], hp=95)
        foe["current_hp"] = 200
        foe["max_hp"] = 200
        observation = {"weather": None}
        use_dataset(None)
        bare = _hit_fraction(actor, foe, "water", "physical", 80, 1, observation, None)
        use_dataset({
            "moves": {},
            "species": {"gyarados": {"items": [{"name": "Life Orb", "id": "lifeorb", "share": 0.6}]}},
        })
        with_orb = _hit_fraction(actor, foe, "water", "physical", 80, 1, observation, None)
        self.assertGreater(with_orb, bare * 1.2)

    def test_levitate_prior_blanks_earthquake(self):
        actor = mon("garchomp", ["dragon", "ground"], atk=130)
        foe = mon("rotomwash", ["electric", "water"])
        use_dataset({
            "moves": {"earthquake": _move("Earthquake", "earthquake", "ground", "physical", 100)},
            "species": {"rotomwash": {"abilities": [{"name": "Levitate", "id": "levitate", "share": 0.9}]}},
        })
        observation = {
            "turn": 2,
            "active_pokemon": [actor, mon("pelipper", ["water", "flying"])],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [1]},
                    {"type": "move", "move_id": "rockslide", "move_type": "rock", "category": "physical", "base_power": 75, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "rockslide")

    def test_omitted_types_are_read_from_the_pokedex(self):
        from battle_agent import species_types

        self.assertEqual(species_types("Charizard"), ["fire", "flying"])
        self.assertEqual(species_types("Landorus-Therian"), ["ground", "flying"])
        actor = mon("landorustherian", ["ground", "flying"], atk=145)
        observation = {
            "turn": 2,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [
                {"species": "Charizard", "current_hp": 240, "max_hp": 240},
                {"species": "Pelipper", "current_hp": 200, "max_hp": 200},
            ],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [0]},
                    {"type": "move", "move_id": "rockslide", "move_type": "rock", "category": "physical", "base_power": 75, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "rockslide")

    def test_earthquake_without_a_listed_type_misses_two_flying_targets(self):
        use_dataset({
            "moves": {"earthquake": {"id": "earthquake", "type": "ground", "category": "physical", "base_power": 100}},
            "species": {},
        })
        actor = mon("landorustherian", ["ground", "flying"], atk=145)
        observation = {
            "turn": 2,
            "active_pokemon": [actor, mon("incineroar", ["dark", "fire"])],
            "opponent_active_pokemon": [
                mon("charizard", ["fire", "flying"]),
                mon("pelipper", ["water", "flying"]),
            ],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "earthquake", "targets": [0]},
                    {"type": "move", "move_id": "rockslide", "move_type": "rock", "category": "physical", "base_power": 75, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "rockslide")

    def test_body_press_uses_defense_stacks(self):
        actor = mon("archaludon", ["steel", "dragon"], atk=50, spa=90)
        actor["base_stats"]["def"] = 130
        actor["boosts"] = {"def": 3}
        actor["ability"] = {"name": "Stamina", "id": "stamina"}
        foe = mon("snorlax", ["normal"], hp=160, spd=90)
        foe["base_stats"]["def"] = 90
        foe["current_hp"] = 400
        foe["max_hp"] = 400
        observation = {
            "turn": 4,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "flashcannon", "move_type": "steel", "category": "special", "base_power": 80, "targets": [1]},
                    {"type": "move", "move_id": "bodypress", "move_type": "fighting", "category": "physical", "base_power": 80, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "bodypress")

    def test_a_non_ko_does_not_hit_stamina(self):
        actor = mon("fluttermane", ["ghost", "fairy"], spa=135)
        wall = mon("archaludon", ["steel", "dragon"], hp=90, spd=140)
        wall["base_stats"]["def"] = 140
        wall["ability"] = "Stamina"
        wall["current_hp"] = 400
        wall["max_hp"] = 400
        frail = mon("whimsicott", ["grass", "fairy"], hp=60, spd=50)
        frail["current_hp"] = 70
        frail["max_hp"] = 70
        observation = {
            "turn": 3,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [wall, frail],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["target"], 2)

    def test_a_strong_super_effective_hit_still_targets_stamina(self):
        actor = mon("machamp", ["fighting"], atk=150)
        wall = mon("archaludon", ["steel", "dragon"], hp=110, spd=90)
        wall["base_stats"]["def"] = 140
        wall["ability"] = "Stamina"
        wall["current_hp"] = 280
        wall["max_hp"] = 280
        partner = mon("blissey", ["normal"], hp=255, spd=135)
        partner["current_hp"] = 500
        partner["max_hp"] = 500
        observation = {
            "turn": 4,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [wall, partner],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "closecombat", "move_type": "fighting", "category": "physical", "base_power": 120, "targets": [1]},
                    {"type": "move", "move_id": "rocktomb", "move_type": "rock", "category": "physical", "base_power": 60, "targets": [2]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "closecombat")
        self.assertEqual(action["slot_0"]["target"], 1)

    def test_a_knockout_sends_the_pokemon_that_can_finish(self):
        fast = mon("dragapult", ["dragon", "ghost"], atk=120, spe=142)
        fast["moves"] = ["Dragon Claw"]
        slow = mon("snorlax", ["normal"], atk=110, spe=30)
        slow["moves"] = ["Body Slam"]
        foe = mon("incineroar", ["fire", "dark"], spe=60)
        foe["base_stats"]["def"] = 90
        foe["current_hp"] = 70
        foe["max_hp"] = 300
        observation = {
            "turn": 6,
            "active_pokemon": [{"species": "garchomp", "fainted": True}, {"fainted": True}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
            "team": [fast, slow],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "switch", "species": "dragapult"},
                    {"type": "switch", "species": "snorlax"},
                    {"type": "pass"},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"], {"type": "switch", "species": "dragapult"})

    def test_a_doomed_pokemon_without_protect_stays_in(self):
        actor = mon("dragonite", ["dragon", "flying"], atk=134, spe=40)
        actor["moves"] = ["Dragon Claw"]
        actor["current_hp"] = 20
        actor["max_hp"] = 200
        bench = mon("garchomp", ["dragon", "ground"], atk=130, spe=102)
        bench["moves"] = ["Earthquake"]
        foe = mon("machamp", ["fighting"], atk=180, spe=90)
        foe["moves"] = ["Close Combat"]
        foe["current_hp"] = 300
        foe["max_hp"] = 300
        observation = {
            "turn": 5,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [foe, {"fainted": True}],
            "team": [bench],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "dragonclaw", "move_type": "dragon", "category": "physical", "base_power": 80, "targets": [1]},
                    {"type": "switch", "species": "garchomp"},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "dragonclaw")

    def test_scale_shot_is_not_clicked_into_stamina_unless_it_kos(self):
        actor = mon("dragonite", ["dragon", "flying"], atk=134, spe=80)
        wall = mon("archaludon", ["steel", "dragon"], hp=110)
        wall["base_stats"]["def"] = 140
        wall["ability"] = "Stamina"
        wall["current_hp"] = 400
        wall["max_hp"] = 400
        observation = {
            "turn": 4,
            "active_pokemon": [actor, {"fainted": True}],
            "opponent_active_pokemon": [wall, {"fainted": True}],
        }
        both = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "scaleshot", "move_type": "dragon", "category": "physical", "base_power": 25, "targets": [1]},
                    {"type": "move", "move_id": "dragonclaw", "move_type": "dragon", "category": "physical", "base_power": 80, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        stayed = choose_doubles_turn(observation, both)
        self.assertEqual(stayed["slot_0"]["move_id"], "dragonclaw")

        wall["current_hp"] = 1
        only_scale = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "scaleshot", "move_type": "dragon", "category": "physical", "base_power": 25, "targets": [1]},
                    {"type": "move", "move_id": "protect", "targets": [0]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        finished = choose_doubles_turn(observation, only_scale)
        self.assertEqual(finished["slot_0"]["move_id"], "scaleshot")

    def test_coverage_move_changes_the_preview_matchup(self):
        normal = mon("kangaskhan", ["normal"], atk=95)
        fighter = mon("machamp", ["fighting"], atk=130)
        dark = mon("incineroar", ["dark", "fire"])
        use_dataset({
            "moves": {"closecombat": _move("Close Combat", "closecombat", "fighting", "physical", 120)},
            "species": {
                "kangaskhan": {"moves": [_move("Close Combat", "closecombat", "fighting", "physical", 120)]},
            },
        })
        action = choose_lineup(
            {
                "your_roster": [
                    fighter,
                    mon("snorlax", ["normal"]),
                    mon("blissey", ["normal"]),
                    mon("chansey", ["normal"]),
                    mon("ditto", ["normal"]),
                    normal,
                ],
                "opponent_roster": [dark] * 6,
            },
            {"roster": ["machamp", "snorlax", "blissey", "chansey", "ditto", "kangaskhan"]},
        )
        self.assertIn("kangaskhan", action["bring"])

    def test_a_blank_pokemon_uses_its_draft_card(self):
        from battle_agent import _hit_fraction, ability_of, base_stat, battle_stat, item_of, mon_types, moves_for, speed, with_known_set

        use_known_sets({
            "archaludon": {
                "ability": "Stamina",
                "item": "Leftovers",
                "moves": ["Body Press", "Draco Meteor", "Flash Cannon", "Protect"],
            },
            "fluttermane": {
                "ability": "Protosynthesis",
                "item": "Booster Energy",
                "moves": ["Moonblast"],
            },
            "landorustherian": {
                "ability": "Intimidate",
                "item": "Choice Scarf",
                "moves": ["Earthquake"],
            },
            "ursaluna": {
                "ability": "Guts",
                "item": "Flame Orb",
                "moves": ["Facade", "Headlong Rush"],
            },
        })
        use_dataset({
            "moves": {
                "electroshot": _move("Electro Shot", "electroshot", "electric", "special", 130),
                "bodypress": _move("Body Press", "bodypress", "fighting", "physical", 80),
                "dracometeor": _move("Draco Meteor", "dracometeor", "dragon", "special", 130),
                "flashcannon": _move("Flash Cannon", "flashcannon", "steel", "special", 80),
                "facade": _move("Facade", "facade", "normal", "physical", 70),
                "headlongrush": _move("Headlong Rush", "headlongrush", "ground", "physical", 120),
                "moonblast": _move("Moonblast", "moonblast", "fairy", "special", 95),
            },
            "species": {
                "archaludon": {
                    "moves": [_move("Electro Shot", "electroshot", "electric", "special", 130)],
                    "abilities": [{"name": "Sturdy", "id": "sturdy", "share": 0.9}],
                    "items": [{"name": "Power Herb", "id": "powerherb", "share": 0.9}],
                },
            },
        })
        blank = {"species": "Archaludon"}
        self.assertEqual(ability_of(blank), "stamina")
        self.assertEqual(item_of(blank), "leftovers")
        self.assertEqual({row["id"] for row in moves_for(blank)}, {"bodypress", "dracometeor", "flashcannon"})
        self.assertEqual(ability_of({"species": "Archaludon", "ability": "Sturdy"}), "sturdy")
        revealed = moves_for({"species": "Archaludon", "moves": ["Electro Shot"]})
        self.assertEqual({row["id"] for row in revealed}, {"bodypress", "dracometeor", "flashcannon", "electroshot"})
        self.assertEqual(mon_types(blank), ["steel", "dragon"])
        self.assertEqual(base_stat(blank, "def"), 130)
        filled = with_known_set(blank)
        self.assertEqual(filled["types"], ["steel", "dragon"])
        self.assertEqual(filled["base_stats"]["def"], 130)

        mane = with_known_set({"species": "Flutter Mane"})
        plain = battle_stat({"species": "plain", "base_stats": mane["base_stats"]}, "spa")
        self.assertAlmostEqual(battle_stat(mane, "spa"), plain * 1.3)
        self.assertAlmostEqual(battle_stat(mane, "spe"), battle_stat({"species": "plain", "base_stats": mane["base_stats"]}, "spe"))

        lando = with_known_set({"species": "Landorus-Therian"})
        plain_speed = speed({"species": "plain", "base_stats": lando["base_stats"]}, False)
        self.assertAlmostEqual(speed(lando, False), plain_speed * 1.5)

        bear = with_known_set({"species": "Ursaluna"})
        target = mon("blissey", ["normal"], hp=255, spd=135)
        target["current_hp"] = 500
        target["max_hp"] = 500
        facade = _hit_fraction(bear, target, "normal", "physical", 70, 1, {}, None, move_id="facade")
        rush = _hit_fraction(bear, target, "ground", "physical", 120, 1, {}, None, move_id="headlongrush")
        self.assertGreater(facade, rush)

        holder = mon("dragonite", ["dragon", "flying"], atk=134)
        holder["item"] = "Loaded Dice"
        bare = mon("dragonite", ["dragon", "flying"], atk=134)
        loaded = _hit_fraction(holder, target, "dragon", "physical", 25, 0.9, {}, None, move_id="scaleshot")
        plain_shot = _hit_fraction(bare, target, "dragon", "physical", 25, 0.9, {}, None, move_id="scaleshot")
        self.assertGreater(loaded, plain_shot * 1.4)


class DraftTests(unittest.TestCase):
    def tearDown(self):
        use_draft_prior(None)
        use_draft_pool_log(None)
        use_squads(None)
        use_known_sets(None)

    def test_formula_rewards_win_rate_and_sample_size(self):
        self.assertAlmostEqual(usage_score(10, 0.6), 20.0)
        self.assertAlmostEqual(usage_score(10, 0.1), 10.0)
        self.assertGreater(usage_score(10, 0.8), usage_score(10, 0.6))
        self.assertGreater(usage_score(30, 0.5), usage_score(10, 0.5))

    def test_first_pick_uses_the_species_record(self):
        use_draft_prior({
            "pokemon": {
                "incineroar": {"name": "Incineroar", "games": 400, "win_rate": 0.55},
                "magikarp": {"name": "Magikarp", "games": 8, "win_rate": 0.4},
            },
            "pairs": {},
        })
        state = _draft_state(
            [{"card_id": "vgc-magikarp", "species": "Magikarp"}, {"card_id": "vgc-incineroar", "species": "Incineroar"}],
            [],
        )
        call = battle_action(state)
        self.assertEqual(call["action"], {"type": "draft_pick", "card_id": "vgc-incineroar"})

    def test_a_faster_card_wins_a_similar_record(self):
        use_draft_prior({
            "pokemon": {
                "ironbundle": {"name": "Iron Bundle", "games": 40, "win_rate": 0.5},
                "snorlax": {"name": "Snorlax", "games": 40, "win_rate": 0.5},
            },
            "pairs": {},
        })
        state = _draft_state(
            [
                {"card_id": "vgc-snorlax", "species": "Snorlax"},
                {"card_id": "vgc-iron-bundle", "species": "Iron Bundle"},
            ],
            [],
        )
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-iron-bundle")

    def test_later_pick_adds_the_pair_record(self):
        use_draft_prior({
            "pokemon": {
                "archaludon": {"name": "Archaludon", "games": 20, "win_rate": 0.5},
                "incineroar": {"name": "Incineroar", "games": 80, "win_rate": 0.55},
            },
            "pairs": {
                "archaludon|pelipper": {"games": 200, "win_rate": 0.7},
            },
        })
        state = _draft_state(
            [
                {"card_id": "vgc-incineroar", "species": "Incineroar"},
                {"card_id": "vgc-archaludon", "species": "Archaludon"},
            ],
            ["Pelipper"],
        )
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-archaludon")

    def test_draft_and_preview_leave_the_console_to_the_check(self):
        use_draft_prior({
            "pokemon": {
                "archaludon": {"name": "Archaludon", "games": 20, "wins": 10, "losses": 10, "win_rate": 0.5},
                "pelipper": {"name": "Pelipper", "games": 30, "wins": 18, "losses": 12, "win_rate": 0.6},
            },
            "pairs": {
                "archaludon|pelipper": {
                    "pokemon": ["Archaludon", "Pelipper"],
                    "games": 200,
                    "wins": 140,
                    "losses": 60,
                    "win_rate": 0.7,
                },
            },
        })
        draft_output = io.StringIO()
        with redirect_stdout(draft_output):
            battle_action(_draft_state(
                [
                    {"card_id": "vgc-pelipper", "species": "Pelipper"},
                    {"card_id": "vgc-archaludon", "species": "Archaludon"},
                ],
                [],
            ))
        self.assertEqual(draft_output.getvalue(), "")

        preview_output = io.StringIO()
        with redirect_stdout(preview_output):
            choose_lineup(
                {
                    "your_roster": [mon("archaludon", ["steel", "dragon"]), mon("pelipper", ["water", "flying"])],
                    "opponent_roster": [mon("incineroar", ["fire", "dark"]), mon("amoonguss", ["grass", "poison"])],
                },
                {"roster": ["archaludon", "pelipper"]},
            )
        self.assertEqual(preview_output.getvalue(), "")

    def test_draft_pool_counts_a_pokemon_once_per_match(self):
        pelipper = {
            "card_id": "vgc-pelipper",
            "species": "Pelipper",
            "item": "Focus Sash",
            "ability": "Drizzle",
            "moves": ["Hurricane", "Weather Ball", "Tailwind", "Protect"],
        }
        incineroar = {
            "card_id": "vgc-incineroar",
            "species": "Incineroar",
            "item": "Safety Goggles",
            "ability": "Intimidate",
            "moves": ["Fake Out", "Knock Off", "Flare Blitz", "Parting Shot"],
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "draft_pool.csv"
            use_draft_pool_log(path)
            first = _draft_state([pelipper, incineroar], [])
            first["session_id"] = "match-1"
            first["observation"]["rosters"]["them"] = [{"card_id": "vgc-rillaboom", "species": "Rillaboom"}]
            battle_action(first)
            first["observation"]["rosters"]["them"] = [{
                "card_id": "vgc-rillaboom",
                "species": "Rillaboom",
                "item": "Assault Vest",
                "ability": "Grassy Surge",
                "moves": ["Fake Out", "Grassy Glide", "Wood Hammer", "U-turn"],
            }]
            battle_action(first)
            second = _draft_state([pelipper], [])
            second["session_id"] = "match-2"
            battle_action(second)
            with path.open(encoding="utf-8", newline="") as handle:
                rows = {row["species"]: row for row in csv.DictReader(handle)}
        self.assertEqual(rows["Pelipper"]["count"], "2")
        self.assertEqual(rows["Pelipper"]["items"], "Focus Sash")
        self.assertEqual(rows["Pelipper"]["abilities"], "Drizzle")
        self.assertEqual(rows["Pelipper"]["movesets"], "Hurricane / Weather Ball / Tailwind / Protect")
        self.assertEqual(rows["Incineroar"]["count"], "1")
        self.assertEqual(rows["Rillaboom"]["count"], "1")
        self.assertEqual(rows["Rillaboom"]["items"], "Assault Vest")
        self.assertEqual(rows["Rillaboom"]["abilities"], "Grassy Surge")
        self.assertIn("Grassy Glide", rows["Rillaboom"]["movesets"])

    def test_a_stronger_record_wins_when_no_core_is_open(self):
        use_draft_prior({
            "pokemon": {
                "archaludon": {"name": "Archaludon", "games": 40, "win_rate": 0.5},
                "incineroar": {"name": "Incineroar", "games": 400, "win_rate": 0.6},
            },
            "pairs": {},
        })
        state = _draft_state(
            [
                {"card_id": "vgc-incineroar", "species": "Incineroar"},
                {"card_id": "vgc-archaludon", "species": "Archaludon"},
            ],
            [],
        )
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-incineroar")

    def test_a_high_volume_duo_is_completed_despite_its_win_rate(self):
        use_draft_prior({
            "pokemon": {
                "archaludon": {"name": "Archaludon", "games": 40, "win_rate": 0.5},
                "incineroar": {"name": "Incineroar", "games": 200, "win_rate": 0.6},
            },
            "pairs": {
                "archaludon|pelipper": {
                    "pokemon": ["Archaludon", "Pelipper"],
                    "games": 200,
                    "win_rate": 0.45,
                },
            },
        })
        state = _draft_state(
            [
                {"card_id": "vgc-incineroar", "species": "Incineroar"},
                {"card_id": "vgc-archaludon", "species": "Archaludon"},
            ],
            ["Pelipper"],
        )
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-archaludon")

    def test_preview_leads_the_duo_the_format_plays(self):
        use_draft_prior({
            "pairs": {
                "archaludon|pelipper": {
                    "pokemon": ["Archaludon", "Pelipper"],
                    "games": 400,
                    "win_rate": 0.5,
                },
                "blastoise|talonflame": {
                    "pokemon": ["Blastoise", "Talonflame"],
                    "games": 90,
                    "win_rate": 0.7,
                },
            },
        })
        roster = [
            mon("archaludon", ["steel", "dragon"]),
            mon("pelipper", ["water", "flying"]),
            mon("blastoise", ["water"], spa=105),
            mon("talonflame", ["fire", "flying"], spe=126),
            mon("snorlax", ["normal"]),
            mon("blissey", ["normal"]),
        ]
        foes = [mon(f"fire{i}", ["fire"]) for i in range(6)]
        action = choose_lineup(
            {"your_roster": roster, "opponent_roster": foes},
            {"type": "select_lineup", "roster": [entry["species"] for entry in roster]},
        )
        self.assertEqual(set(action["leads"]), {"archaludon", "pelipper"})
        self.assertTrue(set(action["leads"]).issubset(action["bring"]))

    def test_opponent_picks_raise_a_historically_good_answer(self):
        use_draft_prior({
            "pokemon": {
                "incineroar": {"name": "Incineroar", "games": 400, "win_rate": 0.55},
                "garchomp": {"name": "Garchomp", "games": 80, "win_rate": 0.5},
            },
            "pairs": {},
            "into": {
                "garchomp": {
                    "fluttermane": {"name": "Flutter Mane", "games": 200, "wins": 160, "losses": 40, "win_rate": 0.8},
                },
            },
            "pair_into": {},
        })
        state = _draft_state(
            [
                {"card_id": "vgc-incineroar", "species": "Incineroar"},
                {"card_id": "vgc-garchomp", "species": "Garchomp"},
            ],
            [],
        )
        state["observation"]["rosters"]["them"] = [{"species": "Flutter Mane"}]
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-garchomp")

    def test_a_recorded_win_that_the_card_cannot_do_is_discounted(self):
        use_known_sets({
            "indeedee": {"ability": "Psychic Surge", "item": "", "moves": ["Psychic"]},
            "kangaskhan": {"ability": "Scrappy", "item": "", "moves": ["Close Combat"]},
        })
        use_draft_prior({
            "pokemon": {
                "indeedee": {"name": "Indeedee", "games": 80, "win_rate": 0.5},
                "kangaskhan": {"name": "Kangaskhan", "games": 200, "win_rate": 0.5},
            },
            "pairs": {},
            "into": {
                "indeedee": {
                    "tyranitar": {"name": "Tyranitar", "games": 300, "wins": 240, "losses": 60, "win_rate": 0.8},
                },
            },
            "pair_into": {},
        })
        try:
            state = _draft_state(
                [
                    {"card_id": "vgc-indeedee", "species": "Indeedee"},
                    {"card_id": "vgc-kangaskhan", "species": "Kangaskhan"},
                ],
                [],
            )
            state["observation"]["rosters"]["them"] = [{"species": "Tyranitar"}]
            call = battle_action(state)
            self.assertEqual(call["action"]["card_id"], "vgc-kangaskhan")
        finally:
            use_known_sets(None)

    def test_a_duo_with_a_good_record_into_their_pick_is_taken(self):
        use_squads([])
        use_draft_prior({
            "pokemon": {
                "garchomp": {"name": "Garchomp", "games": 10, "win_rate": 0.5},
                "tyranitar": {"name": "Tyranitar", "games": 10, "win_rate": 0.5},
            },
            "pairs": {
                "garchomp|pelipper": {"games": 10, "win_rate": 0.5},
                "pelipper|tyranitar": {"games": 10, "win_rate": 0.5},
            },
            "into": {},
            "pair_into": {
                "garchomp|pelipper": {
                    "incineroar": {"name": "Incineroar", "games": 40, "wins": 28, "losses": 12, "win_rate": 0.7},
                },
            },
        })
        state = _draft_state(
            [
                {"card_id": "vgc-tyranitar", "species": "Tyranitar"},
                {"card_id": "vgc-garchomp", "species": "Garchomp"},
            ],
            ["Pelipper"],
        )
        state["observation"]["rosters"]["them"] = [{"species": "Incineroar"}]
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-garchomp")

    def test_a_field_switch_is_kept_only_when_it_helps_us_more(self):
        from battle_agent import _score_switch, field_switch_advantage

        pelipper = mon("pelipper", ["water", "flying"], spa=90)
        pelipper["ability"] = "Drizzle"
        pelipper["moves"] = ["Hurricane"]
        partner = mon("basculegion", ["water", "ghost"], atk=112)
        partner["moves"] = ["Wave Crash"]
        fire = mon("torkoal", ["fire"], spa=130)
        fire["moves"] = ["Flamethrower"]
        water_foe = mon("swampert", ["water", "ground"], spa=85)
        water_foe["moves"] = ["Muddy Water"]
        helpful = {
            "turn": 3,
            "active_pokemon": [mon("incineroar", ["fire", "dark"]), partner],
            "opponent_active_pokemon": [fire],
        }
        self.assertGreater(field_switch_advantage(pelipper, helpful, [fire], slot=0), 0)
        self.assertEqual(field_switch_advantage(mon("incineroar", ["fire", "dark"]), helpful, [fire], slot=0), 0)
        already = dict(helpful, weather="Rain")
        self.assertEqual(field_switch_advantage(pelipper, already, [fire], slot=0), 0)

        dry = mon("arcanine", ["fire"], spa=100)
        dry["moves"] = ["Flamethrower"]
        harmful = {
            "turn": 3,
            "active_pokemon": [dry, {"fainted": True}],
            "opponent_active_pokemon": [water_foe],
        }
        self.assertLess(field_switch_advantage(pelipper, harmful, [water_foe], slot=0), 0)

        rillaboom = mon("rillaboom", ["grass"], atk=125)
        rillaboom["ability"] = "Grassy Surge"
        rillaboom["moves"] = ["Wood Hammer"]
        quake = mon("garchomp", ["dragon", "ground"], atk=130)
        quake["moves"] = ["Earthquake"]
        grassy = {
            "turn": 4,
            "active_pokemon": [{"fainted": True}, {"fainted": True}],
            "opponent_active_pokemon": [quake],
        }
        self.assertGreater(field_switch_advantage(rillaboom, grassy, [quake], slot=0), 0)
        rillaboom["moves"] = ["Earthquake"]
        grass_foe = mon("meowscarada", ["grass", "dark"], atk=110)
        grass_foe["moves"] = ["Wood Hammer"]
        self.assertLess(field_switch_advantage(rillaboom, grassy, [grass_foe], slot=0), 0)

        current = mon("incineroar", ["fire", "dark"], hp=95)
        self.assertGreater(
            _score_switch(pelipper, current, [fire], helpful, slot=0),
            _score_switch(pelipper, current, [water_foe], harmful, slot=0),
        )

    def test_an_open_squad_is_drafted_ahead_of_a_better_record(self):
        use_draft_prior({
            "pokemon": {"whimsicott": {"name": "Whimsicott", "games": 5000, "win_rate": 0.9}},
            "pairs": {},
        })
        rain = [
            {"card_id": "vgc-whimsicott", "species": "Whimsicott"},
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
            {"card_id": "vgc-amoonguss", "species": "Amoonguss"},
        ]
        self.assertEqual(battle_action(_draft_state(rain, []))["action"]["card_id"], "vgc-pelipper")
        speed = [
            {"card_id": "vgc-whimsicott", "species": "Whimsicott"},
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
            {"card_id": "vgc-tornadus", "species": "Tornadus"},
        ]
        self.assertEqual(battle_action(_draft_state(speed, []))["action"]["card_id"], "vgc-pelipper")

    def test_a_started_squad_is_finished_before_another_one_is_opened(self):
        use_squads([
            {"rank": 1, "framework": "Rain", "pokemon": ["Pelipper", "Archaludon", "Basculegion", "Amoonguss"], "core": [], "description": ""},
            {"rank": 2, "framework": "Room", "pokemon": ["Farigiraf", "Ursaluna", "Torkoal", "Iron Hands"], "core": [], "description": ""},
        ])
        use_draft_prior({
            "pokemon": {"whimsicott": {"name": "Whimsicott", "games": 9000, "win_rate": 0.9}},
            "pairs": {},
        })
        cards = [
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
            {"card_id": "vgc-amoonguss", "species": "Amoonguss"},
            {"card_id": "vgc-farigiraf", "species": "Farigiraf"},
            {"card_id": "vgc-ursaluna", "species": "Ursaluna"},
            {"card_id": "vgc-torkoal", "species": "Torkoal"},
            {"card_id": "vgc-iron-hands", "species": "Iron Hands"},
            {"card_id": "vgc-whimsicott", "species": "Whimsicott"},
        ]
        self.assertEqual(
            battle_action(_draft_state(cards, ["Pelipper"]))["action"]["card_id"],
            "vgc-archaludon",
        )
        self.assertEqual(
            battle_action(_draft_state(cards, ["Pelipper", "Archaludon", "Basculegion", "Amoonguss"]))["action"]["card_id"],
            "vgc-whimsicott",
        )
        broken = [card for card in cards if card["species"] != "Archaludon"]
        self.assertEqual(battle_action(_draft_state(broken, []))["action"]["card_id"], "vgc-farigiraf")

    def test_core_members_are_drafted_before_the_rest_of_the_team(self):
        use_squads([{
            "rank": 1,
            "framework": "Armor Tail Trick Room",
            "pokemon": ["Ursaluna", "Torkoal", "Farigiraf", "Iron Hands"],
            "core": ["Farigiraf", "Ursaluna"],
            "description": "",
        }])
        use_draft_prior({
            "pokemon": {"ursaluna": {"name": "Ursaluna", "games": 9000, "win_rate": 0.9}},
            "pairs": {},
        })
        cards = [
            {"card_id": "vgc-ursaluna", "species": "Ursaluna"},
            {"card_id": "vgc-torkoal", "species": "Torkoal"},
            {"card_id": "vgc-farigiraf", "species": "Farigiraf"},
            {"card_id": "vgc-iron-hands", "species": "Iron Hands"},
        ]
        first = battle_action(_draft_state(cards, []))
        self.assertEqual(first["action"]["card_id"], "vgc-farigiraf")
        self.assertIn("Prioritizing Armor Tail Trick Room", first["draft_plan"])
        self.assertIn("Core: Farigiraf, Ursaluna", first["draft_plan"])
        second = battle_action(_draft_state(cards, ["Farigiraf"]))
        self.assertEqual(second["action"]["card_id"], "vgc-ursaluna")
        self.assertIn("Staying on Armor Tail Trick Room", second["draft_plan"])

    def test_an_opponents_pick_switches_the_team_and_says_so(self):
        use_squads([
            {
                "rank": 1,
                "framework": "Rain",
                "pokemon": ["Pelipper", "Archaludon", "Basculegion", "Amoonguss"],
                "core": ["Pelipper", "Archaludon", "Basculegion"],
                "description": "",
            },
            {
                "rank": 2,
                "framework": "Armor Tail Trick Room",
                "pokemon": ["Farigiraf", "Ursaluna", "Iron Hands", "Torkoal"],
                "core": ["Farigiraf", "Ursaluna"],
                "description": "",
            },
        ])
        cards = [
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
            {"card_id": "vgc-amoonguss", "species": "Amoonguss"},
            {"card_id": "vgc-farigiraf", "species": "Farigiraf"},
            {"card_id": "vgc-ursaluna", "species": "Ursaluna"},
            {"card_id": "vgc-iron-hands", "species": "Iron Hands"},
            {"card_id": "vgc-torkoal", "species": "Torkoal"},
        ]
        battle_action(_draft_state(cards, []))
        kept = [card for card in cards if card["species"] in {"Pelipper", "Farigiraf", "Ursaluna", "Iron Hands", "Torkoal"}]
        state = _draft_state(kept, ["Pelipper"])
        state["observation"]["rosters"]["them"] = [{"species": "Archaludon"}]
        decision = battle_action(state)
        self.assertEqual(decision["action"]["card_id"], "vgc-farigiraf")
        self.assertIn("Opponent took Archaludon", decision["draft_plan"])
        self.assertIn("Switching to Armor Tail Trick Room", decision["draft_plan"])

    def test_a_sniped_pelipper_closes_rain_even_with_both_attackers_left(self):
        use_squads(None)
        cards = [
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
            {"card_id": "vgc-amoonguss", "species": "Amoonguss"},
            {"card_id": "vgc-farigiraf", "species": "Farigiraf"},
            {"card_id": "vgc-ursaluna", "species": "Ursaluna"},
            {"card_id": "vgc-iron-hands", "species": "Iron Hands"},
            {"card_id": "vgc-torkoal", "species": "Torkoal"},
        ]
        left = [card for card in cards if card["species"] != "Pelipper"]
        opening = _draft_state(left, [])
        opening["session_id"] = "pelipper-gone"
        opening["observation"]["rosters"]["them"] = [{"species": "Pelipper"}]
        first = battle_action(opening)
        self.assertEqual(first["action"]["card_id"], "vgc-farigiraf")
        self.assertIn("Prioritizing Armor Tail Trick Room", first["draft_plan"])

        battle_action(_draft_state(cards, ["Archaludon"]))
        state = _draft_state(left, ["Archaludon"])
        state["observation"]["rosters"]["them"] = [{"species": "Pelipper"}]
        decision = battle_action(state)
        self.assertEqual(decision["action"]["card_id"], "vgc-farigiraf")
        self.assertIn("Opponent took Pelipper", decision["draft_plan"])
        self.assertIn("Switching to Armor Tail Trick Room", decision["draft_plan"])
        self.assertNotIn("Staying on Rain", decision["draft_plan"])

    def test_rain_attackers_are_not_taken_when_pelipper_is_gone(self):
        use_squads(None)
        cards = [
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
            {"card_id": "vgc-amoonguss", "species": "Amoonguss"},
            {"card_id": "vgc-tornadus", "species": "Tornadus"},
            {"card_id": "vgc-whimsicott", "species": "Whimsicott"},
        ]
        state = _draft_state(cards, [])
        state["session_id"] = "no-pelipper"
        state["observation"]["rosters"]["them"] = [{"species": "Pelipper"}]
        decision = battle_action(state)
        self.assertNotIn(decision["action"]["card_id"], {"vgc-archaludon", "vgc-basculegion"})
        self.assertNotIn("Prioritizing Rain", decision["draft_plan"])
        self.assertNotIn("Staying on Rain", decision["draft_plan"])

        only_rain = [card for card in cards if card["species"] in {"Archaludon", "Basculegion"}]
        fallback = _draft_state(only_rain, [])
        fallback["session_id"] = "only-rain-left"
        fallback["observation"]["rosters"]["them"] = [{"species": "Pelipper"}]
        taken = battle_action(fallback)
        self.assertIn(taken["action"]["card_id"], {"vgc-archaludon", "vgc-basculegion"})

    def test_pelipper_is_not_taken_when_the_rain_attackers_are_gone(self):
        use_squads(None)
        use_draft_prior({
            "pokemon": {
                "pelipper": {"name": "Pelipper", "games": 5000, "win_rate": 0.6},
                "incineroar": {"name": "Incineroar", "games": 20, "win_rate": 0.4},
                "snorlax": {"name": "Snorlax", "games": 20, "win_rate": 0.4},
            },
            "pairs": {},
        })
        cards = [
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-incineroar", "species": "Incineroar"},
            {"card_id": "vgc-snorlax", "species": "Snorlax"},
        ]
        decision = battle_action(_draft_state(cards, []))
        self.assertNotEqual(decision["action"]["card_id"], "vgc-pelipper")
        with_attacker = cards + [{"card_id": "vgc-archaludon", "species": "Archaludon"}]
        opened = battle_action(_draft_state(with_attacker, []))
        self.assertEqual(opened["action"]["card_id"], "vgc-pelipper")

    def test_a_setter_alone_keeps_its_mode(self):
        from battle_agent import _battle_plan, _score_status

        use_squads(None)
        cards = [
            {"card_id": "vgc-farigiraf", "species": "Farigiraf"},
            {"card_id": "vgc-incineroar", "species": "Incineroar"},
            {"card_id": "vgc-snorlax", "species": "Snorlax"},
        ]
        first = battle_action(_draft_state(cards, []))
        self.assertEqual(first["action"]["card_id"], "vgc-farigiraf")
        self.assertIn("Trick Room", first["draft_plan"])
        self.assertNotIn("No listed team", first["draft_plan"])
        remaining = [card for card in cards if card["species"] != "Farigiraf"]
        second = battle_action(_draft_state(remaining, ["Farigiraf"]))
        self.assertNotEqual(second["action"]["card_id"], "vgc-farigiraf")
        self.assertIn("Staying on", second["draft_plan"])
        self.assertIn("Trick Room", second["draft_plan"])
        self.assertNotIn("No listed team", second["draft_plan"])
        observation = {
            "turn": 1,
            "your_roster": [
                {"species": "Farigiraf"},
                {"species": "Incineroar"},
                {"species": "Snorlax"},
                {"species": "Magikarp"},
            ],
            "active_pokemon": [mon("farigiraf", ["normal", "psychic"], spe=60)],
            "opponent_active_pokemon": [mon("fluttermane", ["ghost", "fairy"], spe=135)],
        }
        self.assertEqual(_battle_plan(observation)["mode"], "trickroom")
        room = {"move_id": "trickroom", "base_power": 0, "accuracy": 1, "priority": -7, "move_type": "psychic"}
        self.assertGreater(
            _score_status(room, observation["active_pokemon"][0], observation["opponent_active_pokemon"], observation),
            400,
        )

    def test_filler_picks_use_the_mode(self):
        from battle_agent import _mode_fit

        use_squads(None)
        use_known_sets({"venusaur": {"ability": "Overgrow", "item": "", "moves": ["Solar Beam", "Sludge Bomb"]}})
        use_draft_prior({
            "pokemon": {
                "dragapult": {"name": "Dragapult", "games": 200, "win_rate": 0.55},
                "mudsdale": {"name": "Mudsdale", "games": 20, "win_rate": 0.4},
                "garchomp": {"name": "Garchomp", "games": 20, "win_rate": 0.4},
                "golduck": {"name": "Golduck", "games": 20, "win_rate": 0.4},
                "charizard": {"name": "Charizard", "games": 20, "win_rate": 0.4},
                "excadrill": {"name": "Excadrill", "games": 20, "win_rate": 0.4},
            },
            "pairs": {},
        })
        star = {"card_id": "vgc-dragapult", "species": "Dragapult"}

        def pick(owned, other):
            state = _draft_state([star, other], owned)
            state["session_id"] = "mode-fit-" + "-".join(owned)
            return battle_action(state)["action"]["card_id"]

        self.assertEqual(pick(["Farigiraf"], {"card_id": "vgc-mudsdale", "species": "Mudsdale"}), "vgc-mudsdale")
        self.assertEqual(pick(["Tornadus"], {"card_id": "vgc-garchomp", "species": "Garchomp"}), "vgc-garchomp")
        self.assertEqual(
            pick(["Pelipper", "Archaludon"], {"card_id": "vgc-golduck", "species": "Golduck"}),
            "vgc-golduck",
        )
        self.assertEqual(pick(["Torkoal"], {"card_id": "vgc-charizard", "species": "Charizard"}), "vgc-charizard")
        self.assertEqual(pick(["Tyranitar"], {"card_id": "vgc-excadrill", "species": "Excadrill"}), "vgc-excadrill")
        self.assertGreaterEqual(_mode_fit("venusaur", "sun"), 2500)
        use_known_sets(None)

    def test_a_lone_setter_does_not_set_trick_room_for_a_slower_team(self):
        from battle_agent import _score_status

        use_squads(None)
        setter = mon("farigiraf", ["normal", "psychic"], spa=90, spe=60)
        setter["moves"] = ["Trick Room", "Psychic"]
        fast = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        fast["moves"] = ["Moonblast"]
        slow = mon("torkoal", ["fire"], spa=130, spe=20)
        slow["moves"] = ["Eruption"]
        other = mon("ursaluna", ["ground", "normal"], atk=140, spe=50)
        other["moves"] = ["Facade"]
        room = {"move_id": "trickroom", "base_power": 0, "accuracy": 1, "priority": -7, "move_type": "psychic"}
        helps_them = {
            "turn": 1,
            "your_roster": [setter, fast],
            "active_pokemon": [setter, fast],
            "opponent_team": [slow, other],
            "opponent_active_pokemon": [slow, other],
        }
        self.assertLess(_score_status(room, setter, [slow, other], helps_them), 0)
        our_slow = mon("kingambit", ["dark", "steel"], atk=135, spe=50)
        our_slow["moves"] = ["Kowtow Cleave"]
        their_fast = mon("chienpao", ["dark", "ice"], atk=120, spe=135)
        their_fast["moves"] = ["Icicle Crash"]
        helps_us = {
            "turn": 1,
            "your_roster": [setter, slow, our_slow],
            "active_pokemon": [setter, slow],
            "opponent_team": [their_fast, fast],
            "opponent_active_pokemon": [their_fast, fast],
        }
        self.assertGreater(_score_status(room, setter, [their_fast, fast], helps_us), 400)

    def test_a_shell_is_drafted_when_its_fourth_piece_is_not_in_the_pool(self):
        use_squads(None)
        use_draft_prior({
            "pokemon": {"whimsicott": {"name": "Whimsicott", "games": 9000, "win_rate": 0.9}},
            "pairs": {},
        })
        cards = [
            {"card_id": "vgc-whimsicott", "species": "Whimsicott"},
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
        ]
        decision = battle_action(_draft_state(cards, []))
        self.assertEqual(decision["action"]["card_id"], "vgc-pelipper")
        self.assertIn("Prioritizing Rain", decision["draft_plan"])
        self.assertNotIn("No listed team", decision["draft_plan"])

    def test_a_finished_team_names_the_next_open_team(self):
        use_squads([
            {
                "rank": 1,
                "framework": "Rain",
                "pokemon": ["Pelipper", "Archaludon", "Basculegion", "Amoonguss"],
                "core": ["Pelipper", "Archaludon", "Basculegion"],
                "description": "",
            },
            {
                "rank": 2,
                "framework": "Rain Tailwind",
                "pokemon": ["Pelipper", "Archaludon", "Basculegion", "Tornadus"],
                "core": ["Pelipper", "Archaludon", "Basculegion"],
                "description": "",
            },
        ])
        cards = [
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
            {"card_id": "vgc-amoonguss", "species": "Amoonguss"},
            {"card_id": "vgc-tornadus", "species": "Tornadus"},
        ]
        battle_action(_draft_state(cards, []))
        decision = battle_action(_draft_state(
            cards, ["Pelipper", "Archaludon", "Basculegion", "Amoonguss"],
        ))
        self.assertEqual(decision["action"]["card_id"], "vgc-tornadus")
        self.assertIn("Rain is complete", decision["draft_plan"])
        self.assertIn("Next open team is Rain Tailwind", decision["draft_plan"])
        self.assertNotIn("cannot be finished", decision["draft_plan"])

    def test_a_missing_support_uses_the_next_row_of_the_same_shell(self):
        use_squads(None)
        cards = [
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-basculegion", "species": "Basculegion"},
            {"card_id": "vgc-indeedee-f", "species": "Indeedee-F"},
            {"card_id": "vgc-farigiraf", "species": "Farigiraf"},
        ]
        owned = ["Pelipper", "Archaludon", "Basculegion"]
        decision = battle_action(_draft_state(cards, owned))
        self.assertEqual(decision["action"]["card_id"], "vgc-indeedee-f")
        self.assertIn("Rain Indeedee", decision["draft_plan"])

    def test_a_missing_rain_attacker_keeps_the_rain_shell(self):
        use_squads(None)
        cards = [
            {"card_id": "vgc-pelipper", "species": "Pelipper"},
            {"card_id": "vgc-archaludon", "species": "Archaludon"},
            {"card_id": "vgc-urshifu", "species": "Urshifu-Rapid-Strike"},
            {"card_id": "vgc-amoonguss", "species": "Amoonguss"},
            {"card_id": "vgc-farigiraf", "species": "Farigiraf"},
        ]
        decision = battle_action(_draft_state(cards, ["Pelipper", "Archaludon"]))
        self.assertEqual(decision["action"]["card_id"], "vgc-urshifu")
        self.assertIn("Rain Urshifu", decision["draft_plan"])

    def test_a_missing_slow_attacker_uses_the_next_trick_room_row(self):
        use_squads(None)
        cards = [
            {"card_id": "vgc-farigiraf", "species": "Farigiraf"},
            {"card_id": "vgc-torkoal", "species": "Torkoal"},
            {"card_id": "vgc-iron-hands", "species": "Iron Hands"},
            {"card_id": "vgc-kingambit", "species": "Kingambit"},
            {"card_id": "vgc-hatterene", "species": "Hatterene"},
        ]
        decision = battle_action(_draft_state(cards, ["Farigiraf"]))
        self.assertEqual(decision["action"]["card_id"], "vgc-torkoal")
        self.assertIn("Farigiraf Trick Room", decision["draft_plan"])

    def test_a_flex_row_name_still_selects_its_mode(self):
        from battle_agent import _framework_mode

        self.assertEqual(_framework_mode("Sun Kingambit"), "sun")
        self.assertEqual(_framework_mode("Sand Tailwind"), "sand")
        self.assertEqual(_framework_mode("Rain Whimsicott Tailwind"), "rain")
        self.assertEqual(_framework_mode("Indeedee Trick Room Hands"), "trickroom")
        self.assertEqual(_framework_mode("Tailwind Whimsicott"), "tailwind")

    def test_a_core_piece_stays_in_while_its_setup_is_down(self):
        from battle_agent import _setup_switch_penalty

        use_squads([{
            "rank": 1,
            "framework": "Indeedee Trick Room",
            "pokemon": ["Hatterene", "Indeedee-F", "Torkoal", "Ursaluna"],
            "core": ["Hatterene", "Indeedee-F"],
            "description": "",
        }])
        observation = {
            "turn": 1,
            "your_roster": [
                {"species": "Hatterene"},
                {"species": "Indeedee-F"},
                {"species": "Torkoal"},
                {"species": "Ursaluna"},
            ],
        }
        indeedee = {"species": "Indeedee-F", "current_hp": 100, "max_hp": 100}
        ursaluna = {"species": "Ursaluna"}
        self.assertGreaterEqual(_setup_switch_penalty(indeedee, ursaluna, observation), 1000)
        self.assertEqual(_setup_switch_penalty(indeedee, {"species": "Hatterene"}, observation), 0)
        hurt = {"species": "Indeedee-F", "current_hp": 20, "max_hp": 100}
        self.assertEqual(_setup_switch_penalty(hurt, ursaluna, observation), 0)

    def test_a_listed_team_is_brought_and_leads_its_setter(self):
        use_squads([{
            "rank": 1,
            "framework": "Rain",
            "pokemon": ["Pelipper", "Archaludon", "Basculegion", "Amoonguss"],
            "core": ["Pelipper", "Archaludon", "Basculegion"],
            "description": "",
        }])
        names = ["pelipper", "archaludon", "basculegion", "amoonguss", "snorlax", "blissey"]
        roster = [mon(name, ["normal"]) for name in names]
        action = choose_lineup(
            {"your_roster": roster, "opponent_roster": [mon("incineroar", ["fire", "dark"])]},
            {"roster": names},
        )
        self.assertEqual(set(action["bring"]), {"pelipper", "archaludon", "basculegion", "amoonguss"})
        self.assertIn("pelipper", action["leads"])

    def test_a_finished_tailwind_core_leads_tornadus(self):
        use_squads(None)
        names = ["Tornadus", "Chien-Pao", "Dragonite", "Incineroar", "Amoonguss", "Garchomp"]
        roster = []
        for name in names:
            card = {"species": name}
            if name == "Tornadus":
                card["ability"] = "Prankster"
                card["moves"] = ["Tailwind", "Bleakwind Storm"]
            if name == "Dragonite":
                card["ability"] = "Multiscale"
                card["moves"] = ["Extreme Speed", "Tailwind"]
            roster.append(card)
        action = choose_lineup(
            {"your_roster": roster, "opponent_roster": [{"species": "Incineroar"}, {"species": "Rillaboom"}]},
            {"roster": names},
        )
        self.assertIn("Tornadus", action["bring"])
        self.assertIn("Tornadus", action["leads"])
        self.assertNotIn("Dragonite", action["bring"])

    def test_sand_and_rain_tailwind_lead_the_tailwind_user(self):
        use_squads(None)
        sand = ["Tyranitar", "Garchomp", "Gholdengo", "Talonflame", "Incineroar", "Amoonguss"]
        sand_roster = []
        for name in sand:
            card = {"species": name}
            if name == "Talonflame":
                card["ability"] = "Gale Wings"
                card["moves"] = ["Tailwind", "Brave Bird"]
            sand_roster.append(card)
        sand_leads = choose_lineup(
            {"your_roster": sand_roster, "opponent_roster": [{"species": "Pelipper"}]},
            {"roster": sand},
        )["leads"]
        self.assertEqual(set(sand_leads), {"Talonflame", "Tyranitar"})

        rain = ["Pelipper", "Archaludon", "Basculegion", "Tornadus", "Incineroar", "Snorlax"]
        rain_roster = []
        for name in rain:
            card = {"species": name}
            if name == "Tornadus":
                card["ability"] = "Prankster"
                card["moves"] = ["Tailwind", "Bleakwind Storm"]
            rain_roster.append(card)
        rain_leads = choose_lineup(
            {"your_roster": rain_roster, "opponent_roster": [{"species": "Incineroar"}]},
            {"roster": rain},
        )["leads"]
        self.assertEqual(set(rain_leads), {"Tornadus", "Pelipper"})

    def test_a_trick_room_team_leads_torkoal_with_the_setter(self):
        use_squads([{
            "rank": 1,
            "framework": "Indeedee Trick Room",
            "pokemon": ["Hatterene", "Indeedee-F", "Torkoal", "Ursaluna"],
            "core": ["Hatterene", "Indeedee-F"],
            "description": "",
        }])
        roster = []
        for name in ["Hatterene", "Indeedee-F", "Torkoal", "Ursaluna", "Snorlax", "Blissey"]:
            card = {"species": name}
            if name == "Indeedee-F":
                card["moves"] = ["Follow Me", "Helping Hand"]
            if name == "Hatterene":
                card["moves"] = ["Trick Room", "Psychic"]
            if name == "Torkoal":
                card["moves"] = ["Eruption", "Protect"]
                card["ability"] = "Drought"
            roster.append(card)
        action = choose_lineup(
            {"your_roster": roster, "opponent_roster": [{"species": "Incineroar"}]},
            {"roster": [card["species"] for card in roster]},
        )
        self.assertEqual(set(action["leads"]), {"Hatterene", "Ursaluna"})
        self.assertNotIn("Torkoal", action["bring"])
        self.assertNotIn("Indeedee-F", action["bring"])

    def test_a_trick_room_four_brings_the_slow_attackers(self):
        use_squads(None)

        def card(species, types, spe, moves):
            built = mon(species, types, spe=spe)
            built["moves"] = moves
            return built

        roster = [
            card("Hatterene", ["psychic", "fairy"], 29, ["Trick Room", "Dazzling Gleam"]),
            card("Indeedee-F", ["psychic", "normal"], 85, ["Follow Me", "Helping Hand", "Dazzling Gleam"]),
            card("Iron Hands", ["fighting", "electric"], 50, ["Close Combat", "Wild Charge"]),
            card("Dondozo", ["water"], 35, ["Wave Crash", "Earthquake"]),
            card("Chien-Pao", ["dark", "ice"], 135, ["Icicle Crash", "Sucker Punch"]),
            card("Iron Bundle", ["ice", "water"], 136, ["Freeze-Dry", "Hydro Pump"]),
        ]
        foes = [
            card("Tyranitar", ["rock", "dark"], 61, ["Rock Slide", "Knock Off"]),
            card("Garchomp", ["dragon", "ground"], 102, ["Earthquake", "Rock Slide"]),
            card("Tornadus", ["flying"], 111, ["Bleakwind Storm", "Tailwind"]),
            card("Incineroar", ["fire", "dark"], 60, ["Flare Blitz", "Knock Off"]),
            card("Rillaboom", ["grass"], 85, ["Wood Hammer", "Grassy Glide"]),
            card("Amoonguss", ["grass", "poison"], 30, ["Pollen Puff", "Sludge Bomb"]),
        ]
        action = choose_lineup(
            {"your_roster": roster, "opponent_roster": foes},
            {"roster": [entry["species"] for entry in roster]},
        )
        self.assertEqual(set(action["bring"]), {"Hatterene", "Iron Hands", "Dondozo", "Iron Bundle"})
        self.assertIn("Hatterene", action["leads"])
        self.assertNotIn("Indeedee-F", action["bring"])

    def test_a_finished_trick_room_core_does_not_set_room_for_fast_attackers(self):
        from battle_agent import _score_status

        use_squads(None)
        setter = mon("hatterene", ["psychic", "fairy"], spa=136, spe=29)
        setter["moves"] = ["Trick Room", "Dazzling Gleam"]
        indeedee = mon("indeedeef", ["psychic", "normal"], spa=105, spe=85)
        indeedee["moves"] = ["Follow Me", "Helping Hand", "Dazzling Gleam"]
        pao = mon("chienpao", ["dark", "ice"], atk=120, spe=135)
        pao["moves"] = ["Icicle Crash", "Sucker Punch"]
        bundle = mon("ironbundle", ["ice", "water"], spa=124, spe=136)
        bundle["moves"] = ["Freeze-Dry", "Hydro Pump"]
        hands = mon("ironhands", ["fighting", "electric"], atk=140, spe=50)
        hands["moves"] = ["Close Combat", "Wild Charge"]
        dozo = mon("dondozo", ["water"], atk=100, spe=35)
        dozo["base_stats"]["def"] = 115
        dozo["base_stats"]["hp"] = 150
        dozo["moves"] = ["Wave Crash", "Earthquake"]
        sand = [
            mon("tyranitar", ["rock", "dark"], atk=134, spe=61),
            mon("garchomp", ["dragon", "ground"], atk=130, spe=102),
            mon("incineroar", ["fire", "dark"], atk=115, spe=60),
            mon("rillaboom", ["grass"], atk=125, spe=85),
        ]
        for foe, moves in zip(sand, (["Rock Slide"], ["Earthquake"], ["Flare Blitz"], ["Wood Hammer"])):
            foe["moves"] = moves
        room = {"move_id": "trickroom", "base_power": 0, "accuracy": 1, "priority": -7, "move_type": "psychic"}
        fast = {
            "turn": 1,
            "your_roster": [setter, indeedee, pao, bundle],
            "active_pokemon": [setter, indeedee],
            "opponent_team": sand,
            "opponent_active_pokemon": sand[:2],
        }
        slow = {
            "turn": 1,
            "your_roster": [setter, indeedee, hands, dozo],
            "active_pokemon": [setter, indeedee],
            "opponent_team": sand,
            "opponent_active_pokemon": sand[:2],
        }
        self.assertLess(_score_status(room, setter, sand[:2], fast), 0)
        self.assertGreater(_score_status(room, setter, sand[:2], slow), 400)

    def test_an_opposing_archaludon_is_drafted_against_with_a_special_attacker(self):
        use_squads([])
        use_known_sets({
            "chiyu": {
                "species": "Chi-Yu", "ability": "Beads of Ruin", "item": "Choice Specs",
                "moves": ["Overheat", "Heat Wave", "Dark Pulse"],
                "types": ["dark", "fire"],
                "base_stats": {"hp": 55, "atk": 80, "def": 80, "spa": 135, "spd": 120, "spe": 100},
            },
            "garchomp": {
                "species": "Garchomp", "ability": "Rough Skin", "item": "Life Orb",
                "moves": ["Earthquake", "Dragon Claw", "Rock Slide"],
                "types": ["dragon", "ground"],
                "base_stats": {"hp": 108, "atk": 130, "def": 95, "spa": 80, "spd": 85, "spe": 102},
            },
        })
        use_draft_prior({
            "pokemon": {
                "chiyu": {"name": "Chi-Yu", "games": 5, "win_rate": 0.4},
                "garchomp": {"name": "Garchomp", "games": 4000, "win_rate": 0.6},
            },
            "pairs": {},
        })
        state = _draft_state(
            [
                {"card_id": "vgc-garchomp", "species": "Garchomp"},
                {"card_id": "vgc-chi-yu", "species": "Chi-Yu"},
            ],
            [],
        )
        state["observation"]["rosters"]["them"] = [{"species": "Archaludon"}]
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-chi-yu")

    def test_the_mode_setter_comes_before_the_archaludon_answer(self):
        use_squads(None)
        use_known_sets({
            "chiyu": {
                "species": "Chi-Yu", "ability": "Beads of Ruin", "item": "Choice Specs",
                "moves": ["Overheat"], "types": ["dark", "fire"],
                "base_stats": {"hp": 55, "atk": 80, "def": 80, "spa": 135, "spd": 120, "spe": 100},
            },
            "pelipper": {
                "species": "Pelipper", "ability": "Drizzle", "item": "Focus Sash",
                "moves": ["Hurricane", "Weather Ball"], "types": ["water", "flying"],
                "base_stats": {"hp": 60, "atk": 50, "def": 100, "spa": 95, "spd": 70, "spe": 65},
            },
            "basculegion": {
                "species": "Basculegion", "ability": "Swift Swim", "item": "Choice Band",
                "moves": ["Wave Crash", "Aqua Jet"], "types": ["water", "ghost"],
                "base_stats": {"hp": 120, "atk": 112, "def": 65, "spa": 80, "spd": 75, "spe": 78},
            },
        })
        use_draft_prior({"pokemon": {}, "pairs": {}})
        opening = _draft_state(
            [
                {"card_id": "vgc-pelipper", "species": "Pelipper"},
                {"card_id": "vgc-basculegion", "species": "Basculegion"},
                {"card_id": "vgc-chi-yu", "species": "Chi-Yu"},
            ],
            [],
        )
        opening["observation"]["rosters"]["them"] = [{"species": "Archaludon"}]
        first = battle_action(opening)
        self.assertEqual(first["action"]["card_id"], "vgc-pelipper")
        follow = _draft_state(
            [
                {"card_id": "vgc-basculegion", "species": "Basculegion"},
                {"card_id": "vgc-chi-yu", "species": "Chi-Yu"},
            ],
            ["Pelipper"],
        )
        follow["observation"]["rosters"]["them"] = [{"species": "Archaludon"}]
        second = battle_action(follow)
        self.assertEqual(second["action"]["card_id"], "vgc-chi-yu")

    def test_an_owned_archaludon_answer_does_not_replace_the_next_core_piece(self):
        use_squads(None)
        use_known_sets({
            "chiyu": {
                "species": "Chi-Yu", "ability": "Beads of Ruin", "item": "Choice Specs",
                "moves": ["Overheat"], "types": ["dark", "fire"],
                "base_stats": {"hp": 55, "atk": 80, "def": 80, "spa": 135, "spd": 120, "spe": 100},
            },
            "basculegion": {
                "species": "Basculegion", "ability": "Swift Swim", "item": "Choice Band",
                "moves": ["Wave Crash"], "types": ["water", "ghost"],
                "base_stats": {"hp": 120, "atk": 112, "def": 65, "spa": 80, "spd": 75, "spe": 78},
            },
            "incineroar": {
                "species": "Incineroar", "ability": "Intimidate", "item": "Safety Goggles",
                "moves": ["Flare Blitz", "Knock Off"], "types": ["fire", "dark"],
                "base_stats": {"hp": 95, "atk": 115, "def": 90, "spa": 80, "spd": 90, "spe": 60},
            },
        })
        use_draft_prior({"pokemon": {}, "pairs": {}})
        state = _draft_state(
            [
                {"card_id": "vgc-incineroar", "species": "Incineroar"},
                {"card_id": "vgc-basculegion", "species": "Basculegion"},
            ],
            ["Pelipper", "Chi-Yu"],
        )
        state["observation"]["rosters"]["them"] = [{"species": "Archaludon"}]
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-basculegion")

    def test_a_trick_room_team_sets_room_before_it_attacks(self):
        from battle_agent import _score_status

        use_squads([{
            "rank": 1,
            "framework": "Armor Tail Trick Room",
            "pokemon": ["Farigiraf", "Ursaluna", "Iron Hands", "Torkoal"],
            "core": ["Farigiraf", "Ursaluna"],
            "description": "",
        }])
        user = mon("farigiraf", ["normal", "psychic"], spe=60)
        foe = mon("incineroar", ["fire", "dark"], spe=60)
        observation = {
            "turn": 1,
            "your_roster": [
                {"species": "Farigiraf"},
                {"species": "Ursaluna"},
                {"species": "Iron Hands"},
                {"species": "Torkoal"},
            ],
            "active_pokemon": [user, mon("ursaluna", ["ground", "normal"])],
            "opponent_active_pokemon": [foe],
        }
        room = {"move_id": "trickroom", "base_power": 0, "accuracy": 1, "priority": -7, "move_type": "psychic"}
        wind = dict(room, move_id="tailwind", priority=0)
        redirect = dict(room, move_id="followme", priority=2)
        self.assertGreater(_score_status(room, user, [foe], observation), 400)
        self.assertLess(_score_status(wind, user, [foe], observation), 0)
        self.assertGreater(_score_status(redirect, user, [foe], observation), 300)
        bare = dict(observation)
        bare.pop("your_roster")
        bare["active_pokemon"] = [mon("incineroar", ["fire", "dark"]), mon("snorlax", ["normal"])]
        self.assertLess(_score_status(room, bare["active_pokemon"][0], [foe], bare), 50)


def _draft_state(cards: list[dict], owned: list[str]) -> dict:
    return {
        "session_id": "game-1",
        "state_version": 2,
        "phase": "draft",
        "current_actor": {"agent_id": "us"},
        "observation": {
            "current_seat": "us",
            "available_cards": cards,
            "rosters": {"us": [{"species": name} for name in owned]},
        },
        "legal_actions": {
            "actions": [
                {
                    "action_id": f"draft_pick:{card['card_id']}",
                    "input": {"action": {"type": "draft_pick", "card_id": card["card_id"]}},
                }
                for card in cards
            ]
        },
    }



def _check_turn() -> tuple[dict, dict]:
    decision = {
        "action": {
            "type": "doubles_turn",
            "slot_0": {"type": "move", "move_id": "fakeout", "target": 1},
            "slot_1": {"type": "pass"},
        },
        "reasoning_summary": "Slot A uses fakeout at target 1. Slot B passes.",
    }
    state = {
        "phase": "moving",
        "session_id": "check-test",
        "observation": {
            "turn": 4,
            "active_pokemon": [{"species": "Incineroar", "current_hp": 80, "max_hp": 100}],
            "opponent_active_pokemon": [{"species": "Flutter Mane"}, {"fainted": True}],
        },
        "legal_actions": {
            "actions": [{
                "input": {
                    "action": {
                        "type": "doubles_turn",
                        "slots": [
                            {"slot": 0, "options": [
                                {"type": "move", "move_id": "fakeout", "targets": [1]},
                                {"type": "move", "move_id": "knockoff", "targets": [1]},
                            ]},
                            {"slot": 1, "options": [{"type": "pass"}]},
                        ],
                    }
                }
            }]
        },
    }
    return decision, state


class DamageRuleTests(unittest.TestCase):
    def setUp(self):
        use_dataset(None)
        use_known_sets(None)

    def test_freeze_dry_is_super_effective_into_water(self):
        from battle_agent import _hit_fraction

        user = mon("glaceon", ["ice"], spa=130)
        foe = mon("milotic", ["water"])
        ice_beam = _hit_fraction(user, foe, "ice", "special", 70, 1, {}, None, move_id="icebeam")
        freeze_dry = _hit_fraction(user, foe, "ice", "special", 70, 1, {}, None, move_id="freezedry")
        self.assertAlmostEqual(freeze_dry / ice_beam, 4.0)

    def test_weather_ball_takes_the_weather_type(self):
        from battle_agent import _hit_fraction

        pelipper = mon("pelipper", ["water", "flying"], spa=95)
        ghost = mon("gholdengo", ["steel", "ghost"])
        calm = _hit_fraction(pelipper, ghost, "normal", "special", 50, 1, {}, None, move_id="weatherball")
        rain = _hit_fraction(pelipper, ghost, "normal", "special", 50, 1, {"weather": "RainDance"}, None, move_id="weatherball")
        self.assertEqual(calm, 0)
        self.assertGreater(rain, 0)

    def test_pixilate_turns_normal_moves_fairy(self):
        from battle_agent import _hit_fraction

        sylveon = mon("sylveon", ["fairy"], spa=110)
        dragon = mon("garchomp", ["dragon", "ground"])
        plain = _hit_fraction(sylveon, dragon, "normal", "special", 90, 1, {}, None, move_id="hypervoice")
        sylveon["ability"] = "Pixilate"
        boosted = _hit_fraction(sylveon, dragon, "normal", "special", 90, 1, {}, None, move_id="hypervoice")
        # 1.2x power, Fairy STAB, and 2x into Dragon.
        self.assertGreater(boosted, plain * 3)

    def test_half_hp_moves_respect_type_immunity(self):
        from battle_agent import _hit_fraction

        user = mon("dudunsparce", ["normal"])
        ghost = mon("gengar", ["ghost", "poison"])
        target = mon("incineroar", ["fire", "dark"])
        self.assertEqual(_hit_fraction(user, ghost, "normal", "physical", 0, 1, {}, None, move_id="superfang"), 0)
        self.assertEqual(_hit_fraction(user, target, "normal", "physical", 0, 1, {}, None, move_id="superfang"), 0.5)

    def test_intimidate_is_counted_once(self):
        from battle_agent import _hit_fraction

        attacker = mon("rillaboom", ["grass"], atk=125)
        plain = mon("incineroar", ["fire", "dark"])
        intimidator = mon("incineroar", ["fire", "dark"])
        intimidator["ability"] = "Intimidate"

        def hit(defender, **extra):
            return _hit_fraction(attacker, defender, "normal", "physical", 80, 1, {}, None, **extra)

        base = hit(plain)
        assumed = hit(intimidator)
        self.assertLess(assumed, base)
        self.assertAlmostEqual(hit(intimidator, allied=True), base)
        attacker["boosts"] = {"atk": -1}
        self.assertAlmostEqual(hit(intimidator), assumed)
        # Reported stages without a drop, for example after Clear Amulet.
        attacker["boosts"] = {}
        self.assertAlmostEqual(hit(intimidator), base)

    def test_a_knockout_is_judged_on_a_hit_that_lands(self):
        from battle_agent import _damaging_hit

        attacker = mon("garchomp", ["dragon", "ground"], atk=130)
        foe = mon("charizard", ["fire", "flying"])
        shaky = {"id": "rockslide", "type": "rock", "category": "physical", "base_power": 75, "accuracy": 0.5}
        sure = dict(shaky, accuracy=1.0)
        self.assertAlmostEqual(_damaging_hit(attacker, foe, shaky, {}), _damaging_hit(attacker, foe, sure, {}))

    def test_friendly_fire_skips_absorbers_and_moves_that_spare_the_partner(self):
        from battle_agent import _friendly_fire, _hit_fraction

        user = mon("palafin", ["water"], spa=100)
        absorber = mon("gastrodon", ["water", "ground"])
        absorber["ability"] = "Storm Drain"
        partner = mon("incineroar", ["fire", "dark"])

        def spread(move_id, move_type, power):
            info = {"move_id": move_id, "move_type": move_type, "category": "special", "base_power": power, "_actor": user}
            return {"kind": "move", "target": 0, "info": info}

        surf = spread("surf", "water", 90)
        self.assertEqual(_friendly_fire(surf, absorber, {}), 0)
        landed = _hit_fraction(user, partner, "water", "special", 90, 1, {}, None, move_id="surf", allied=True)
        splash = 0.75 * landed
        if splash < 0.30:
            self.assertAlmostEqual(_friendly_fire(surf, partner, {}), 100 * splash)
        else:
            self.assertGreater(_friendly_fire(surf, partner, {}), 100 * splash + 40)
        # Clanging Scales hits only the two foes.
        self.assertEqual(_friendly_fire(spread("clangingscales", "dragon", 110), partner, {}), 0)
        # A named foe slot does not stop Earthquake from hitting the partner.
        quake = spread("earthquake", "ground", 100)
        quake["info"]["category"] = "physical"
        quake["info"]["_actor"] = mon("garchomp", ["dragon", "ground"], atk=130)
        quake["target"] = 1
        self.assertGreater(_friendly_fire(quake, partner, {}), 100)


class SpeedControlTests(unittest.TestCase):
    def test_trick_room_is_not_clicked_while_it_is_up(self):
        from battle_agent import _score_status

        setter = mon("hatterene", ["psychic", "fairy"], spe=29)
        foes = [mon("fluttermane", ["ghost", "fairy"], spe=135), mon("rillaboom", ["grass"], spe=85)]
        info = {"move_id": "trickroom"}
        self.assertEqual(_score_status(info, setter, foes, {"turn": 2}), 42)
        self.assertLess(_score_status(info, setter, foes, {"turn": 2, "fields": ["Trick Room"]}), 0)
        # Ending Trick Room helps when every foe is slower than the user.
        fast = mon("fluttermane", ["ghost", "fairy"], spe=135)
        slow = [mon("torkoal", ["fire"], spe=20), mon("amoonguss", ["grass", "poison"], spe=30)]
        self.assertEqual(_score_status(info, fast, slow, {"turn": 2, "fields": ["Trick Room"]}), 42)
        self.assertEqual(_score_status({"move_id": "thunderwave"}, setter, foes, {"turn": 2, "fields": ["Trick Room"]}), 4)

    def test_farigiraf_does_not_undo_trick_room(self):
        from battle_agent import _OUR_TRICK_ROOM, _score_status

        use_squads([{
            "rank": 1,
            "framework": "Armor Tail Trick Room",
            "pokemon": ["Farigiraf", "Ursaluna", "Iron Hands", "Torkoal"],
            "core": ["Farigiraf", "Ursaluna"],
            "description": "",
        }])
        try:
            farigiraf = mon("farigiraf", ["normal", "psychic"], spa=110, spe=60)
            partner = mon("ursaluna", ["ground", "normal"], spe=50)
            foe = mon("incineroar", ["fire", "dark"], spe=60)
            observation = {
                "turn": 1,
                "_session_id": "farigiraf-room",
                "your_roster": [
                    {"species": "Farigiraf"},
                    {"species": "Ursaluna"},
                    {"species": "Iron Hands"},
                    {"species": "Torkoal"},
                ],
                "active_pokemon": [farigiraf, partner],
                "opponent_active_pokemon": [foe, {"fainted": True}],
            }
            template = {
                "type": "doubles_turn",
                "slots": [
                    {"slot": 0, "options": [
                        {"type": "move", "move_id": "trickroom", "move_type": "psychic", "category": "status", "base_power": 0, "priority": -7, "targets": [0]},
                        {"type": "move", "move_id": "psychic", "move_type": "psychic", "category": "special", "base_power": 90, "targets": [1]},
                    ]},
                    {"slot": 1, "options": [
                        {"type": "move", "move_id": "facade", "move_type": "normal", "category": "physical", "base_power": 70, "targets": [1]},
                    ]},
                ],
            }
            _OUR_TRICK_ROOM.pop("farigiraf-room", None)
            first = choose_doubles_turn(observation, template)
            self.assertEqual(first["slot_0"]["move_id"], "trickroom")
            observation["turn"] = 2
            observation.pop("fields", None)
            again = choose_doubles_turn(observation, template)
            self.assertNotEqual(again["slot_0"]["move_id"], "trickroom")
            # A listed field without Trick Room means the click failed or it was toggled off.
            observation["fields"] = ["Grassy Terrain"]
            listed = choose_doubles_turn(dict(observation), template)
            self.assertEqual(listed["slot_0"]["move_id"], "trickroom")
            # The room helping a Trick Room team is not undone just because the foes are slower.
            room = {"move_id": "trickroom"}
            slow = [mon("torkoal", ["fire"], spe=20)]
            up = dict(observation)
            up["fields"] = ["Trick Room"]
            self.assertLess(_score_status(room, farigiraf, slow, up), 0)
        finally:
            _OUR_TRICK_ROOM.pop("farigiraf-room", None)
            use_squads(None)

    def test_trick_room_reverses_who_outspeeds(self):
        from battle_agent import _outspeeds

        room = {"fields": ["Trick Room"]}
        self.assertTrue(_outspeeds(100, 50, {}))
        self.assertFalse(_outspeeds(100, 50, room))
        self.assertTrue(_outspeeds(50, 100, room))
        self.assertFalse(_outspeeds(80, 80, room))

    def test_trick_room_makes_a_slow_attacker_hit_instead_of_protecting(self):
        user = mon("ursaluna", ["ground", "normal"], atk=140, spe=50)
        user["moves"] = ["Headlong Rush"]
        user["current_hp"] = 80
        user["max_hp"] = 200
        partner = mon("indeedee", ["psychic", "normal"], spe=95)
        foe = mon("incineroar", ["fire", "dark"], atk=150, spe=110, hp=95)
        foe["moves"] = ["Flare Blitz"]
        foe["current_hp"] = 70
        foe["max_hp"] = 180
        observation = {
            "turn": 3,
            "active_pokemon": [user, partner],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "headlongrush", "move_type": "ground", "category": "physical", "base_power": 120, "targets": [1]},
                    {"type": "move", "move_id": "protect", "move_type": "normal", "category": "status", "base_power": 0, "targets": [0]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        self.assertEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "protect")
        observation["fields"] = ["Trick Room"]
        self.assertEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "headlongrush")

    def test_tailwind_drops_protect_when_we_knock_the_foe_out_first(self):
        from battle_agent import _score_protect

        user = mon("garchomp", ["dragon", "ground"], atk=130, spe=90)
        user["moves"] = ["Earthquake"]
        foe = mon("incineroar", ["fire", "dark"], hp=95, spe=110)
        foe["moves"] = ["Flare Blitz"]
        foe["current_hp"] = 70
        foe["max_hp"] = 180
        observation = {
            "turn": 3,
            "active_pokemon": [user],
            "opponent_active_pokemon": [foe],
        }
        before = _score_protect(user, [foe], observation)
        observation["side_conditions"] = ["tailwind"]
        self.assertLess(_score_protect(user, [foe], observation), before)

    def test_fake_out_is_not_led_into_two_foes_that_cannot_flinch(self):
        actor = mon("incineroar", ["fire", "dark"], atk=115, spe=60)
        partner = mon("amoonguss", ["grass", "poison"], spe=30)
        focus = mon("lucario", ["fighting", "steel"], spe=90)
        focus["ability"] = "Inner Focus"
        cloaked = mon("dragonite", ["dragon", "flying"], spe=80)
        cloaked["item"] = "Covert Cloak"
        observation = {
            "turn": 1,
            "active_pokemon": [actor, partner],
            "opponent_active_pokemon": [focus, cloaked],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "fakeout", "move_type": "normal", "category": "physical", "base_power": 40, "priority": 3, "targets": [1, 2]},
                    {"type": "move", "move_id": "flareblitz", "move_type": "fire", "category": "physical", "base_power": 120, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "flareblitz")


class OpponentSetupTests(unittest.TestCase):
    def tearDown(self):
        use_squads(None)

    def _squads(self):
        use_squads([
            {
                "rank": 1,
                "framework": "Tailwind",
                "pokemon": ["Tornadus", "Chien-Pao", "Dragonite", "Iron Hands"],
                "core": ["Tornadus", "Chien-Pao"],
                "description": "",
            },
            {
                "rank": 2,
                "framework": "Armor Tail Trick Room",
                "pokemon": ["Farigiraf", "Ursaluna", "Iron Hands", "Torkoal"],
                "core": ["Farigiraf", "Ursaluna"],
                "description": "",
            },
            {
                "rank": 3,
                "framework": "Rain",
                "pokemon": ["Pelipper", "Archaludon", "Basculegion", "Amoonguss"],
                "core": ["Pelipper", "Archaludon"],
                "description": "",
            },
        ])

    def test_trick_room_lets_tailwind_finish(self):
        from battle_agent import _score_move, _setup_to_stop

        self._squads()
        setter = mon("farigiraf", ["normal", "psychic"], spa=90, spe=60)
        partner = mon("ursaluna", ["ground", "normal"], spe=50)
        wind = mon("tornadus", ["flying"], spa=70, spe=111)
        wind["moves"] = ["Tailwind", "Bleakwind Storm"]
        threat = mon("garchomp", ["dragon", "ground"], atk=150, spe=102)
        threat["moves"] = ["Earthquake"]
        observation = {
            "turn": 1,
            "your_roster": [
                {"species": "Farigiraf"},
                {"species": "Ursaluna"},
                {"species": "Iron Hands"},
                {"species": "Torkoal"},
            ],
            "active_pokemon": [setter, partner],
            "opponent_team": [
                {"species": "Tornadus"},
                {"species": "Chien-Pao"},
                {"species": "Dragonite"},
                {"species": "Iron Hands"},
            ],
            "opponent_active_pokemon": [wind, threat],
        }
        self.assertIsNone(_setup_to_stop(observation))
        room = {"move_id": "trickroom", "base_power": 0, "accuracy": 1, "priority": -7, "move_type": "psychic"}
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "trickroom", "move_type": "psychic", "category": "status", "base_power": 0, "priority": -7, "targets": [0]},
                    {"type": "move", "move_id": "taunt", "move_type": "dark", "category": "status", "base_power": 0, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        }
        self.assertEqual(choose_doubles_turn(observation, template)["slot_0"]["move_id"], "trickroom")
        actor = mon("incineroar", ["fire", "dark"], atk=115, spe=60)
        fake = {"move_id": "fakeout", "base_power": 40, "category": "physical", "move_type": "normal", "accuracy": 1, "priority": 3}
        into_wind = _score_move(fake, 1, actor, [wind, threat], observation, slot=0)
        into_threat = _score_move(fake, 2, actor, [wind, threat], observation, slot=0)
        self.assertGreater(into_threat, into_wind)

    def test_tailwind_stops_trick_room_and_still_sets_tailwind(self):
        self._squads()
        torn = mon("tornadus", ["flying"], spa=110, spe=111)
        torn["ability"] = "Prankster"
        incin = mon("incineroar", ["fire", "dark"], atk=115, spe=60)
        room = mon("farigiraf", ["normal", "psychic"], spa=50, spe=60)
        room["moves"] = ["Trick Room", "Psychic"]
        threat = mon("garchomp", ["dragon", "ground"], atk=150, spe=102)
        threat["moves"] = ["Earthquake"]
        observation = {
            "turn": 1,
            "your_roster": [
                {"species": "Tornadus"},
                {"species": "Chien-Pao"},
                {"species": "Dragonite"},
                {"species": "Iron Hands"},
            ],
            "active_pokemon": [torn, incin],
            "opponent_team": [
                {"species": "Farigiraf"},
                {"species": "Ursaluna"},
                {"species": "Iron Hands"},
                {"species": "Torkoal"},
            ],
            "opponent_active_pokemon": [room, threat],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "bleakwindstorm", "move_type": "flying", "category": "special", "base_power": 100, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "fakeout", "move_type": "normal", "category": "physical", "base_power": 40, "priority": 3, "targets": [1, 2]},
                    {"type": "move", "move_id": "knockoff", "move_type": "dark", "category": "physical", "base_power": 65, "targets": [1, 2]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "tailwind")
        self.assertEqual(action["slot_1"]["move_id"], "fakeout")
        self.assertEqual(action["slot_1"]["target"], 1)

    def test_tailwind_is_not_set_when_trick_room_goes_up(self):
        self._squads()
        whim = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        whim["ability"] = "Prankster"
        partner = mon("garchomp", ["dragon", "ground"], atk=100, spe=102)
        room = mon("farigiraf", ["normal", "psychic"], hp=200, spd=140, spe=60)
        room["base_stats"]["def"] = 140
        room["moves"] = ["Trick Room"]
        room["current_hp"] = 400
        room["max_hp"] = 400
        partner_foe = mon("ursaluna", ["ground", "normal"], spe=50)
        observation = {
            "turn": 1,
            "active_pokemon": [whim, partner],
            "opponent_team": [
                {"species": "Farigiraf"},
                {"species": "Ursaluna"},
                {"species": "Iron Hands"},
                {"species": "Torkoal"},
            ],
            "opponent_active_pokemon": [room, partner_foe],
        }
        template = {
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "targets": [0]},
                    {"type": "move", "move_id": "taunt", "move_type": "dark", "category": "status", "base_power": 0, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [0]},
                ]},
            ],
        }
        action = choose_doubles_turn(observation, template)
        self.assertEqual(action["slot_0"]["move_id"], "taunt")
        self.assertEqual(action["slot_0"]["target"], 1)

    def test_rain_hits_the_sun_setter(self):
        from battle_agent import _score_move

        self._squads()
        user = mon("archaludon", ["steel", "dragon"], atk=105, spe=85)
        sun = mon("torkoal", ["fire"], hp=80, spd=90, spe=20)
        sun["ability"] = "Drought"
        other = mon("magcargo", ["fire"], hp=80, spd=90, spe=20)
        observation = {
            "turn": 1,
            "your_roster": [
                {"species": "Pelipper"},
                {"species": "Archaludon"},
                {"species": "Basculegion"},
                {"species": "Amoonguss"},
            ],
            "active_pokemon": [user, mon("basculegion", ["water", "ghost"])],
            "opponent_active_pokemon": [sun, other],
        }
        hit = {"move_id": "bodyslam", "base_power": 85, "category": "physical", "move_type": "normal", "accuracy": 1, "priority": 0}
        into_sun = _score_move(hit, 1, user, [sun, other], observation)
        into_other = _score_move(hit, 2, user, [sun, other], observation)
        self.assertGreater(into_sun, into_other + 100)

    def test_torkoal_protects_beside_trick_room(self):
        self._squads()
        torkoal = mon("torkoal", ["fire"], spa=130, spe=20, hp=80)
        torkoal["ability"] = "Drought"
        torkoal["moves"] = ["Eruption", "Protect"]
        setter = mon("farigiraf", ["normal", "psychic"], spa=90, spe=60)
        foe = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        foe["moves"] = ["Moonblast"]
        action = choose_doubles_turn({
            "turn": 1,
            "your_roster": [
                {"species": "Farigiraf"},
                {"species": "Ursaluna"},
                {"species": "Iron Hands"},
                {"species": "Torkoal"},
            ],
            "active_pokemon": [torkoal, setter],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }, {
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "eruption", "move_type": "fire", "category": "special", "base_power": 150, "targets": [1]},
                    {"type": "move", "move_id": "protect", "targets": [0]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "trickroom", "move_type": "psychic", "category": "status", "base_power": 0, "priority": -7, "targets": [0]},
                    {"type": "move", "move_id": "psychic", "move_type": "psychic", "category": "special", "base_power": 90, "targets": [1]},
                ]},
            ],
        }, commit=False)
        self.assertEqual(action["slot_0"]["move_id"], "protect")
        self.assertEqual(action["slot_1"]["move_id"], "trickroom")

    def test_their_torkoal_is_the_target_once_the_room_is_up(self):
        from battle_agent import _score_move

        self._squads()
        user = mon("garchomp", ["dragon", "ground"], atk=140, spe=102)
        user["moves"] = ["Earthquake"]
        torkoal = mon("torkoal", ["fire"], hp=100, spd=90, spe=20)
        torkoal["moves"] = ["Eruption", "Protect"]
        torkoal["ability"] = "Drought"
        setter = mon("farigiraf", ["normal", "psychic"], hp=120, spd=90, spe=60)
        setter["moves"] = ["Trick Room", "Psychic"]
        hit = {"move_id": "earthquake", "base_power": 100, "category": "physical", "move_type": "ground", "accuracy": 1, "priority": 0}
        room = {
            "turn": 2,
            "fields": ["Trick Room"],
            "your_roster": [
                {"species": "Tornadus"},
                {"species": "Chien-Pao"},
                {"species": "Dragonite"},
                {"species": "Iron Hands"},
            ],
            "active_pokemon": [user, mon("chienpao", ["dark", "ice"], spe=135)],
            "opponent_team": [
                {"species": "Farigiraf"},
                {"species": "Ursaluna"},
                {"species": "Iron Hands"},
                {"species": "Torkoal"},
            ],
            "opponent_active_pokemon": [torkoal, setter],
        }
        into_torkoal = _score_move(hit, 1, user, [torkoal, setter], room)
        into_setter = _score_move(hit, 2, user, [torkoal, setter], room)
        self.assertGreater(into_torkoal, into_setter)
        frail = dict(setter)
        frail["current_hp"] = 1
        frail["max_hp"] = 400
        down = dict(room)
        down["turn"] = 1
        down.pop("fields")
        down["opponent_active_pokemon"] = [torkoal, frail]
        into_torkoal = _score_move(hit, 1, user, [torkoal, frail], down)
        into_setter = _score_move(hit, 2, user, [torkoal, frail], down)
        self.assertGreater(into_setter, into_torkoal)

    def test_tailwind_is_not_set_the_turn_after_trick_room(self):
        from battle_agent import _score_status

        whim = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        whim["ability"] = "Prankster"
        foe = mon("torkoal", ["fire"], spe=20)
        info = {"move_id": "tailwind", "move_type": "flying", "base_power": 0, "priority": 1}
        self.assertEqual(_score_status(info, whim, [foe], {"turn": 2, "fields": ["Trick Room"]}), -1000)
        action = choose_doubles_turn({
            "turn": 2,
            "fields": ["Trick Room"],
            "active_pokemon": [whim, mon("garchomp", ["dragon", "ground"], atk=130, spe=102)],
            "opponent_active_pokemon": [foe, mon("amoonguss", ["grass", "poison"], spe=30)],
        }, {
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "tailwind", "move_type": "flying", "category": "status", "base_power": 0, "priority": 1, "targets": [0]},
                    {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1, 2]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "earthquake", "move_type": "ground", "category": "physical", "base_power": 100, "targets": [0]},
                ]},
            ],
        }, commit=False)
        self.assertEqual(action["slot_0"]["move_id"], "moonblast")

    def test_tailwind_stays_illegal_until_the_setter_faints(self):
        from battle_agent import _OUR_TRICK_ROOM, _ROOM_SEEN, _note_our_trick_room, _score_status

        whim = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        whim["ability"] = "Prankster"
        foe = mon("torkoal", ["fire"], spe=20)
        info = {"move_id": "tailwind", "move_type": "flying", "base_power": 0, "priority": 1}
        dead = {"species": "Farigiraf", "moves": ["Trick Room"], "fainted": True}
        alive = {"species": "Farigiraf", "moves": ["Trick Room"]}
        _note_our_trick_room(
            {"_session_id": "room-last", "turn": 1},
            {"slot_0": {"type": "move", "move_id": "trickroom"}},
        )
        try:
            during = {
                "_session_id": "room-last",
                "turn": 5,
                "fields": ["Trick Room"],
                "your_roster": [dead],
                "active_pokemon": [whim],
            }
            self.assertEqual(_score_status(info, whim, [foe], during), -1000)
            after = {
                "_session_id": "room-last",
                "turn": 6,
                "your_roster": [alive],
                "active_pokemon": [whim],
            }
            self.assertEqual(_score_status(info, whim, [foe], after), -1000)
            after["your_roster"] = [dead]
            self.assertGreater(_score_status(info, whim, [foe], after), 0)
            chosen = choose_doubles_turn(during, {
                "slots": [
                    {"slot": 0, "options": [
                        {"type": "move", "move_id": "tailwind", "targets": [0]},
                        {"type": "move", "move_id": "moonblast", "move_type": "fairy", "category": "special", "base_power": 95, "targets": [1]},
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }, commit=False)
            self.assertEqual(chosen["slot_0"]["move_id"], "moonblast")
        finally:
            _OUR_TRICK_ROOM.pop("room-last", None)
            _ROOM_SEEN.discard("room-last")

    def test_a_finished_core_does_not_set_for_partners_who_do_not_benefit(self):
        from battle_agent import _mode_setter_switch, _score_status

        use_squads([
            {
                "rank": 1,
                "framework": "Tailwind",
                "pokemon": ["Tornadus", "Chien-Pao", "Dragonite", "Iron Hands"],
                "core": ["Tornadus", "Chien-Pao"],
                "description": "",
            },
            {
                "rank": 2,
                "framework": "Rain",
                "pokemon": ["Pelipper", "Archaludon", "Basculegion", "Amoonguss"],
                "core": ["Pelipper", "Archaludon"],
                "description": "",
            },
            {
                "rank": 3,
                "framework": "Sun",
                "pokemon": ["Torkoal", "Flutter Mane", "Chi-Yu", "Ursaluna"],
                "core": ["Torkoal", "Flutter Mane"],
                "description": "",
            },
            {
                "rank": 4,
                "framework": "Sand",
                "pokemon": ["Tyranitar", "Garchomp", "Gholdengo", "Talonflame"],
                "core": ["Tyranitar", "Garchomp"],
                "description": "",
            },
        ])
        wind = {"move_id": "tailwind", "base_power": 0, "accuracy": 1, "priority": 0, "move_type": "flying"}
        torn = mon("tornadus", ["flying"], spa=110, spe=111)
        torn["ability"] = "Prankster"
        torn["moves"] = ["Tailwind", "Bleakwind Storm"]
        pao = mon("chienpao", ["dark", "ice"], atk=120, spe=135)
        pao["moves"] = ["Icicle Crash"]
        dragonite = mon("dragonite", ["dragon", "flying"], atk=134, spe=80)
        dragonite["moves"] = ["Extreme Speed"]
        slow = mon("torkoal", ["fire"], spa=130, spe=20)
        slow["moves"] = ["Eruption"]
        fast = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        fast["moves"] = ["Moonblast"]
        already_ahead = {
            "turn": 1,
            "your_roster": [torn, pao, dragonite, fast],
            "active_pokemon": [torn, pao],
            "opponent_team": [slow, mon("amoonguss", ["grass", "poison"], spa=85, spe=30)],
            "opponent_active_pokemon": [slow],
        }
        already_ahead["opponent_team"][1]["moves"] = ["Pollen Puff"]
        self.assertLess(_score_status(wind, torn, [slow], already_ahead), 0)
        needs_the_double = dict(already_ahead)
        quicker = mon("regieleki", ["electric"], spa=100, spe=200)
        quicker["moves"] = ["Thunderbolt"]
        needs_the_double["opponent_team"] = [quicker]
        needs_the_double["opponent_active_pokemon"] = [quicker]
        self.assertGreater(_score_status(wind, torn, [quicker], needs_the_double), 200)

        def switch_score(setter, partners):
            roster = [setter, *partners]
            observation = {"turn": 1, "your_roster": roster, "active_pokemon": partners[:2]}
            return _mode_setter_switch(setter, observation)

        pelipper = mon("pelipper", ["water", "flying"], spa=95, spe=65)
        pelipper["ability"] = "Drizzle"
        pelipper["moves"] = ["Hurricane"]
        arch = mon("archaludon", ["steel", "dragon"], spa=125, spe=85)
        arch["moves"] = ["Flash Cannon"]
        basc = mon("basculegion", ["water", "ghost"], atk=120, spe=78)
        basc["moves"] = ["Wave Crash"]
        incin = mon("incineroar", ["fire", "dark"], atk=115, spe=60)
        incin["moves"] = ["Flare Blitz"]
        rilla = mon("rillaboom", ["grass"], atk=125, spe=85)
        rilla["moves"] = ["Wood Hammer"]
        self.assertEqual(switch_score(pelipper, [arch, incin, rilla]), 0)
        self.assertEqual(switch_score(pelipper, [arch, basc, rilla]), 580)

        torkoal = mon("torkoal", ["fire"], spa=130, spe=20)
        torkoal["ability"] = "Drought"
        torkoal["moves"] = ["Eruption"]
        mane = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        mane["moves"] = ["Moonblast"]
        water = mon("basculegion", ["water", "ghost"], atk=120, spe=78)
        water["moves"] = ["Wave Crash"]
        self.assertEqual(switch_score(torkoal, [mane, water, pelipper]), 0)
        mane["ability"] = "Protosynthesis"
        self.assertEqual(switch_score(torkoal, [mane, water, pelipper]), 580)

        ttar = mon("tyranitar", ["rock", "dark"], atk=134, spe=61)
        ttar["ability"] = "Sand Stream"
        ttar["moves"] = ["Rock Slide"]
        chomp = mon("garchomp", ["dragon", "ground"], atk=130, spe=102)
        chomp["moves"] = ["Earthquake"]
        amoonguss = mon("amoonguss", ["grass", "poison"], spa=85, spe=30)
        amoonguss["moves"] = ["Pollen Puff"]
        self.assertEqual(switch_score(ttar, [incin, rilla, amoonguss]), 0)
        self.assertEqual(switch_score(ttar, [chomp, incin, rilla]), 580)


class MemoryTests(unittest.TestCase):
    SESSION = "memory-protect"

    def tearDown(self):
        from battle_agent import _TURN_HISTORY

        for slot in (0, 1):
            _TURN_HISTORY.pop((self.SESSION, slot), None)

    def test_protect_history_survives_a_switch_in_the_same_turn(self):
        from battle_agent import _protect_is_repeated, commit_action, previous_move

        incineroar = mon("incineroar", ["fire", "dark"])
        partner = mon("rillaboom", ["grass"])
        state = {
            "session_id": self.SESSION,
            "observation": {"turn": 5, "active_pokemon": [incineroar, partner]},
        }
        commit_action(state, {
            "type": "doubles_turn",
            "slot_0": {"type": "move", "move_id": "protect", "target": 0},
            "slot_1": {"type": "move", "move_id": "woodhammer", "target": 1},
        })
        # The partner fainted. Its replacement is chosen while it is still turn 5.
        state["observation"]["active_pokemon"] = [incineroar, {"fainted": True}]
        commit_action(state, {
            "type": "doubles_turn",
            "slot_0": {"type": "pass"},
            "slot_1": {"type": "switch", "species": "pelipper"},
        })
        later = {"turn": 6, "_session_id": self.SESSION, "active_pokemon": [incineroar, mon("pelipper", ["water", "flying"])]}
        self.assertTrue(_protect_is_repeated(later, 0))
        self.assertEqual(previous_move(self.SESSION, 0, later), "protect")
        self.assertEqual(previous_move(self.SESSION, 1, later), "")

        # A different Pokémon in the slot has not Protected.
        swapped = dict(later, active_pokemon=[mon("gholdengo", ["steel", "ghost"]), later["active_pokemon"][1]])
        self.assertFalse(_protect_is_repeated(swapped, 0))
        self.assertEqual(previous_move(self.SESSION, 0, swapped), "")



class EntryTests(unittest.TestCase):
    def test_the_scorer_action_is_the_one_remembered(self):
        from battle_agent import _TURN_HISTORY, previous_move
        from showdown_agent import create_agent

        _, raw = _check_turn()
        raw["session_id"] = "entry-commit"
        state = types.SimpleNamespace(raw=raw, legal_actions=[])
        try:
            with redirect_stdout(io.StringIO()):
                result = create_agent()(state, None)
            later = dict(raw["observation"], turn=5)
            slot = result.action["slot_0"]
            expected = slot.get("move_id", "") if slot.get("type") == "move" else ""
            self.assertEqual(previous_move("entry-commit", 0, later), expected)
        finally:
            for slot in (0, 1):
                _TURN_HISTORY.pop(("entry-commit", slot), None)

    def test_a_draft_plan_is_printed(self):
        import battle_agent
        from showdown_agent import create_agent

        decision = {
            "action": {"type": "draft_pick", "card_id": "vgc-pelipper"},
            "draft_plan": "Prioritizing Rain. Core: Pelipper, Archaludon, Basculegion. Taking Pelipper.",
            "reasoning_summary": "Prioritizing Rain.",
        }
        state = types.SimpleNamespace(raw={"phase": "draft"}, legal_actions=[])
        output = io.StringIO()
        with mock.patch.object(battle_agent, "battle_action", return_value=decision), redirect_stdout(output):
            result = create_agent()(state, None)
        self.assertIn("[draft] Prioritizing Rain. Core: Pelipper, Archaludon, Basculegion.", output.getvalue())
        self.assertNotIn("options:", output.getvalue())
        self.assertEqual(result.action["card_id"], "vgc-pelipper")

    def test_a_scorer_error_still_sends_a_legal_turn(self):
        import battle_agent
        from showdown_agent import create_agent

        _, raw = _check_turn()
        state = types.SimpleNamespace(raw=raw, legal_actions=[])
        with mock.patch.object(battle_agent, "battle_action", side_effect=RuntimeError("broken")), redirect_stderr(io.StringIO()):
            action = create_agent()(state, None)
        self.assertEqual(action, {
            "type": "doubles_turn",
            "slot_0": {"type": "move", "move_id": "fakeout", "target": 1},
            "slot_1": {"type": "pass"},
        })

    def test_the_fallback_fills_preview_and_forced_switch_templates(self):
        from showdown_agent import fallback_action

        def wrap(template: dict, observation: dict | None = None):
            raw = {"observation": observation or {}, "legal_actions": {"actions": [{"input": {"action": template}}]}}
            return types.SimpleNamespace(raw=raw, legal_actions=[])

        preview = wrap({"type": "select_lineup"}, {"your_roster": [{"species": name} for name in "ABCDEF"]})
        self.assertEqual(fallback_action(preview), {"type": "select_lineup", "bring": ["A", "B", "C", "D"], "leads": ["A", "B"]})
        both_down = wrap({
            "type": "doubles_turn",
            "slots": [
                {"slot": 0, "options": [{"type": "switch", "species": "pelipper"}, {"type": "pass"}]},
                {"slot": 1, "options": [{"type": "switch", "species": "pelipper"}, {"type": "pass"}]},
            ],
        })
        self.assertEqual(fallback_action(both_down), {
            "type": "doubles_turn",
            "slot_0": {"type": "switch", "species": "pelipper"},
            "slot_1": {"type": "pass"},
        })


class DraftFixTests(unittest.TestCase):
    def tearDown(self):
        use_draft_prior(None)
        use_draft_pool_log(None)

    def test_speed_does_not_override_a_clearly_better_record(self):
        use_draft_prior({
            "pokemon": {
                "ironbundle": {"name": "Iron Bundle", "games": 200, "win_rate": 0.5},
                "torkoal": {"name": "Torkoal", "games": 400, "win_rate": 0.55},
            },
            "pairs": {},
        })
        state = _draft_state(
            [
                {"card_id": "vgc-iron-bundle", "species": "Iron Bundle"},
                {"card_id": "vgc-torkoal", "species": "Torkoal"},
            ],
            [],
        )
        call = battle_action(state)
        self.assertEqual(call["action"]["card_id"], "vgc-torkoal")

    def test_the_pool_log_is_not_rewritten_without_new_cards(self):
        import battle_agent

        card = {
            "card_id": "vgc-pelipper",
            "species": "Pelipper",
            "item": "Focus Sash",
            "ability": "Drizzle",
            "moves": ["Hurricane", "Weather Ball", "Tailwind", "Protect"],
        }
        with tempfile.TemporaryDirectory() as folder:
            use_draft_pool_log(Path(folder) / "draft_pool.csv")
            state = _draft_state([card], [])
            state["session_id"] = "pool-repeat"
            with mock.patch.object(battle_agent, "_write_pool_csv", wraps=battle_agent._write_pool_csv) as writer:
                battle_action(state)
                battle_action(state)
            self.assertEqual(writer.call_count, 1)




_REPLAY = "\n".join([
    "|player|p1|Alice|",
    "|player|p2|Bob|",
    "|poke|p1|Amoonguss, L50|",
    "|poke|p1|Gardevoir, L50|",
    "|poke|p2|Urshifu, L50|",
    "|poke|p2|Incineroar, L50|",
    "|switch|p1a: Amoonguss|Amoonguss, L50|100/100",
    "|switch|p1b: Gardevoir|Gardevoir, L50|100/100",
    "|switch|p2a: Urshifu|Urshifu, L50|100/100",
    "|switch|p2b: Incineroar|Incineroar, L50|100/100",
    "|-ability|p1b: Gardevoir|Intimidate|[from] ability: Trace|[of] p2b: Incineroar",
    "|move|p2a: Urshifu|Wicked Blow|p1a: Amoonguss",
    "|-damage|p2a: Urshifu|88/100|[from] item: Rocky Helmet|[of] p1a: Amoonguss",
    "|-damage|p2a: Urshifu|78/100|[from] item: Life Orb",
    "|move|p2b: Incineroar|Trick|p1b: Gardevoir",
    "|-item|p1b: Gardevoir|Choice Scarf|[from] move: Trick",
    "|-item|p2b: Incineroar|Choice Specs|[from] move: Trick",
    "|win|Alice",
])


class ReplayParserTests(unittest.TestCase):
    def test_items_and_abilities_go_to_their_owner(self):
        from draft_format_report import parse_log

        game = parse_log(_REPLAY)
        ours, theirs = game["sides"]["p1"], game["sides"]["p2"]
        self.assertEqual(ours["items"], {"Amoonguss": {"Rocky Helmet"}})
        self.assertEqual(theirs["items"], {"Urshifu": {"Life Orb"}})
        self.assertEqual(ours["abilities"], {"Gardevoir": {"Trace"}})
        self.assertEqual(theirs["abilities"], {"Incineroar": {"Intimidate"}})

    def test_an_empty_replay_cache_leaves_the_dataset_alone(self):
        import build_set_dataset

        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / "replays"
            cache.mkdir()
            output = Path(folder) / "set_dataset.json"
            with mock.patch.object(build_set_dataset, "CACHE", cache), mock.patch.object(build_set_dataset, "OUTPUT", output):
                with self.assertRaises(SystemExit):
                    build_set_dataset.main()
            self.assertFalse(output.exists())


def _turn(actor, foes, moves, *, partner=None, turn=4, session=None, field=None) -> dict:
    """Play a doubles turn. ``moves`` are slot 0's move ids; slot 1 passes."""
    observation = {
        "turn": turn,
        "active_pokemon": [actor, partner or {"fainted": True}],
        "opponent_active_pokemon": list(foes) + [{"fainted": True}] * (2 - len(foes)),
    }
    if session:
        observation["_session_id"] = session
    if field:
        observation.update(field)
    options = []
    for move_id, power, move_type, category, priority in moves:
        option = {"type": "move", "move_id": move_id, "targets": [1] if len(foes) == 1 else [1, 2]}
        if power is not None:
            option.update({"base_power": power, "move_type": move_type, "category": category, "priority": priority})
        options.append(option)
    template = {
        "type": "doubles_turn",
        "slots": [
            {"slot": 0, "options": options},
            {"slot": 1, "options": [{"type": "pass"}]},
        ],
    }
    return choose_doubles_turn(observation, template)


class AddedRuleTests(unittest.TestCase):
    def tearDown(self):
        use_dataset(None)
        use_known_sets(None)
        use_draft_prior(None)

    def test_burn_halves_physical_damage_unless_guts(self):
        from battle_agent import _hit_fraction

        attacker = mon("rillaboom", ["grass"], atk=125)
        foe = mon("incineroar", ["fire", "dark"])
        healthy = _hit_fraction(attacker, foe, "normal", "physical", 80, 1, {}, None, move_id="bodyslam")
        attacker["status"] = "brn"
        burned = _hit_fraction(attacker, foe, "normal", "physical", 80, 1, {}, None, move_id="bodyslam")
        special = _hit_fraction(attacker, foe, "grass", "special", 80, 1, {}, None, move_id="energyball")
        plain_special = _hit_fraction(
            {**attacker, "status": ""}, foe, "grass", "special", 80, 1, {}, None, move_id="energyball",
        )
        self.assertAlmostEqual(burned, healthy * 0.5)
        self.assertAlmostEqual(special, plain_special)
        guts = mon("rillaboom", ["grass"], atk=125)
        guts["ability"] = "Guts"
        guts["status"] = "brn"
        boosted = _hit_fraction(guts, foe, "normal", "physical", 80, 1, {}, None, move_id="bodyslam")
        self.assertAlmostEqual(boosted / healthy, 1.5, places=1)

    def test_paralysis_halves_speed(self):
        from battle_agent import speed

        healthy = mon("fluttermane", ["ghost", "fairy"], spe=135)
        paralyzed = dict(healthy, status="par")
        self.assertAlmostEqual(speed(paralyzed, False), speed(healthy, False) * 0.5)
        self.assertAlmostEqual(speed(paralyzed, True), speed(healthy, True) * 0.5)

    def test_a_sleeping_or_frozen_foe_is_not_a_threat(self):
        from battle_agent import _incoming_fraction, _pressure

        actor = mon("incineroar", ["fire", "dark"], hp=95, spd=90)
        foe = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        foe["moves"] = ["Moonblast"]
        awake = _incoming_fraction(foe, actor, {})
        self.assertGreater(awake, 0.4)
        for status in ("slp", "frz"):
            asleep = dict(foe, status=status)
            self.assertEqual(_incoming_fraction(asleep, actor, {}), 0)
            self.assertEqual(_pressure(actor, [asleep], {}), 0)
        sleeping = mon("incineroar", ["fire", "dark"], atk=115)
        sleeping["moves"] = ["Flare Blitz"]
        sleeping["status"] = "slp"
        awake = mon("incineroar", ["fire", "dark"], atk=115)
        awake["moves"] = ["Flare Blitz"]
        action = _turn(
            mon("garchomp", ["dragon", "ground"], atk=130),
            [sleeping, awake],
            [("earthquake", 100, "ground", "physical", 0)],
        )
        self.assertEqual(action["slot_0"]["target"], 2)

    def test_spore_is_used_on_the_threat(self):
        amoonguss = mon("amoonguss", ["grass", "poison"], spa=85, spe=30)
        threat = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        threat["moves"] = ["Moonblast"]
        threat["current_hp"] = 400
        threat["max_hp"] = 400
        moves = [("spore", 0, "grass", "status", 0), ("sludgebomb", 90, "poison", "special", 0)]
        self.assertEqual(_turn(amoonguss, [threat], moves)["slot_0"]["move_id"], "spore")
        grass = dict(threat, types=["grass"])
        self.assertNotEqual(_turn(amoonguss, [grass], moves)["slot_0"]["move_id"], "spore")
        grounded = dict(threat)
        self.assertNotEqual(
            _turn(amoonguss, [grounded], moves, field={"terrain": "Electric Terrain"})["slot_0"]["move_id"],
            "spore",
        )

    def test_will_o_wisp_burns_a_physical_attacker(self):
        user = mon("sableye", ["dark", "ghost"], spa=65, spe=50)
        physical = mon("garchomp", ["dragon", "ground"], atk=130, spe=102)
        physical["moves"] = ["Earthquake"]
        physical["current_hp"] = 400
        physical["max_hp"] = 400
        moves = [("willowisp", 0, "fire", "status", 0), ("snarl", 55, "dark", "special", 0)]
        self.assertEqual(_turn(user, [physical], moves)["slot_0"]["move_id"], "willowisp")
        fire = mon("incineroar", ["fire", "dark"], atk=115)
        fire["moves"] = ["Flare Blitz"]
        self.assertNotEqual(_turn(user, [fire], moves)["slot_0"]["move_id"], "willowisp")

    def test_taunt_aims_at_the_support_pokemon(self):
        user = mon("whimsicott", ["grass", "fairy"], spa=40, spe=116)
        user["ability"] = "Prankster"
        attacker = mon("garchomp", ["dragon", "ground"], atk=130, spd=200)
        attacker["moves"] = ["Earthquake"]
        attacker["current_hp"] = 800
        attacker["max_hp"] = 800
        support = mon("amoonguss", ["grass", "poison"], spe=30, spd=200)
        support["moves"] = ["Spore", "Rage Powder", "Protect"]
        support["current_hp"] = 800
        support["max_hp"] = 800
        action = _turn(
            user,
            [attacker, support],
            [("taunt", 0, "dark", "status", 0), ("moonblast", 95, "fairy", "special", 0)],
        )
        self.assertEqual(action["slot_0"], {"type": "move", "move_id": "taunt", "target": 2})
        dark = mon("incineroar", ["fire", "dark"])
        dark["moves"] = ["Parting Shot", "Protect"]
        self.assertNotEqual(_turn(user, [dark], [("taunt", 0, "dark", "status", 0), ("moonblast", 95, "fairy", "special", 0)])["slot_0"]["move_id"], "taunt")

    def test_encore_is_worth_using(self):
        from battle_agent import _PROTECT_SKIP, _score_status

        user = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        foe = mon("gholdengo", ["steel", "ghost"], spd=120)
        foe["moves"] = ["Protect", "Make It Rain"]
        foe["current_hp"] = 400
        foe["max_hp"] = 400
        info = {"move_id": "encore", "base_power": 0, "accuracy": 1, "priority": 0, "move_type": "normal"}
        self.assertGreater(_score_status(info, user, [foe], {"turn": 4}), 7)
        _PROTECT_SKIP["encore-lock"] = {"gholdengo"}
        try:
            locked = _score_status(info, user, [foe], {"turn": 4, "_session_id": "encore-lock"})
        finally:
            _PROTECT_SKIP.pop("encore-lock", None)
        self.assertGreater(locked, 80)
        action = _turn(user, [foe], [("encore", 0, "normal", "status", 0), ("moonblast", 95, "fairy", "special", 0)])
        self.assertEqual(action["slot_0"]["move_id"], "encore")

    def test_screens_match_the_incoming_category(self):
        from battle_agent import _OUR_SCREENS

        user = mon("grimmsnarl", ["dark", "fairy"], spa=95, spd=75, spe=60)
        user["item"] = "Light Clay"
        partner = mon("incineroar", ["fire", "dark"], spe=60)
        foe = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        foe["moves"] = ["Moonblast"]
        moves = [
            ("lightscreen", 0, "psychic", "status", 0),
            ("reflect", 0, "psychic", "status", 0),
            ("snarl", 55, "dark", "special", 0),
        ]
        session = "screen-memory"
        try:
            first = _turn(user, [foe], moves, partner=partner, turn=2, session=session)
            self.assertEqual(first["slot_0"]["move_id"], "lightscreen")
            again = _turn(user, [foe], moves, partner=partner, turn=3, session=session)
            self.assertNotEqual(again["slot_0"]["move_id"], "lightscreen")
        finally:
            _OUR_SCREENS.pop(session, None)

    def test_parting_shot_pivots_out_of_a_bad_stay(self):
        user = mon("incineroar", ["fire", "dark"], atk=115, spd=90, spe=60)
        user["current_hp"] = 70
        user["max_hp"] = 200
        foe = mon("gastrodon", ["water", "ground"], atk=90, spa=90, spe=39)
        foe["base_stats"]["def"] = 130
        foe["moves"] = ["Earthquake"]
        foe["current_hp"] = 350
        foe["max_hp"] = 350
        action = _turn(
            user, [foe],
            [("partingshot", 0, "dark", "status", 0), ("flareblitz", 120, "fire", "physical", 0)],
        )
        self.assertEqual(action["slot_0"]["move_id"], "partingshot")

    def test_recover_and_wish_heal_when_the_user_is_hurt(self):
        from battle_agent import _score_status

        user = mon("blissey", ["normal"], spd=135, spe=55)
        user["current_hp"] = 80
        user["max_hp"] = 200
        foe = mon("incineroar", ["fire", "dark"], spa=40, spe=40)
        foe["moves"] = ["Snarl"]
        recover = {"move_id": "recover", "base_power": 0, "accuracy": 1, "priority": 0, "move_type": "normal"}
        wish = {"move_id": "wish", "base_power": 0, "accuracy": 1, "priority": 0, "move_type": "normal"}
        observation = {"turn": 4, "active_pokemon": [user], "opponent_active_pokemon": [foe]}
        healed = _score_status(recover, user, [foe], observation)
        delayed = _score_status(wish, user, [foe], observation)
        self.assertGreater(healed, 40)
        self.assertGreater(delayed, 7)
        self.assertLess(delayed, healed)
        healthy = dict(user, current_hp=200)
        self.assertLess(_score_status(recover, healthy, [foe], observation), 7)
        action = _turn(user, [foe], [("recover", 0, "normal", "status", 0), ("flamethrower", 90, "fire", "special", 0)])
        self.assertEqual(action["slot_0"]["move_id"], "recover")

    def test_fake_out_works_the_turn_after_switching_in(self):
        from battle_agent import _OCCUPANTS, commit_action

        session = "fake-out-entry"
        rillaboom = mon("rillaboom", ["grass"], spe=85)
        incineroar = mon("incineroar", ["fire", "dark"], atk=115, spe=60)
        partner = mon("amoonguss", ["grass", "poison"], spe=30)
        foe = mon("ironvaliant", ["fairy", "fighting"], spa=130, spe=116)
        foe["moves"] = ["Moonblast"]
        foe["current_hp"] = 400
        foe["max_hp"] = 400
        moves = [("fakeout", 40, "normal", "physical", 3), ("flareblitz", 120, "fire", "physical", 0)]
        try:
            commit_action(
                {"session_id": session, "observation": {"turn": 4, "active_pokemon": [rillaboom, partner], "opponent_active_pokemon": [foe, {"fainted": True}]}},
                {"type": "doubles_turn", "slot_0": {"type": "switch", "species": "incineroar"}, "slot_1": {"type": "pass"}},
            )
            entered = _turn(incineroar, [foe], moves, partner=partner, turn=5, session=session)
            self.assertNotEqual(entered["slot_0"]["move_id"], "fakeout")
            stayed = _turn(incineroar, [foe], moves, partner=partner, turn=6, session=session)
            self.assertNotEqual(stayed["slot_0"]["move_id"], "fakeout")
        finally:
            for slot in (0, 1):
                _OCCUPANTS.pop((session, "us", slot), None)
                _OCCUPANTS.pop((session, "foe", slot), None)

    def test_grassy_glide_gains_priority_in_grassy_terrain(self):
        from battle_agent import _move_priority

        rillaboom = mon("rillaboom", ["grass"], atk=125, spe=85)
        info = {"move_id": "grassyglide", "move_type": "grass", "base_power": 55, "priority": 0}
        self.assertEqual(_move_priority(info, rillaboom, {}), 0)
        self.assertEqual(_move_priority(info, rillaboom, {"terrain": "Grassy Terrain"}), 1)
        foe = mon("fluttermane", ["ghost", "fairy"], spa=200, spe=135)
        foe["moves"] = ["Moonblast"]
        foe["current_hp"] = 200
        foe["max_hp"] = 200
        moves = [("grassyglide", 55, "grass", "physical", 0), ("woodhammer", 120, "grass", "physical", 0)]
        hurt = dict(rillaboom, current_hp=40, max_hp=200)
        self.assertEqual(_turn(hurt, [foe], moves, field={"terrain": "Grassy Terrain"})["slot_0"]["move_id"], "grassyglide")
        self.assertEqual(_turn(rillaboom, [foe], moves)["slot_0"]["move_id"], "woodhammer")

    def test_terrain_boosts_the_matching_type_for_a_grounded_attacker(self):
        from battle_agent import _hit_fraction

        grounded = mon("rillaboom", ["grass"], atk=125)
        flying = mon("talonflame", ["fire", "flying"], atk=81)
        foe = mon("incineroar", ["fire", "dark"])
        plain = _hit_fraction(grounded, foe, "grass", "physical", 70, 1, {}, None, move_id="grassyglide")
        grassy = _hit_fraction(grounded, foe, "grass", "physical", 70, 1, {"terrain": "grassyterrain"}, None, move_id="grassyglide")
        airborne = _hit_fraction(flying, foe, "grass", "physical", 70, 1, {"terrain": "grassyterrain"}, None, move_id="grassyglide")
        misty = _hit_fraction(mon("sylveon", ["fairy"], spa=110), foe, "fairy", "special", 95, 1, {"terrain": "mistyterrain"}, None, move_id="moonblast")
        bare = _hit_fraction(mon("sylveon", ["fairy"], spa=110), foe, "fairy", "special", 95, 1, {}, None, move_id="moonblast")
        self.assertAlmostEqual(grassy / plain, 1.3)
        self.assertAlmostEqual(airborne, _hit_fraction(flying, foe, "grass", "physical", 70, 1, {}, None, move_id="grassyglide"))
        self.assertAlmostEqual(misty, bare)

    def test_grassy_terrain_halves_earthquake(self):
        from battle_agent import _hit_fraction

        attacker = mon("garchomp", ["dragon", "ground"], atk=130)
        grounded = mon("incineroar", ["fire", "dark"])
        flying = mon("charizard", ["fire", "flying"])
        plain = _hit_fraction(attacker, grounded, "ground", "physical", 100, 1, {}, None, move_id="earthquake")
        grassy = _hit_fraction(attacker, grounded, "ground", "physical", 100, 1, {"terrain": "Grassy Terrain"}, None, move_id="earthquake")
        self.assertAlmostEqual(grassy / plain, 0.5)
        self.assertEqual(_hit_fraction(attacker, flying, "ground", "physical", 100, 1, {"terrain": "Grassy Terrain"}, None, move_id="earthquake"), 0)

    def test_ruin_abilities_lower_the_matching_stat(self):
        from battle_agent import _hit_fraction

        attacker = mon("chienpao", ["dark", "ice"], atk=120)
        foe = mon("incineroar", ["fire", "dark"])
        plain = _hit_fraction(attacker, foe, "dark", "physical", 80, 1, {}, None, move_id="throatchop")
        attacker["ability"] = "Sword of Ruin"
        ruined = _hit_fraction(attacker, foe, "dark", "physical", 80, 1, {}, None, move_id="throatchop")
        self.assertAlmostEqual(ruined / plain, 1 / 0.75, places=1)
        special = mon("fluttermane", ["ghost", "fairy"], spa=135)
        bare = _hit_fraction(special, foe, "fairy", "special", 95, 1, {}, None, move_id="moonblast")
        wall = dict(foe, ability="Vessel of Ruin")
        lowered = _hit_fraction(special, wall, "fairy", "special", 95, 1, {}, None, move_id="moonblast")
        self.assertAlmostEqual(lowered / bare, 0.75, places=1)

    def test_multiscale_halves_a_hit_at_full_hp(self):
        from battle_agent import _hit_fraction

        attacker = mon("garchomp", ["dragon", "ground"], atk=130)
        dragonite = mon("dragonite", ["dragon", "flying"], hp=91)
        dragonite["ability"] = "Multiscale"
        dragonite["current_hp"] = 200
        dragonite["max_hp"] = 200
        full = _hit_fraction(attacker, dragonite, "ice", "physical", 80, 1, {}, None, move_id="icepunch")
        dragonite["current_hp"] = 150
        chipped = _hit_fraction(attacker, dragonite, "ice", "physical", 80, 1, {}, None, move_id="icepunch")
        self.assertAlmostEqual(full * 200, chipped * 150 * 0.5, places=3)

    def test_unaware_ignores_the_foes_stages(self):
        from battle_agent import _hit_fraction

        attacker = mon("dondozo", ["water"], atk=100)
        attacker["ability"] = "Unaware"
        foe = mon("incineroar", ["fire", "dark"])
        foe["boosts"] = {"def": 2}
        ignored = _hit_fraction(attacker, foe, "water", "physical", 85, 1, {}, None, move_id="liquidation")
        foe["boosts"] = {}
        neutral = _hit_fraction(attacker, foe, "water", "physical", 85, 1, {}, None, move_id="liquidation")
        self.assertAlmostEqual(ignored, neutral)
        ordinary = mon("garchomp", ["dragon", "ground"], atk=100)
        foe["boosts"] = {"def": 2}
        boosted = _hit_fraction(ordinary, foe, "water", "physical", 85, 1, {}, None, move_id="liquidation")
        self.assertLess(boosted, neutral * 0.7)

    def test_gale_wings_gives_flying_moves_priority_at_full_hp(self):
        from battle_agent import _move_priority

        talonflame = mon("talonflame", ["fire", "flying"], atk=81)
        talonflame["ability"] = "Gale Wings"
        brave = {"move_id": "bravebird", "move_type": "flying", "base_power": 120, "priority": 0}
        tailwind = {"move_id": "tailwind", "move_type": "flying", "base_power": 0, "priority": 0}
        self.assertEqual(_move_priority(brave, talonflame, {}), 1)
        self.assertEqual(_move_priority(tailwind, talonflame, {}), 1)
        talonflame["current_hp"] = 50
        talonflame["max_hp"] = 150
        self.assertEqual(_move_priority(brave, talonflame, {}), 0)

    def test_good_as_gold_and_magic_bounce_stop_status_moves(self):
        from battle_agent import _score_status

        user = mon("amoonguss", ["grass", "poison"], spe=30)
        info = {"move_id": "spore", "base_power": 0, "accuracy": 1, "priority": 0, "move_type": "grass"}
        gold = mon("gholdengo", ["steel", "ghost"])
        gold["ability"] = "Good as Gold"
        bounce = mon("hatterene", ["psychic", "fairy"])
        bounce["ability"] = "Magic Bounce"
        open_target = mon("incineroar", ["fire", "dark"])
        observation = {"turn": 3}
        self.assertLess(_score_status(info, user, [gold], observation, target=1), 0)
        self.assertLess(_score_status(info, user, [bounce], observation, target=1), 0)
        self.assertGreater(_score_status(info, user, [open_target], observation, target=1), 30)

    def test_multihit_uses_the_move_table(self):
        from battle_agent import _hit_fraction, _multi_hit_multiplier

        self.assertGreater(_multi_hit_multiplier("populationbomb", None), 5)
        self.assertLess(_multi_hit_multiplier("populationbomb", None), 7)
        self.assertEqual(_multi_hit_multiplier("dragondarts", None), 2)
        self.assertEqual(_multi_hit_multiplier("tripleaxel", None), 6)
        attacker = mon("maushold", ["normal"], atk=75)
        attacker["ability"] = "No Ability"
        foe = mon("snorlax", ["normal"])
        foe["ability"] = "No Ability"
        foe["current_hp"] = 500
        foe["max_hp"] = 500
        single = _hit_fraction(attacker, foe, "normal", "physical", 20, 1, {}, None, move_id="tackle")
        bomb = _hit_fraction(attacker, foe, "normal", "physical", 20, 1, {}, None, move_id="populationbomb")
        darts = _hit_fraction(attacker, foe, "dragon", "physical", 50, 1, {}, None, move_id="dragondarts")
        one_dart = _hit_fraction(attacker, foe, "dragon", "physical", 50, 1, {}, None, move_id="dragonpulse")
        axel = _hit_fraction(attacker, foe, "ice", "physical", 20, 1, {}, None, move_id="tripleaxel")
        one_axel = _hit_fraction(attacker, foe, "ice", "physical", 20, 1, {}, None, move_id="iceshard")
        self.assertGreater(bomb, single * 4)
        self.assertGreater(darts, one_dart * 1.8)
        self.assertGreater(axel, one_axel * 4)

    def test_icy_wind_is_worth_the_speed_drop(self):
        from battle_agent import _score_move

        user = mon("cresselia", ["psychic"], spa=75, spe=85)
        foe = mon("fluttermane", ["ghost", "fairy"], spe=135, spd=135)
        foe["current_hp"] = 400
        foe["max_hp"] = 400
        observation = {"turn": 4, "active_pokemon": [user], "opponent_active_pokemon": [foe]}
        icy = {"move_id": "icywind", "base_power": 55, "category": "special", "move_type": "ice", "accuracy": 0.95, "priority": 0}
        plain = dict(icy, move_id="chillingwater")
        self.assertGreater(
            _score_move(icy, 1, user, [foe], observation),
            _score_move(plain, 1, user, [foe], observation) + 10,
        )

    def test_draco_meteor_is_taxed_for_the_special_attack_drop(self):
        from battle_agent import _score_move

        user = mon("archaludon", ["steel", "dragon"], spa=125)
        foe = mon("blissey", ["normal"], hp=255, spd=135)
        foe["current_hp"] = 600
        foe["max_hp"] = 600
        observation = {"turn": 4, "active_pokemon": [user], "opponent_active_pokemon": [foe]}
        draco = {"move_id": "dracometeor", "base_power": 130, "category": "special", "move_type": "dragon", "accuracy": 0.9, "priority": 0}
        plain = dict(draco, move_id="dragonpulse")
        self.assertLess(_score_move(draco, 1, user, [foe], observation), _score_move(plain, 1, user, [foe], observation) - 40)

    def test_recoil_is_subtracted_from_the_hit(self):
        from battle_agent import _score_move

        user = mon("rillaboom", ["grass"], atk=125, hp=100)
        user["current_hp"] = 200
        user["max_hp"] = 200
        foe = mon("snorlax", ["normal"], hp=160)
        foe["current_hp"] = 300
        foe["max_hp"] = 300
        observation = {"turn": 4, "active_pokemon": [user], "opponent_active_pokemon": [foe]}
        hammer = {"move_id": "woodhammer", "base_power": 120, "category": "physical", "move_type": "grass", "accuracy": 1, "priority": 0}
        plain = dict(hammer, move_id="powerwhip")
        self.assertLess(_score_move(hammer, 1, user, [foe], observation), _score_move(plain, 1, user, [foe], observation) - 10)
        rock = dict(user, ability="Rock Head")
        self.assertAlmostEqual(
            _score_move(hammer, 1, rock, [foe], observation),
            _score_move(plain, 1, rock, [foe], observation),
        )

    def test_close_combat_pays_for_the_defense_drop_when_the_foe_lives(self):
        from battle_agent import _score_move

        user = mon("ironhands", ["fighting", "electric"], atk=100, hp=154)
        user["current_hp"] = 240
        user["max_hp"] = 240
        foe = mon("snorlax", ["normal"], atk=110, hp=160)
        foe["moves"] = ["Body Slam"]
        foe["current_hp"] = 360
        foe["max_hp"] = 360
        observation = {"turn": 4, "active_pokemon": [user], "opponent_active_pokemon": [foe]}
        combat = {"move_id": "closecombat", "base_power": 120, "category": "physical", "move_type": "fighting", "accuracy": 1, "priority": 0}
        plain = dict(combat, move_id="brickbreak")
        plain["base_power"] = 120
        self.assertLess(_score_move(combat, 1, user, [foe], observation), _score_move(plain, 1, user, [foe], observation) - 10)

    def test_knock_off_beats_flare_blitz_while_the_item_works(self):
        from battle_agent import _knock_off_bonus, _score_move

        user = mon("incineroar", ["fire", "dark"], atk=115, hp=95)
        user["current_hp"] = 180
        user["max_hp"] = 180
        foe = mon("fluttermane", ["ghost", "fairy"], hp=55, spe=135)
        foe["ability"] = "Protosynthesis"
        foe["item"] = "Booster Energy"
        foe["current_hp"] = 140
        foe["max_hp"] = 140
        observation = {"turn": 4, "active_pokemon": [user], "opponent_active_pokemon": [foe]}
        knock = {"move_id": "knockoff", "base_power": 65, "category": "physical", "move_type": "dark", "accuracy": 1, "priority": 0}
        blitz = {"move_id": "flareblitz", "base_power": 120, "category": "physical", "move_type": "fire", "accuracy": 1, "priority": 0}
        self.assertGreater(_knock_off_bonus(foe), 0)
        self.assertGreater(_score_move(knock, 1, user, [foe], observation), _score_move(blitz, 1, user, [foe], observation))
        spent = dict(foe)
        spent["item"] = ""
        self.assertEqual(_knock_off_bonus(spent), 0)
        self.assertLess(_score_move(knock, 1, user, [spent], observation), _score_move(knock, 1, user, [foe], observation) - 30)

    def test_regenerator_pays_for_leaving_when_hurt(self):
        from battle_agent import _score_switch

        amoonguss = mon("amoonguss", ["grass", "poison"], hp=114)
        amoonguss["ability"] = "Regenerator"
        amoonguss["current_hp"] = 80
        amoonguss["max_hp"] = 160
        amoonguss["moves"] = ["Sludge Bomb"]
        incoming = mon("incineroar", ["fire", "dark"])
        foe = mon("snorlax", ["normal"])
        observation = {"turn": 4, "active_pokemon": [amoonguss, incoming], "opponent_active_pokemon": [foe]}
        healed = _score_switch(incoming, amoonguss, [foe], observation)
        plain = dict(amoonguss, ability="")
        self.assertGreater(healed, _score_switch(incoming, plain, [foe], observation) + 25)
        full = dict(amoonguss, current_hp=160)
        self.assertAlmostEqual(_score_switch(incoming, full, [foe], observation), _score_switch(incoming, dict(full, ability=""), [foe], observation))

    def test_sucker_punch_misses_when_the_foe_will_not_attack(self):
        from battle_agent import _score_move

        user = mon("chienpao", ["dark", "ice"], atk=120, spe=135)
        observation = {"turn": 4, "active_pokemon": [user]}
        punch = {"move_id": "suckerpunch", "base_power": 70, "category": "physical", "move_type": "dark", "accuracy": 1, "priority": 1}
        attacker = mon("garchomp", ["dragon", "ground"], atk=130)
        attacker["moves"] = ["Earthquake"]
        status = mon("amoonguss", ["grass", "poison"])
        status["moves"] = ["Spore"]
        low = mon("incineroar", ["fire", "dark"], atk=115)
        low["moves"] = ["Flare Blitz"]
        low["current_hp"] = 30
        low["max_hp"] = 180
        board = dict(observation, opponent_active_pokemon=[low], opponent_team=[low, mon("snorlax", ["normal"])])
        self.assertGreater(_score_move(punch, 1, user, [attacker], dict(observation, opponent_active_pokemon=[attacker])), 0)
        self.assertLess(_score_move(punch, 1, user, [status], dict(observation, opponent_active_pokemon=[status])), 0)
        self.assertLess(_score_move(punch, 1, user, [low], board), 0)

    def test_sound_ball_and_powder_moves_respect_immunities(self):
        from battle_agent import _hit_fraction, _score_status

        user = mon("sylveon", ["fairy"], spa=110)
        normal = mon("incineroar", ["fire", "dark"])
        deaf = dict(normal, ability="Soundproof")
        sound = _hit_fraction(user, deaf, "normal", "special", 90, 1, {}, None, move_id="hypervoice")
        self.assertEqual(sound, 0)
        self.assertGreater(_hit_fraction(user, normal, "normal", "special", 90, 1, {}, None, move_id="hypervoice"), 0)
        armored = dict(normal, ability="Bulletproof")
        self.assertEqual(_hit_fraction(user, armored, "grass", "special", 90, 1, {}, None, move_id="energyball"), 0)
        spore = {"move_id": "spore", "base_power": 0, "accuracy": 1, "priority": 0, "move_type": "grass"}
        grass = mon("rillaboom", ["grass"])
        goggles = dict(normal, item="Safety Goggles")
        self.assertLess(_score_status(spore, user, [grass], {"turn": 3}, target=1), 0)
        self.assertLess(_score_status(spore, user, [goggles], {"turn": 3}, target=1), 0)

    def test_eruption_weakens_as_hp_falls(self):
        from battle_agent import _hit_fraction

        torkoal = mon("torkoal", ["fire"], spa=109)
        torkoal["current_hp"] = 200
        torkoal["max_hp"] = 200
        foe = mon("incineroar", ["fire", "dark"], spd=90)
        full = _hit_fraction(torkoal, foe, "fire", "special", 150, 1, {}, None, move_id="eruption")
        torkoal["current_hp"] = 100
        half = _hit_fraction(torkoal, foe, "fire", "special", 150, 1, {}, None, move_id="eruption")
        self.assertLess(half, full * 0.6)
        self.assertGreater(half, full * 0.4)

    def test_a_chip_into_eruption_beats_a_harder_hit_on_the_partner(self):
        from battle_agent import _hp_cut_bonus, _score_move

        user = mon("incineroar", ["fire", "dark"], spa=90, spe=60)
        partner = mon("indeedee", ["psychic", "normal"], hp=60, spd=40)
        torkoal = mon("torkoal", ["fire"], spa=140, hp=140, spd=120, spe=20)
        torkoal["moves"] = ["Eruption"]
        torkoal["current_hp"] = 250
        torkoal["max_hp"] = 250
        other = mon("snorlax", ["normal"], hp=110, spd=70)
        other["base_stats"]["def"] = 70
        other["moves"] = ["Body Slam"]
        other["current_hp"] = 180
        other["max_hp"] = 180
        observation = {
            "turn": 2,
            "weather": "sun",
            "active_pokemon": [user, partner],
            "opponent_active_pokemon": [torkoal, other],
        }
        hit = {"move_id": "snarl", "base_power": 55, "category": "special", "move_type": "dark", "accuracy": 1, "priority": 0}
        into_torkoal = _score_move(hit, 1, user, [torkoal, other], observation)
        into_other = _score_move(hit, 2, user, [torkoal, other], observation)
        self.assertGreater(into_torkoal, into_other)
        plain = dict(torkoal)
        plain["moves"] = ["Heat Wave"]
        self.assertGreater(into_torkoal, _score_move(hit, 1, user, [plain, other], observation) + 8)
        self.assertGreater(_hp_cut_bonus(torkoal, 0.2, observation, user), 0)
        self.assertEqual(_hp_cut_bonus(torkoal, 1.0, observation, user), 0)
        spout = mon("kyogre", ["water"], spa=150, hp=100, spd=90)
        spout["moves"] = ["Water Spout"]
        dragon = mon("regidrago", ["dragon"], spa=150, hp=100, spd=50)
        dragon["moves"] = ["Dragon Energy"]
        self.assertGreater(_hp_cut_bonus(spout, 0.2, observation, user), 0)
        self.assertGreater(_hp_cut_bonus(dragon, 0.2, observation, user), 0)

    def test_chipping_flail_does_not_raise_the_score(self):
        from battle_agent import _hp_cut_bonus, _score_move

        user = mon("incineroar", ["fire", "dark"], atk=160, spe=60)
        flail = mon("hawlucha", ["fighting", "flying"], hp=80, spe=118)
        flail["moves"] = ["Flail"]
        flail["current_hp"] = 100
        flail["max_hp"] = 100
        plain = mon("hawlucha", ["fighting", "flying"], hp=80, spe=118)
        plain["moves"] = ["Acrobatics"]
        plain["current_hp"] = 100
        plain["max_hp"] = 100
        observation = {"turn": 3, "active_pokemon": [user]}
        hit = {"move_id": "knockoff", "base_power": 65, "category": "physical", "move_type": "dark", "accuracy": 1, "priority": 0}
        self.assertLess(_hp_cut_bonus(flail, 0.5, observation, user), 0)
        self.assertLess(
            _score_move(hit, 1, user, [flail], observation),
            _score_move(hit, 1, user, [plain], observation),
        )

    def test_a_card_that_completes_the_opponents_core_is_denied(self):
        from battle_agent import _deny_bonus

        use_draft_prior({
            "pokemon": {
                "torkoal": {"name": "Torkoal", "games": 20, "win_rate": 0.5},
                "ironbundle": {"name": "Iron Bundle", "games": 200, "win_rate": 0.55},
            },
            "pairs": {"pelipper|torkoal": {"games": 400, "win_rate": 0.7}},
        })
        state = _draft_state(
            [
                {"card_id": "vgc-iron-bundle", "species": "Iron Bundle"},
                {"card_id": "vgc-torkoal", "species": "Torkoal"},
            ],
            [],
        )
        state["observation"]["rosters"]["them"] = [{"species": "Pelipper"}]
        self.assertGreater(_deny_bonus("torkoal", ["Pelipper"]), 500)
        self.assertEqual(_deny_bonus("torkoal", []), 0)
        self.assertEqual(battle_action(state)["action"]["card_id"], "vgc-torkoal")

    def test_a_missing_role_is_worth_drafting(self):
        from battle_agent import ROLE_BONUS, _card_roles, _draft_score

        use_known_sets({
            "incineroar": {"ability": "Intimidate", "item": "", "moves": ["Fake Out", "Knock Off"]},
        })
        use_draft_prior({
            "pokemon": {"incineroar": {"name": "Incineroar", "games": 40, "win_rate": 0.5}},
            "pairs": {},
        })
        self.assertEqual(_card_roles("incineroar"), {"intimidate", "fakeout"})
        open_role = _draft_score("incineroar", [])
        covered = _draft_score("incineroar", ["Incineroar"])
        self.assertAlmostEqual(open_role - covered, 2 * ROLE_BONUS)

    def test_trick_room_reverses_the_draft_speed_term(self):
        from battle_agent import DRAFT_SPEED_WEIGHT, _draft_score, base_stat

        use_known_sets({
            "hatterene": {"ability": "Magic Bounce", "item": "", "moves": ["Trick Room"]},
        })
        use_draft_prior({
            "pokemon": {
                "torkoal": {"name": "Torkoal", "games": 40, "win_rate": 0.5},
                "ironbundle": {"name": "Iron Bundle", "games": 40, "win_rate": 0.5},
            },
            "pairs": {},
        })
        spe = base_stat({"species": "torkoal"}, "spe")
        gain = _draft_score("torkoal", ["Hatterene"]) - _draft_score("torkoal", [])
        self.assertAlmostEqual(gain, DRAFT_SPEED_WEIGHT * ((80 - spe) - spe))
        self.assertLess(_draft_score("ironbundle", ["Hatterene"]), _draft_score("ironbundle", []))
        from battle_agent import _draft_speed_term

        self.assertAlmostEqual(
            _draft_speed_term("torkoal", [], ["Hatterene"]),
            DRAFT_SPEED_WEIGHT * 0.5 * (80 - spe),
        )
        self.assertAlmostEqual(_draft_speed_term("torkoal", [], []), DRAFT_SPEED_WEIGHT * spe)


class RealPoolTests(unittest.TestCase):
    def tearDown(self):
        use_known_sets(None)

    def _load(self) -> dict:
        from battle_agent import _read_pool_cards

        cards = _read_pool_cards(Path(__file__).resolve().parent / "draft_pool.csv")
        use_known_sets(cards)
        return cards

    def test_the_real_pool_has_the_roles_the_draft_looks_for(self):
        from battle_agent import _card_roles

        cards = self._load()
        self.assertEqual(cards["rillaboom"]["ability"], "Grassy Surge")
        self.assertIn("Grassy Glide", cards["rillaboom"]["moves"])
        self.assertIn("Fake Out", cards["rillaboom"]["moves"])
        self.assertTrue({"fakeout", "intimidate"} <= _card_roles("incineroar"))
        self.assertIn("redirect", _card_roles("amoonguss"))
        self.assertIn("speed", _card_roles("grimmsnarl"))
        self.assertIn("speed", _card_roles("whimsicott"))
        self.assertEqual(cards["dragonite"]["ability"], "Multiscale")
        self.assertEqual(cards["dondozo"]["ability"], "Unaware")
        self.assertEqual(cards["chienpao"]["ability"], "Sword of Ruin")

    def test_pool_rillaboom_uses_grassy_glide_under_terrain(self):
        self._load()
        rillaboom = mon("rillaboom", ["grass"], atk=125, spe=85)
        rillaboom["current_hp"] = 40
        rillaboom["max_hp"] = 200
        foe = mon("fluttermane", ["ghost", "fairy"], spa=200, spe=135)
        foe["moves"] = ["Moonblast"]
        moves = [("grassyglide", None, None, None, None), ("woodhammer", None, None, None, None)]
        action = _turn(rillaboom, [foe], moves, field={"terrain": "Grassy Terrain"})
        self.assertEqual(action["slot_0"]["move_id"], "grassyglide")

    def test_pool_amoonguss_spores_instead_of_chipping(self):
        self._load()
        amoonguss = mon("amoonguss", ["grass", "poison"], spa=85, spe=30)
        foe = mon("fluttermane", ["ghost", "fairy"], spa=165, spe=135)
        foe["moves"] = ["Moonblast"]
        foe["current_hp"] = 500
        foe["max_hp"] = 500
        moves = [("spore", None, None, None, None), ("sludgebomb", None, None, None, None)]
        self.assertEqual(_turn(amoonguss, [foe], moves)["slot_0"]["move_id"], "spore")


class FieldRuleTests(unittest.TestCase):
    def setUp(self):
        use_dataset(None)
        use_known_sets(None)

    def _board(self, user, foe, weather=None):
        partner = mon("incineroar", ["fire", "dark"], spe=60)
        observation = {
            "turn": 3,
            "active_pokemon": [user, partner],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        if weather:
            observation["weather"] = weather
        return observation

    def test_hurricane_thunder_and_bleakwind_are_certain_in_rain(self):
        from battle_agent import _field_accuracy, _score_move

        user = mon("pelipper", ["water", "flying"], spa=90, spe=100)
        foe = mon("rillaboom", ["grass"], spd=80, spe=40)
        dry = {"turn": 3, "active_pokemon": [user, mon("incineroar", ["fire", "dark"])], "opponent_active_pokemon": [foe]}
        rain = {**dry, "weather": "RainDance"}
        for move_id in ("hurricane", "thunder", "bleakwindstorm"):
            self.assertEqual(_field_accuracy(move_id, 0.7, dry), 0.7)
            self.assertEqual(_field_accuracy(move_id, 0.7, rain), 1.0)
        info = {
            "move_id": "hurricane",
            "move_type": "flying",
            "category": "special",
            "base_power": 110,
            "accuracy": 0.7,
            "priority": 0,
        }
        self.assertGreater(
            _score_move(info, 1, user, [foe], rain, 0),
            _score_move(info, 1, user, [foe], dry, 0),
        )

    def test_sand_raises_rock_special_defense_and_chips_everyone_else(self):
        from battle_agent import _hit_fraction, _pressure

        user = mon("gardevoir", ["psychic", "fairy"], spa=130, spe=80)
        rock = mon("garganacl", ["rock"], spd=110, hp=100)
        clear = _hit_fraction(user, rock, "psychic", "special", 90, 1, {}, None, move_id="psychic")
        sand = _hit_fraction(user, rock, "psychic", "special", 90, 1, {"weather": "sandstorm"}, None, move_id="psychic")
        # The damage formula's flat +2 means the ratio sits just under the 1.5 defense boost.
        self.assertGreater(clear / sand, 1.4)
        self.assertLess(clear / sand, 1.5)
        idle = mon("blissey", ["normal"], spa=20, spe=20)
        idle["moves"] = ["Protect"]
        plain = mon("snorlax", ["normal"], hp=160)
        self.assertAlmostEqual(
            _pressure(plain, [idle], {"weather": "sandstorm"}) - _pressure(plain, [idle], {}),
            1 / 16,
        )
        self.assertEqual(_pressure(rock, [idle], {"weather": "sandstorm"}), _pressure(rock, [idle], {}))

    def test_wide_guard_makes_a_spread_miss(self):
        from battle_agent import _score_move

        user = mon("garchomp", ["dragon", "ground"], atk=140, spe=100)
        foe = mon("incineroar", ["fire", "dark"], hp=95, spe=60)
        foe["base_stats"]["def"] = 70
        foe["current_hp"] = 40
        foe["max_hp"] = 200
        other = mon("rillaboom", ["grass"], hp=100, spe=70)
        other["base_stats"]["def"] = 70
        other["current_hp"] = 40
        other["max_hp"] = 200
        quake = {
            "move_id": "earthquake",
            "move_type": "ground",
            "category": "physical",
            "base_power": 100,
            "accuracy": 1,
            "priority": 0,
        }
        slam = {**quake, "move_id": "bodyslam", "move_type": "normal", "base_power": 85}
        board = self._board(user, foe)
        board["opponent_active_pokemon"] = [foe, other]
        open_quake = _score_move(quake, 0, user, [foe, other], board, 0)
        open_slam = _score_move(slam, 1, user, [foe, other], board, 0)
        self.assertGreater(open_quake, open_slam)
        foe["moves"] = ["Wide Guard", "Flare Blitz"]
        guarded = _score_move(quake, 0, user, [foe, other], board, 0)
        self.assertLess(guarded, open_slam)
        up = {**board, "opponent_side_conditions": ["wideguard"]}
        self.assertEqual(_score_move(quake, 0, user, [foe, other], up, 0), -20)

    def test_a_choice_item_locks_the_move_until_a_switch(self):
        from battle_agent import _score_move

        holder = mon("gardevoir", ["psychic", "fairy"], spa=130, spe=80)
        holder["item"] = "Choice Specs"
        holder["moves"] = ["Thunderbolt", "Moonblast"]
        partner = mon("incineroar", ["fire", "dark"], spe=60)
        foe = mon("blastoise", ["water"], spd=80, spe=50)
        observation = {
            "turn": 1,
            "_session_id": "choice-lock",
            "active_pokemon": [holder, partner],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }
        choose_doubles_turn(observation, {
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "thunderbolt", "move_type": "electric", "category": "special", "base_power": 90, "targets": [1]},
                ]},
                {"slot": 1, "options": [{"type": "pass"}]},
            ],
        })
        later = {**observation, "turn": 2}
        bolt = {
            "move_id": "thunderbolt",
            "move_type": "electric",
            "category": "special",
            "base_power": 90,
            "accuracy": 1,
            "priority": 0,
        }
        blast = {**bolt, "move_id": "moonblast", "move_type": "fairy", "base_power": 95}
        self.assertGreater(_score_move(bolt, 1, holder, [foe], later, 0), 0)
        self.assertEqual(_score_move(blast, 1, holder, [foe], later, 0), -20)
        switched = mon("garchomp", ["dragon", "ground"], atk=140, spe=100)
        switched["item"] = "Choice Band"
        freed = {**later, "active_pokemon": [switched, partner]}
        outrage = {**bolt, "move_id": "outrage", "move_type": "dragon", "category": "physical", "base_power": 120}
        self.assertGreater(_score_move(outrage, 1, switched, [foe], freed, 0), 0)

    def test_helping_hand_is_half_the_partners_hit(self):
        from battle_agent import _helping_hand_bonus, _score_move

        attacker = mon("typhlosion", ["fire"], spa=160, spe=100)
        foe = mon("ferrothorn", ["grass", "steel"], spd=60, spe=40)
        info = {
            "move_id": "eruption",
            "move_type": "fire",
            "category": "special",
            "base_power": 150,
            "accuracy": 1,
            "priority": 0,
        }
        board = self._board(attacker, foe)
        hit = _score_move(info, 1, attacker, [foe], board, 1)
        attack = {"kind": "move", "info": info}
        support = {"kind": "move", "info": {"move_id": "helpinghand", "base_power": 0}}
        self.assertGreater(hit, 0)
        self.assertAlmostEqual(_helping_hand_bonus(support, attack, {id(attack): hit}), 0.5 * hit)

    def test_follow_me_keeps_the_partners_attack(self):
        attacker = mon("typhlosion", ["fire"], spa=160, spe=40, spd=40, hp=70)
        attacker["current_hp"] = 80
        attacker["max_hp"] = 200
        redirector = mon("indeedee", ["psychic", "normal"], hp=90, spd=140, spe=50)
        foe = mon("dragapult", ["dragon", "ghost"], spa=150, spe=142, spd=40, hp=60)
        foe["current_hp"] = 30
        foe["max_hp"] = 160
        foe["moves"] = ["Shadow Ball"]
        action = choose_doubles_turn({
            "turn": 4,
            "_session_id": "follow-me",
            "active_pokemon": [attacker, redirector],
            "opponent_active_pokemon": [foe, {"fainted": True}],
        }, {
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "flamethrower", "move_type": "fire", "category": "special", "base_power": 90, "targets": [1]},
                    {"type": "move", "move_id": "protect", "targets": [0]},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "followme", "targets": [0]},
                    {"type": "move", "move_id": "tackle", "move_type": "normal", "category": "physical", "base_power": 40, "targets": [1]},
                ]},
            ],
        }, commit=False)
        self.assertEqual(action["slot_0"]["move_id"], "flamethrower")
        self.assertEqual(action["slot_1"]["move_id"], "followme")

    def test_a_threatened_partner_can_leave_after_the_free_switch(self):
        use_squads(None)
        pelipper = mon("pelipper", ["water", "flying"], spa=90, spe=65, hp=60)
        pelipper["ability"] = "Drizzle"
        pelipper["moves"] = ["Hurricane", "Weather Ball", "Protect"]
        safe = mon("archaludon", ["steel", "dragon"], spa=140, spe=86, hp=90, df=140)
        safe["base_stats"]["def"] = 140
        safe["moves"] = ["Flash Cannon", "Protect"]
        partner = mon("amoonguss", ["grass", "poison"], spa=85, spe=30, hp=114)
        partner["current_hp"] = 1
        partner["max_hp"] = 200
        partner["moves"] = ["Spore", "Pollen Puff"]
        foe = mon("incineroar", ["fire", "dark"], atk=160, spe=90, hp=95)
        foe["moves"] = ["Flare Blitz"]
        team = [pelipper, safe, partner]
        observation = {
            "turn": 4,
            "_session_id": "partner-leaves",
            "active_pokemon": [{"species": "tornadus", "fainted": True}, partner],
            "opponent_active_pokemon": [foe, {"fainted": True}],
            "team": team,
            "your_roster": team,
        }
        choose_doubles_turn(observation, {
            "slots": [
                {"slot": 0, "options": [{"type": "switch", "species": "pelipper"}]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "spore", "targets": [1]},
                ]},
            ],
        })
        nxt = choose_doubles_turn({
            **observation,
            "turn": 5,
            "active_pokemon": [pelipper, partner],
        }, {
            "slots": [
                {"slot": 0, "options": [
                    {"type": "move", "move_id": "hurricane", "move_type": "flying", "category": "special", "base_power": 110, "accuracy": 0.7, "targets": [1]},
                    {"type": "switch", "species": "archaludon"},
                ]},
                {"slot": 1, "options": [
                    {"type": "move", "move_id": "spore", "targets": [1]},
                    {"type": "switch", "species": "archaludon"},
                ]},
            ],
        }, commit=False)
        self.assertNotEqual(nxt["slot_0"]["type"], "switch")
        self.assertEqual(nxt["slot_1"], {"type": "switch", "species": "archaludon"})


if __name__ == "__main__":
    unittest.main()
