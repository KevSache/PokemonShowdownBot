# Battle decisions

`battle_agent.py` chooses the two in-game decisions for `pokemon_vgc_doubles_draft`: the Team Preview lineup, and one doubles action each turn. `battle_action(state)` turns a `get_game_state` payload into `play_action` arguments. It does not draft.

Both decisions rank options with the same type chart and a level-50 stat estimate. The highest score is played. A tie keeps the earlier roster entry at preview, and on a turn it keeps a move ahead of a switch ahead of a pass, then the earlier move id and target.

Species ids submitted to the server are the strings from the legal template. Punctuation and case are ignored only when matching a Pokémon to its types and stats.

## Shared estimates

**Type matchup.** For an attacking type and the defender's types, the usual chart multipliers are multiplied together. A missing pair is 1. An immunity is 0.

At Team Preview the Pokémon's own types stand in for its moves. Offense is the best of those types into the foe. Defense is `1 / hit`, where `hit` is the foe's best type into us, or 2 when we are immune. A Pokémon with no listed types is treated as a neutral attacker. A foe with no listed types is treated as Normal on defense.

**Level-50 stat.** Base stat, EV, and nature are used when the observation includes them. A missing base stat is 80, and missing EVs are 0. The stat is the usual level-50 formula with 31 IVs, then a nature multiplier of 1.1 or 0.9, then the in-battle stage multiplier. Tailwind doubles Speed. Trick Room reverses who is "faster" when a field name contains `trickroom`.

**HP.** Current HP is used when the observation has it. Otherwise the remaining HP is the HP fraction times max HP, or a level-50 estimate from base HP.

## Team Preview

The legal roster is the template's species list. Types and base stats come from `observation.your_roster`. A bare name in the template does not replace a roster entry that already has types.

Every way to bring 4 of the 6, and every way to lead 2 of those 4, is scored. That is 90 lineups. With fewer than 4 Pokémon on the roster, every available Pokémon is brought and the first two lead.

For each brought Pokémon the score adds:

- `0.55` times average offense against the opposing roster
- `0.35` times average defense against that roster
- `0.10` times level-50 Speed divided by 200

Each of that Pokémon's types is counted on the four. Every copy of a type past the second costs `0.08`, so three Grass types cost `0.08` and four cost `0.16`.

The two leads are scored a second time, on top of the bring score:

- `1.00` times average offense
- `0.25` times average defense
- `0.10` times Speed divided by 200

Leads therefore need to hit the opposing six, not only survive them. The bench pair still has to be worth bringing, because a lead bonus cannot make up for two Pokémon that are both walled. The action lists the two leads first inside `bring`. `leads` is those same two species.

There is no read of the opponent's likely lead pair. Every opposing Pokémon counts equally, because preview happens before the battle.

## Replay priors

`set_dataset.json` is built from the cached public 4v4 Doubles Draft replays by `build_set_dataset.py`. Only games with the most common ruleset are counted. A move, ability, or item is recorded only when the log revealed it, and its share is out of the games where that slot was revealed, not out of every appearance.

The battle agent loads this file on the first decision. A revealed value on the live Pokémon always wins. Otherwise:

- A move is assumed when its share is at least 12%. At most four damaging moves are kept. Team Preview offense and defense use those move types instead of the species' own types, so coverage such as Close Combat on a non-Fighting Pokémon counts.
- An ability is assumed when its share is at least 25%. Intimidate lowers a physical attack by one stage when the attacker's Attack boost is still zero. Huge Power and Pure Power double Attack. Technician boosts a move of 60 power or less. Adaptability raises STAB from 1.5 to 2. Levitate, Earth Eater, and the absorb abilities (Water Absorb, Storm Drain, Dry Skin, Volt Absorb, Lightning Rod, Motor Drive, Flash Fire, Well-Baked Body, Sap Sipper) make that attack score as an immunity.
- An item is assumed when its share is at least 20%. Life Orb is 1.3, Choice Band and Choice Specs are 1.5 for the matching category, Expert Belt is 1.2 on a super-effective hit, and a type-boosting item such as Mystic Water is 1.2. Assault Vest and Eviolite raise the defender's relevant defense by 1.5. Air Balloon is treated as a Ground immunity.

During a turn, the same prior estimates how hard the opponent's unrevealed set hits the active Pokémon. Protect adds up to 36 points from that fraction of remaining HP. A switch adds 25 times the difference in that pressure between the active Pokémon and the switch-in. Once the log has revealed the move, ability, or item, the prior for that slot is not used.

Rebuild the file after the replay cache grows:

```
python build_set_dataset.py
```

## Scoring a doubles turn

The legal action is the `doubles_turn` template. Each slot is expanded into concrete choices:

- A move becomes one choice per listed target. A damaging move is not aimed at an ally (`-1` or `-2`) when a foe or field target is also legal, unless the move is Helping Hand, Coaching, Pollen Puff, Heal Pulse, Life Dew, or Jungle Healing.
- A switch is one choice, using the species string the template offered.
- Pass is one choice and scores 0.
- A move with 0 PP is dropped.
- If `force_switch` is set for that slot, moves are dropped. The slot must switch or pass.

