# Battle decisions

`battle_agent.py` chooses the draft pick, the Team Preview lineup, and one doubles action each turn. `battle_action(state)` turns a `get_game_state` payload into `play_action` arguments.

The draft ranks each legal card by how often that species, and each pair it would form with a Pokémon already on our roster, won in `draft_prior.json`. The formula is `games / (1 - (win_rate - 0.1))`. A 10% win rate leaves the score equal to the number of games. Stronger records and larger samples both raise it. A pair that has shared a squad in at least 80 games also adds that raw game count. Those are the cores the format keeps registering together. Their win rate is often near 50%, because the metagame is built to answer them, so the game count is the signal. The other seat's drafted Pokémon add another term: our win rate in games whose opposing preview contained that species, for the candidate alone and for each duo it forms with a teammate. Only matchups with at least 8 games and a win rate of 50% or better are kept, and they use the same games-and-win-rate formula. That individual record is then multiplied by how well this card's own moves actually hit the drafted foe. A neutral-or-better hit that removes at least 0.35 of the foe's HP keeps the whole record. A resisted or immune card keeps 0.2, because the recorded win is the partner it is usually drafted beside. The duo record is not reduced, and it is added only when that partner is already on our roster. On top of the record, each drafted foe adds `70` per bar of HP this card's best move removes, minus `55` per bar that foe's best move removes, both capped at 1.5. A teammate already drafted adds the extra bars the pair answers that this card does not answer alone: the better of the two hits, and the one of the two that takes less. A partner who duplicates this card adds nothing. With no moves on the card, a neutral hit stands in at 0.55 and scales with the type chart. The card with the highest total is picked. Ties keep the earlier card id. Rebuild the table with `python build_draft_prior.py` after `draft_report.json` changes.

Each draft also adds that match's pool to `draft_pool.csv` beside this file. A Pokémon is counted once per match. The row keeps every item, ability, and moveset seen for it. Cards still in the pool include those fields. A card taken before this seat looks may be recorded by name only, when the roster does not include the set. Restart the agent process after changing this file so the next match imports the new code.

While a match is running, the same window that is running the agent prints the top recorded duos at each draft pick and at Team Preview. A line shows the score, games, win-loss record, and win rate. The draft print also lists the chosen card's own record and each pair it forms with the roster so far. Team Preview lists our six and the opponent's six, then the four being brought and the two leads. Restart the agent process after changing this file so the next match imports the new code.

Team Preview and the doubles turns rank options with the same type chart and a level-50 stat estimate. The highest score is played. A tie keeps the earlier roster entry at preview, and on a turn it keeps a move ahead of a switch ahead of a pass, then the earlier move id and target.

Species ids submitted to the server are the strings from the legal template. Punctuation and case are ignored only when matching a Pokémon to its types and stats.

A Pokémon's types come from the live `types` list when the battle sends one. When that list is missing, the species id is looked up in `cache/pokedex.json`, the Showdown Pokédex. Charizard is Fire/Flying whether or not the current observation repeated those types. A species that is in neither place is still treated as Normal.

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
- `0.12` times the same damage board the draft uses: `70` per bar this Pokémon's best move removes, minus `55` per bar the foe's best move removes, averaged over the opposing roster and capped at 1.5 bars

Each of that Pokémon's types is counted on the four. Every copy of a type past the second costs `0.08`, so three Grass types cost `0.08` and four cost `0.16`. For each opposing Pokémon, every brought Pokémon past the second that would lose a full bar to that foe's best move costs `0.5`. Three Pokémon knocked out by the same attack cost `0.5`, and four cost `1.0`.

The two leads are scored a second time, on top of the bring score:

- `1.00` times average offense
- `0.25` times average defense
- `0.10` times Speed divided by 200
- `0.10` times the extra damage the pair answers that the first lead does not answer alone

Leads therefore need to hit the opposing six, not only survive them. The bench pair still has to be worth bringing, because a lead bonus cannot make up for two Pokémon that are both walled. The action lists the two leads first inside `bring`. `leads` is those same two species.

