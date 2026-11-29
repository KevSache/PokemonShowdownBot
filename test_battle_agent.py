"""Tests for the doubles battle policy."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout

from battle_agent import (
    battle_action,
    choose_doubles_turn,
    choose_lineup,
    effectiveness,
    usage_score,
    use_dataset,
    use_draft_prior,
)


def setUpModule():
    use_dataset(None)
    use_draft_prior(None)


def mon(species: str, types: list[str], **stats: int) -> dict:
    base = {"hp": 90, "atk": 100, "def": 90, "spa": 100, "spd": 90, "spe": 80}
    base.update(stats)
    return {"species": species, "types": types, "base_stats": base}


class TypeChartTests(unittest.TestCase):
    def test_standard_matchups(self):
        self.assertEqual(effectiveness("water", ["fire"]), 2)
        self.assertEqual(effectiveness("electric", ["ground"]), 0)
        self.assertEqual(effectiveness("ground", ["steel"]), 2)
        self.assertEqual(effectiveness("electric", ["steel"]), 0.5)
        self.assertEqual(effectiveness("dragon", ["fairy"]), 0)


class LineupTests(unittest.TestCase):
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


class DraftTests(unittest.TestCase):
    def tearDown(self):
        use_draft_prior(None)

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

    def test_draft_and_preview_print_the_top_duos(self):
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
        draft_text = draft_output.getvalue()
        self.assertIn("Archaludon + Pelipper", draft_text)
        self.assertIn("200 games", draft_text)
        self.assertIn("140-60", draft_text)
        self.assertIn("win 70.0%", draft_text)

        preview_output = io.StringIO()
        with redirect_stdout(preview_output):
            choose_lineup(
                {
                    "your_roster": [mon("archaludon", ["steel", "dragon"]), mon("pelipper", ["water", "flying"])],
                    "opponent_roster": [mon("incineroar", ["fire", "dark"]), mon("amoonguss", ["grass", "poison"])],
                },
                {"roster": ["archaludon", "pelipper"]},
            )
        preview_text = preview_output.getvalue()
        self.assertIn("[team preview] our top duos:", preview_text)
        self.assertIn("Archaludon + Pelipper", preview_text)
        self.assertIn("Bring:", preview_text)
        self.assertIn("Lead:", preview_text)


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


if __name__ == "__main__":
    unittest.main()