Targets follow the platform. `1` and `2` are the opponent's board positions, `-1` and `-2` are ours, and `0` needs no target. A target of `0` with base power hits every live opposing Pokémon. Two live foes make that a spread move, and its damage is multiplied by `0.75`.

Move details on the template are filled from `observation.available_moves` when the move id matches. Unknown power is 60, or 0 for Protect, speed control, redirection, Helping Hand, and setup moves. Accuracy above 1 is treated as a percent.

Each slot's choices are scored alone. Then every pair is scored as:

```
slot 0 + slot 1 + synergy − friendly fire from slot 0 − friendly fire from slot 1
```

Two pairs are discarded before that sum: both slots passing, and both slots switching into the same species. When both actives are fainted and only one reserve is legal, the search keeps one switch and one pass. A switch off a fainted Pokémon scores at least 30, so it beats pass.

### Damaging moves

Damage uses the standard level-50 roll before the random factor:

```
((2 * 50 / 5 + 2) * power * attack / defense) / 50 + 2
```

Physical moves use Attack and Defense. Special moves use Special Attack and Special Defense. If the category is missing, the higher of those two attack-to-defense ratios is used. The result is multiplied by STAB (`1.5` when the move type is one of the user's types), type effectiveness, accuracy, sun or rain, and a screen.

Sun multiplies Fire by `1.5` and Water by `0.5`. Rain does the opposite. Reflect, Light Screen, and Aurora Veil on the opposing side multiply the matching category by `2/3`. Aurora Veil applies to both.

The score for one foe is `100 * damage / remaining HP`. Each foe that would be knocked out adds `35`. An immunity, or any other case that deals no damage, scores `-20`. A move with no legal recipient scores `-15`.

A damaging priority move adds `18` when the user is slower than a live target, after Tailwind and Trick Room. Fake Out adds `95` on turn 1 and subtracts `60` after that. The turn-1 bonus is there because Fake Out flinches, which this estimate does not otherwise model. It still loses to a hit that knocks out, because a knockout adds `35` on top of a much larger damage percent. After turn 1 the penalty keeps a failed Fake Out from being clicked. The observation's `turn` defaults to 1 when it is missing.

### Status moves

Protect, Detect, Spiky Shield, Baneful Bunker, King's Shield, Silk Trap, Burning Bulwark, and Obstruct start at `18`. They add `30` when the user is under 45% HP. When the foe's known or prior moves can be estimated, Protect adds up to `36` from the fraction of HP that hit would take. Otherwise it adds `16` for each live foe whose best type is more than neutral into the user (`defense` below `0.7`).

Other powerless moves use a fixed score:

| Moves | Score |
| --- | --- |
| Tailwind, Trick Room, Thunder Wave, Scary Face, Cotton Spore, String Shot, Glare | `42` if any live foe outspeeds the user, otherwise `8` |
| Follow Me, Rage Powder | `30` |
| Helping Hand, Coaching | `24` |
| Swords Dance, Nasty Plot, Calm Mind, Quiver Dance, Dragon Dance, Shell Smash, Iron Defense, Amnesia | `26` above 70% HP, otherwise `6` |
| Anything else with no power | `7` |

### Switches

A switch is compared with the active Pokémon using offense plus defense against the live foes.

If the active Pokémon has fainted, the switch scores `30 + 10 * matchup`. The flat 30 keeps it ahead of pass.

If the active Pokémon is alive, the switch scores `8 + 20 * (incoming matchup − current matchup)`. Under 35% HP adds `28`. Above 75% HP, and when the incoming matchup is not clearly better, the score loses `25`, so a healthy Pokémon stays in unless the board matchup says otherwise. It also adds `25` times how much harder the foes' known or prior moves hit the active Pokémon than the switch-in.

### Pair adjustments

After the two solo scores are added:

- Protect on one slot and a damaging move on the other adds `16`.
- Helping Hand or Coaching next to a damaging move adds `20`.
- Fake Out next to a damaging move adds `12`.
- Both slots aiming a single-target move at the same foe (`1` or `2`) adds `8`.
- Both slots switching subtracts `8`.

Friendly fire is then subtracted. It applies to spread moves that hit the ally (Earthquake, Magnitude, Bulldoze, Surf, Discharge, Sludge Wave, Lava Plume, Boomburst, Explosion, Self-Destruct, Parabolic Charge, Clanging Scales) and to a damaging move aimed at an ally that is not in the ally-benefit list. The subtraction is that hit as a percent of the ally's remaining HP, using the same damage estimate. It is 0 when the ally is fainted, immune, or a Flying-type, Levitate, Earth Eater, or Air Balloon Pokémon struck by Ground. If the ally is switching, the penalty uses the Pokémon that will be there after the switch.

## What this estimate leaves out

Recoil, flinch odds beyond the Fake Out turn-1 bonus, multi-hit rolls, and whether a status move is blocked by the target's typing are not in the score. Unrevealed moves, abilities, and items are only the common revealed sets from `set_dataset.json`, not a guarantee of the card in front of you. The ranking is good enough to prefer a super-effective hit, avoid an immunity, and refuse a one-reserve double switch. It is not a full damage calculator.