A lead pair that has shared a squad in at least 80 games in `draft_prior.json` adds `games / 10`. The count is how often those two were registered on the same team preview, which is the report's record of a played core. Win rate is not part of this term. Archaludon and Pelipper, at several hundred games, outrank a lead that is only a better type matchup. When more than one such pair is on the roster, the one with more games is the lead. A pair under 80 games adds nothing here. The opponent's likely lead is not predicted. Every opposing Pokémon still counts equally in the type matchup.

## Replay priors

`set_dataset.json` is built from the cached public 4v4 Doubles Draft replays by `build_set_dataset.py`. Only games with the most common ruleset are counted. A move, ability, or item is recorded only when the log revealed it, and its share is out of the games where that slot was revealed, not out of every appearance.

The battle agent reads `draft_pool.csv` again whenever that file changes, so a newly recorded card is used on the next decision. A revealed ability or item on the live Pokémon wins. A blank ability, item, or moveset is filled from that file when the species was recorded there: that row is the card in this draft, not a frequency guess. Archaludon is therefore Leftovers with Body Press, Draco Meteor, Flash Cannon, and Protect, rather than the replay's Power Herb and Electro Shot. Types and base stats come from `cache/pokedex.json` when the live Pokémon omits them. Move type, category, power, and accuracy come from the replay catalog, then from `cache/moves.json`. Low Kick and Grass Knot have no fixed power there, so they are scored as 80.

A species the draft pool does not list still uses the replay shares:

- A move is assumed when its share is at least 12%. At most four damaging moves are kept. Team Preview offense and defense use those move types instead of the species' own types, so coverage such as Close Combat on a non-Fighting Pokémon counts.
- An ability is assumed when its share is at least 25%. A live ability can be a name or an `{id, name}` object. Intimidate lowers a physical Attack-based hit by one stage from wherever that Attack stage already is. Armor Tail, Queenly Majesty, and Dazzling make a priority move aimed at that side score as a miss. Psychic Terrain does the same when the target is grounded. Flying, Levitate, and Air Balloon are not grounded, so priority still hits them. Tailwind and Protect are not aimed at a foe, so they still go up, including under Psychic Terrain. Supreme Overlord adds 10% damage for each fainted ally on that side, up to five. Ruination, Nature's Madness, and Super Fang remove half the target's remaining HP. Huge Power and Pure Power double Attack. Technician boosts a move of 60 power or less. Adaptability raises STAB from 1.5 to 2. Levitate, Earth Eater, and the absorb abilities (Water Absorb, Storm Drain, Dry Skin, Volt Absorb, Lightning Rod, Motor Drive, Flash Fire, Well-Baked Body, Sap Sipper) make that attack score as an immunity. Stamina does not change the damage of the hit itself. A damaging hit that does not KO a Stamina Pokémon is taxed for the Defense stage it gives away. The tax is `100 * rate * (1 - fraction of HP removed)`. Super-effective hits use 0.22 for a physical move and 0.12 for a special move. Other hits use 0.7 and 0.4. A large super-effective hit stays ahead of a weak hit into the partner. A small chip does not.
- An item is assumed when its share is at least 20%. Life Orb is 1.3, Choice Band and Choice Specs are 1.5 for the matching category, Expert Belt is 1.2 on a super-effective hit, and a type-boosting item such as Mystic Water is 1.2. Assault Vest and Eviolite raise the defender's relevant defense by 1.5. Air Balloon is treated as a Ground immunity. Choice Scarf multiplies Speed by 1.5. Booster Energy on Protosynthesis or Quark Drive multiplies the highest stat by 1.3, or by 1.5 when that stat is Speed. Guts with a Flame Orb multiplies Attack by 1.5 and doubles Facade.

During a turn, that set estimates how hard the opponent hits the active Pokémon. Protect adds up to 36 points from that fraction of remaining HP. A switch adds 25 times the difference in that pressure between the active Pokémon and the switch-in. A revealed ability or item replaces the card. The card's moves stay in the estimate, and a revealed damaging move that is not on the card is added.

