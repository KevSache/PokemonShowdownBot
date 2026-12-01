"""Tests for the doubles battle policy."""

from __future__ import annotations

import csv
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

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
                    ]},
                    {"slot": 1, "options": [{"type": "pass"}]},
                ],
            }
            action = choose_doubles_turn(observation, template)
            self.assertEqual(action["slot_0"], {"type": "move", "move_id": "fakeout", "target": 2})

            threat["ability"] = "Inner Focus"
            shielded = choose_doubles_turn(observation, template)
            self.assertEqual(shielded["slot_0"]["target"], 1)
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
            foe["current_hp"] = 250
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
                mon("incineroar", ["fire", "dark"], spe=60),
                mon("rillaboom", ["grass"], spe=85),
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

        observation["turn"] = 6
        observation["side_conditions"] = ["tailwind"]
        later = choose_doubles_turn(observation, template)
        self.assertNotEqual(later["slot_0"]["move_id"], "tailwind")

    def test_only_one_prankster_sets_tailwind(self):
        whim = mon("whimsicott", ["grass", "fairy"], spa=77, spe=116)
        whim["ability"] = "Prankster"
        torn = mon("tornadus", ["flying"], spa=125, spe=111)
        torn["ability"] = "Prankster"
        wall = mon("blissey", ["normal"], hp=255, spd=135)
        wall["current_hp"] = 500
        wall["max_hp"] = 500
        observation = {
            "turn": 1,
            "active_pokemon": [whim, torn],
            "opponent_active_pokemon": [wall, mon("snorlax", ["normal"], hp=160)],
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
        arch["base_stats"]["def"] = 140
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

    def test_formula_rewards_win_rate_and_sample_size(self):
        self.assertAlmostEqual(usage_score(10, 0.6), 20.0)
        self.assertAlmostEqual(usage_score(10, 0.1), 10.0)
        self.assertGreater(usage_score(10, 0.8), usage_score(10, 0.6))
        self.assertGreater(usage_score(30, 0.5), usage_score(10, 0.5))

    def test_first_pick_uses_the_species_record(self):
        use_draft_prior({
            "pokemon": {
                "pelipper": {"name": "Pelipper", "games": 400, "win_rate": 0.55},
                "magikarp": {"name": "Magikarp", "games": 8, "win_rate": 0.4},
            },
            "pairs": {},
        })
        state = _draft_state(
            [{"card_id": "vgc-magikarp", "species": "Magikarp"}, {"card_id": "vgc-pelipper", "species": "Pelipper"}],
            [],
        )
        call = battle_action(state)
        self.assertEqual(call["action"], {"type": "draft_pick", "card_id": "vgc-pelipper"})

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


class CheckTests(unittest.TestCase):
    def test_groq_can_replace_a_failed_fake_out(self):
        from move_check import review_decision

        decision, state = _check_turn()
        reply = (
            '{"verdict":"fail","failure":"fakeout","replacement":'
            '{"slot_0":{"type":"move","move_id":"knockoff","target":1},"slot_1":{"type":"pass"}}}'
        )
        output = io.StringIO()
        with redirect_stdout(output):
            reviewed = review_decision(decision, state, post=lambda prompt: reply)
        text = output.getvalue()
        self.assertIn("slot 0: move fakeout target 1 | move knockoff target 1", text)
        self.assertIn("program: slot 0 move fakeout target 1 | slot 1 pass", text)
        self.assertIn("ai: fail fakeout", text)
        self.assertIn("played: slot 0 move knockoff target 1 | slot 1 pass", text)
        self.assertEqual(reviewed["action"]["slot_0"]["move_id"], "knockoff")
        self.assertIn("Check: fail fakeout.", reviewed["reasoning_summary"])

    def test_an_agreement_keeps_the_program_action(self):
        from move_check import review_decision

        decision, state = _check_turn()
        output = io.StringIO()
        with redirect_stdout(output):
            reviewed = review_decision(decision, state, post=lambda prompt: '{"verdict":"ok"}')
        self.assertIn("ai: ok", output.getvalue())
        self.assertEqual(reviewed["action"]["slot_0"]["move_id"], "fakeout")

    def test_an_illegal_or_unreadable_reply_is_ignored(self):
        from move_check import review_decision

        decision, state = _check_turn()
        illegal = (
            '{"verdict":"fail","failure":"fakeout","replacement":'
            '{"slot_0":{"type":"move","move_id":"tackle","target":1},"slot_1":{"type":"pass"}}}'
        )
        output = io.StringIO()
        with redirect_stdout(output):
            reviewed = review_decision(decision, state, post=lambda prompt: illegal)
        self.assertIn("ai: kept (illegal fakeout)", output.getvalue())
        self.assertEqual(reviewed["action"]["slot_0"]["move_id"], "fakeout")

        output = io.StringIO()
        with redirect_stdout(output):
            reviewed = review_decision(decision, state, post=lambda prompt: "I would switch")
        self.assertIn("ai: kept (unreadable reply)", output.getvalue())
        self.assertEqual(reviewed["action"]["slot_0"]["move_id"], "fakeout")

    def test_a_missing_key_keeps_the_action_without_calling_out(self):
        import os

        from move_check import review_decision

        saved = {name: os.environ.get(name) for name in ("LLM_API_KEY", "GROQ_API_KEY")}
        os.environ["LLM_API_KEY"] = ""
        os.environ["GROQ_API_KEY"] = ""
        try:
            decision, state = _check_turn()
            output = io.StringIO()
            with redirect_stdout(output):
                reviewed = review_decision(decision, state)
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        self.assertIn("ai: kept (no API key)", output.getvalue())
        self.assertIn("options:", output.getvalue())
        self.assertEqual(reviewed["action"]["slot_0"]["move_id"], "fakeout")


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


if __name__ == "__main__":
    unittest.main()