Rebuild the file after the replay cache grows:

```
python build_set_dataset.py
```

## Scoring a doubles turn

Once both benches are in the observation, each of our four is compared with each of theirs. A Pokémon checks the other when its best move removes at least 70% of the target's current HP and the target does not knock it out before that move lands. Speed, Choice Scarf, Booster Energy, and priority are part of the race. When exactly one living Pokémon on our four checks an opposing Pokémon, that answer is kept for the target. If the target is in the back, or on the field but the answer would be knocked out before the hit, a switch out of a dangerous spot gains `160` and the sack rule does not apply. Switching that answer in while the target is still in the back loses `160`, unless the Pokémon on the field has already fainted. When the target is on the field and the checking move can land, aiming at it gains `220` and aiming elsewhere loses `80`, and switching the answer in gains `160`. The table is rebuilt every turn from current HP, so a weakened target stops being a sole check once someone else can finish it. The log prints `Iron Hands holding for Archaludon` or `Iron Hands can hit Archaludon` when that state changes.

The legal action is the `doubles_turn` template. Each slot is expanded into concrete choices:

- A move becomes one choice per listed target. A target of `-1` or `-2` is our side and is dropped unless the move is Helping Hand, Coaching, Pollen Puff, Heal Pulse, Life Dew, or Jungle Healing. Thunder Wave is in that dropped set, so it cannot be aimed at the partner.
- A switch is one choice, using the species string the template offered.
- Pass is one choice and scores 0.
- A move with 0 PP is dropped.
- If `force_switch` is set for that slot, moves are dropped. The slot must switch or pass.

Targets follow the platform. `1` and `2` are the opponent's board positions, `-1` and `-2` are ours, and `0` needs no target. A target of `0` with base power hits every live opposing Pokémon. Two live foes make that a spread move, and its damage is multiplied by `0.75`.

Move details on the template are filled from `observation.available_moves` when the move id matches. Unknown power is 60, or 0 for Protect, speed control, redirection, Helping Hand, and setup moves. Accuracy above 1 is treated as a percent.

Damage uses the stat the move actually strikes with, including the Pokémon's current boost stage. A physical move uses Attack against Defense, and a special move uses Special Attack against Special Defense. Body Press uses the user's Defense against the target's Defense, so Stamina stacks raise it. Psyshock, Psystrike, and Secret Sword use Special Attack against Defense. Foul Play uses the target's Attack against the target's Defense. Choice Band applies only to Attack-based hits, and Choice Specs only to Special Attack-based hits. Huge Power, Pure Power, and Intimidate also apply only to Attack-based hits.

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

That per-foe score is then multiplied by how hard the foe hits a neutral target, relative to the other live foe. Each foe's best damaging move is estimated against the same Normal benchmark. The bigger offense is weighted up and the smaller one down, and the two weights average to 1, so two equally dangerous foes score exactly as before. One live foe, or a foe whose moves are unknown, keeps a weight of 1. A support Pokémon that can be knocked out later therefore loses to the same damage on the Pokémon that actually threatens a knockout, such as Archaludon next to Pelipper.

A foe who holds Protect, and who would be knocked out by one of our live Pokémon without being able to knock that attacker out first, keeps `0.15` of that hit. The other target then wins when it is the one that would not Protect. Urshifu is the exception: Unseen Fist, or the species name when the ability is blank, makes its contact moves ignore Protect, so Surging Strikes, Wicked Blow, Close Combat, and Aqua Jet stay at full value. This starts as Good for the opposing bot. If a Pokémon that would have been knocked out before it moved is fainted on the next turn, the bot is marked Bad for the rest of the battle and later attacks no longer dodge Protect. Both live foes being expected to Protect leaves both hits at full value. A foe we aimed that knockout at who is still alive is treated as having Protected, so the same foe is not dodged again on the next turn.

That score is then multiplied by the chance the user is still in when the move acts. A foe moves first when one of its damaging moves has higher priority, or the same priority and it is strictly faster after Tailwind, Choice Scarf, and Trick Room. A speed tie is not treated as moving first. Each of those foes aims a single-target move at this Pokémon with equal chance among our live Pokémon. A spread move always hits this slot, at the doubles `0.75` modifier. If the hits that land first add up to all of this Pokémon's remaining HP, that case is a faint and that share of the attack score is removed. Two faster knockouts, such as Iron Valiant and Whimsicott both using Moonblast into Garchomp, remove the whole score when both of them hit him before he moves. Protect is not reduced, because it is scored on its own and its priority goes before those attacks. A priority attack is only reduced by a foe that moves before that priority.

A damaging priority move adds `18` when the user is slower than a live target, after Tailwind and Trick Room. It also adds `200` times the extra chance that this Pokémon faints before a normal attack but not before this priority. That is what makes Aqua Jet win when a stronger move would be spent on a Pokémon that is already fainting. Fake Out does not get that bonus. Fake Out adds `95` on turn 1 and subtracts `60` after that. On turn 1 it also adds the attack score of the target's strongest known move into either of our Pokémon: `100` per bar of HP that hit would remove, capped at one bar, plus `35` when that hit would knock out. The flinch is what removes it, so the points go to the target whose attack was the larger one. Inner Focus, Shield Dust, and Covert Cloak block the flinch, and a move that acts before Fake Out is not counted. After turn 1 the penalty keeps a failed Fake Out from being clicked. The observation's `turn` defaults to 1 when it is missing.

### Status moves

Protect, Detect, Spiky Shield, Baneful Bunker, King's Shield, Silk Trap, Burning Bulwark, and Obstruct start at `18`. They add `30` when the user is under 45% HP. When the foe's known or prior moves can be estimated, Protect adds up to `36` from the fraction of HP that hit would take. A hit from Urshifu's Unseen Fist is left out of that fraction, because Protect does not stop it. When every live foe's damage punches through, Protect scores `-20`. Otherwise it adds `16` for each live foe whose best type is more than neutral into the user (`defense` below `0.7`). If that slot protected last turn, the score loses `140`, because a repeated Protect usually fails. When only one of our Pokémon is still alive, Protect also loses `140` if it was used on either of the last two turns. The turn is then spent on an attack.

Other powerless moves use a fixed score:

| Moves | Score |
| --- | --- |
| Trick Room, Thunder Wave, Scary Face, Cotton Spore, String Shot, Glare | `42` if any live foe outspeeds the user, otherwise `8` |
| Tailwind | `36`, plus `22` for each foe an active ally would start to outspeed, up to four. Prankster adds `80` on turn 1 and `20` after that, because the move goes first and the partner attacks at doubled Speed on the same turn. Already-active Tailwind scores `6`. Under Trick Room it scores `4` |
| Follow Me, Rage Powder | `30`. When this is the last Pokémon on the field, the score is `-20` |
| Helping Hand, Coaching | `24`. When this is the last Pokémon on the field, the score is `-20` |
| Swords Dance, Nasty Plot, Calm Mind, Quiver Dance, Dragon Dance, Shell Smash, Iron Defense, Amnesia | `26` above 70% HP, otherwise `6` |
| Anything else with no power | `7` |

### Switches

A switch-in is scored on the damage it would deal and the damage it would take. The attack term is the same one used for moves, so a knockout is worth the damage percent plus `35`, and a faster foe that would knock the switch-in out before it moved is already removed from that number. Incoming damage is the best move of either opposing Pokémon, as a fraction of remaining HP, and each full bar of that damage costs `55`. Offense and defense type matchup are added at `6` points per point of matchup, which is enough to separate two switch-ins whose damage is close and not enough to override a real knockout.

If the active Pokémon has fainted, the switch scores `30` plus that value. The flat 30 keeps it ahead of pass. Because the replacement moves on this turn, it also gains `24` for each hurt foe (at or under 60% HP) it outspeeds, and `8` for each healthier foe it outspeeds. That is the free knockout on a weakened Pokémon.

If the active Pokémon is alive, the switch scores `8` plus the incoming value minus the active Pokémon's value. Under 35% HP adds `28`. Above 75% HP, and when the incoming type matchup is not clearly better, the score loses `25`, so a healthy Pokémon stays in unless the board says otherwise. That penalty is skipped when Attack, Defense, Special Attack, Special Defense, or Speed is below zero. Intimidate on the Pokémon coming in adds `8` per foe that is not already at −6 Attack.

A negative stage is cleared by leaving. The switch adds twice the damage that drop costs on the active Pokémon's best hit, and only up to the damage the Pokémon coming in can actually deal. A faster replacement adds `14` per missing Speed stage. Positive stages subtract `16` each, so a boosted Pokémon stays.

When the active Pokémon would be knocked out (incoming damage at least its remaining HP) and it does not have Protect, staying gets it knocked out and the replacement comes in next turn without eating the hit. The switch loses `55` times the knockout the active Pokémon is already taking, plus the replacement's attack score, plus `40` times the fraction that replacement would take. The active Pokémon is fainting either way, so escaping that hit does not count in favor of the switch. This applies only when the replacement would take at least 30% and can itself deal at least `35` damage, so a switch into an immunity or a pivot that takes nothing still happens. Otherwise, when the active Pokémon would lose at least 85% and the switch-in would not, the switch adds `45`.

### Pair adjustments

After the two solo scores are added:

- Protect on one slot and a damaging move on the other adds `16`.
- Helping Hand or Coaching next to a damaging move adds `20`.
- Helping Hand, Coaching, Follow Me, Rage Powder, After You, Ally Switch, Aromatic Mist, Hold Hands, or Decorate loses `400` when the other slot will be empty. The move cannot win against an attack, Protect, or any other legal action. A switch still counts as a partner, because the switch happens before moves.
- Fake Out next to a damaging move adds `12`.
- Both slots aiming a single-target move at the same foe (`1` or `2`) adds `8`.
- Both slots switching subtracts `8`.
- Both slots using Tailwind subtracts `250`. The second copy sets a field that is already going up, so one Pokémon attacks or Protects instead.

Friendly fire is then subtracted. It applies to spread moves that hit the ally (Earthquake, Magnitude, Bulldoze, Surf, Discharge, Sludge Wave, Lava Plume, Boomburst, Explosion, Self-Destruct, Parabolic Charge, Clanging Scales) and to a damaging move aimed at an ally that is not in the ally-benefit list. The subtraction is that hit as a percent of the ally's remaining HP, using the same damage estimate. It is 0 when the ally is fainted, immune, or a Flying-type, Levitate, Earth Eater, or Air Balloon Pokémon struck by Ground. If the ally is switching, the penalty uses the Pokémon that will be there after the switch.

## What this estimate leaves out

Recoil, flinch from anything other than turn-1 Fake Out, and whether a status move is blocked by the target's typing are not in the score. A 2–5 hit move is scored as 3 hits, or 4.5 with Loaded Dice. Surging Strikes is scored as three hits and a critical hit. Against Stamina, a multi-hit move is instead played out one hit at a time, and Defense rises by one stage after every hit that does not knock the target out. A 2–5 hit move is checked at five hits, which is the roll that leaves five Defense stages. Surging Strikes stays three critical hits, and a critical hit ignores the new Defense. If that sequence still does not knock the target out, the move scores as a miss and is not clicked. A single hit into Stamina is unchanged: it is used when it knocks out or when the damage is large enough that the Defense stage is cheap. For a species in the draft pool, the ability, item, and moves are that card. Anything the pool does not list still falls back to `set_dataset.json`. The ranking is good enough to prefer a super-effective hit, avoid an immunity, and refuse a one-reserve double switch. It is not a full damage calculator.
