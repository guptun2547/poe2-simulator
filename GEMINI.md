# PoE2 1.0 Build Rules & PoB2 Export Parsing Guardrails

> **SCOPE — these rules are for the `Gemling Legionnaire — Oil Grenade + Incendiary Shot Ignite` build.**
> - **Sections 1 and 2** (build identity, Rules B-E and the build-specific parts of Rule F) apply **ONLY** to this build: Gemling Legionnaire with `Oil Grenade` on WS1 (`Redemption`) and `Incendiary Shot` on WS2 (`Gale Core`).
> - **Every build**: Rule A (`activeSpec`), the node-type filter in Rule F, and Section 3 (simulation CLI).
> - For any other class, ascendancy or skill, do **NOT** carry over this build's weapon-set toggles, `Elemental Focus` / `Avatar of Fire` bans, `ComboIgniteDPS` metric or gem-colour requirements. Read that build's own setup and use the metric `pob_sim.py` picks for it.

## 1. Active Build Identity & Reference Guide (Conquerors of Wraeclast) — Gemling Oil Grenade Ignite ONLY
- **Build**: Gemling Legionnaire — **Oil Grenade (`Redemption`, WS1) + Incendiary Shot (`Gale Core`, WS2) Ignite**
- **Reference builds**: the library in `guides/`, managed with [pob_guides.py](pob_guides.py). **No single build is the standard**: before recommending a direction, run `compare` and say how many of the comparable builds make that choice.
  - `https://poe.ninja/poe2/pob/2fb89` (Redviles) is **one entry** in that library, not the target to copy. With fewer than 3 comparable builds, say so instead of calling something a trend.
- **Background reading (Redviles, one player's view)**:
  - Build Guide: `https://youtu.be/I4kodonjdi0`
  - Update (2-3x More Damage): `https://youtu.be/sAtE28mheuk`
- **Mobalytics Guide**: `https://mobalytics.gg/poe-2/profile/redviles-imzuh6/builds/1-0-ignite-grenade-gemling-5d-1000-d`
- **Google Docs**:
  - Build Doc: `https://docs.google.com/spreadsheets/d/e/2PACX-1vTGYEEtJS6N2vxIQ2ujP5lgFShq2luV5zbl-LKR-Z4-wrkryg0HcF_eijJ4Bzt6ucuao8ZABtPrnFKn/pubhtml`
  - Strat Doc: `https://docs.google.com/spreadsheets/d/e/2PACX-1vSyu1v9Q_YJn6Jg0fpsD0iH1oqu2RjxHT5GEZK4hC_ERnvCLO4eAIAz3Eq6Cai63AuEokPwwxpK3QLj/pubhtml`

---

## 2. MANDATORY PoB2 Export Parsing Guardrails (DO NOT VIOLATE) — for the Gemling Oil Grenade Ignite build

### Rule A — Always read `activeSpec` *(every build)*
- Always parse `active_idx = int(root.find("./Tree").attrib.get("activeSpec", "1"))` and select `root.findall("./Tree/Spec")[active_idx - 1]`.
- **NEVER** call `root.find("./Tree/Spec")` (which grabs an inactive `Spec 1` tab).

### Rule B — NEVER trust PoB2 XML `set1`/`set2` flags on Spirit skills
- PoB2 exports Spirit skills with `set1="true" set2="true"` even when toggled per weapon set in-game. Unless the user explicitly says they changed them, always apply the user's real in-game Weapon Set toggles:
  - **`Eternal Rage`** (`ReserveInAllSets`, ~84 Spirit): **WS1 (`Redemption`) = ON | WS2 (`Gale Core`) = ON**
  - **`Time of Need` + `Cooldown Recovery II`** (30 Spirit): **WS1 (`Redemption`) = ON | WS2 (`Gale Core`) = ON**
  - **`Virtuous Barrier`** (0 Spirit, Ascendancy): **WS1 = ON | WS2 = ON**
  - **`Berserk` (+ linked Spirit supports, e.g. `Vitality I` + `Clarity I`)**: **WS1 (`Redemption`) = ON | WS2 (`Gale Core`) = OFF**
    - Active **ONLY** for ~0.3-0.5s while throwing `Oil Grenade` on WS1 to snapshot Rage Effect; turns OFF on WS2 (`Gale Core`) so there is **ZERO Berserk life degen** while shooting/moving.
  - **`Overwhelming Presence`** (30 Spirit): **WS1 (`Redemption`) = OFF | WS2 (`Gale Core`) = ON**
    - Active **ONLY** on WS2 to lower enemy Elemental Ailment Threshold (`-24%`) when igniting with `Incendiary Shot`.

### Rule C — Active Skill Weapon Locks & Red-Gem Stat-Sticks
- **WS1 (`Redemption` — `Cannot load or fire Ammunition`)**: `Oil Grenade` ONLY + 24 WS1 passives (`Grenade CDR/AoE`, `Cluster Bombs`, `Grenadier`).
- **WS2 (`Gale Core` — Rare Extravagant Crossbow)**:
  - `Incendiary Shot` (with **`Ratha's Assault`** → reloads **ONLY on Dodge Roll**; normal `Crossbow Reload Speed` passives do NOT work!)
  - `Emergency Reload` + 24 WS2 passives (`Ignite/Ailment Magnitude` & `Faster Ignites`).
  - Always end combos on WS2 so `Berserk` turns OFF while moving.
- **Boss Utility**: `Elemental Weakness` + `Intimidate`.
- **Unused Red-Gem Stat-Sticks**: Built-in `Grenade` (WS1) and `Crossbow Shot` (WS1/WS2) hold 8 Red Support Gems purely to keep Red gem count dominant for **`Gem Studded` (Crit Immunity)** + **`Crystallised Immunities` (Ignite Immunity)** + `Virtuous Barrier` Red Motes.

### Rule D — PoB2 DPS Limitation (True 2-Weapon Damage Engine)
- PoB2 **cannot** calculate the `Oil Ground` + `Incendiary Shot` combo together. **NEVER** rank upgrades using standalone `Incendiary Shot` PoB DPS.
- **WS1 (`Redemption` + `Oil Grenade` + `Berserk`) = ~80%+ of Ignite Base Damage**:
  - In `OilGrenadePlayer`, `statSet 1` (`Primary Grenade` impact hit) is **100% Physical** (`0%` Fire conversion).
  - `statSet 2` (`Oil Ground`) internally converts **100% Phys → Fire** and adds **`150%` of Total Main-Hand Attack Fire Damage** as stored base Fire damage to the Ignite (`Oil Grenade` gem levels, `Redemption` Phys/Fire, and `Berserk` Rage Effect scale this base directly — this is why `Prism of Belief +2 Oil Grenade` and `Oil Grenade Lv 21 Q20%` are BiS, **NOT** `+Incendiary Shot` gem levels).
- **WS2 (`Gale Core` + `Incendiary Shot`) = Detonator & Multiplier Engine**:
  - Merges 15-21 fragments (`Double Merging`) to ignite the `Oil Ground`, multiplying the WS1 Oil Ground base by WS2's **Ignite/Ailment Magnitude + Faster Ignites** (`Searing Flame III +150% MORE`, `Puhuarte`, `Crafted Ailment Mag`, 24 WS2 passives).

### Rule E — No Baby Ignites
- **NEVER allocate `Avatar of Fire`**: It converts 75% of WS1 `Oil Grenade` impact Physical damage to Fire, triggering weak Baby Ignites that block/override the main Ignite.
- **NEVER remove `Elemental Focus` from `Oil Grenade`** (to swap in `Encroaching Ground`) while ANY equipped Ring or Glove has `Adds X to X Fire Damage to Attacks` or a Jewel has `% Damage as Extra Fire`.

### Rule F — Passive Tree Candidate Filtering
- Filter out nodes with `ascendancyName`, `isMastery`, `isOnlyImage`, or `classesStart`.
- `Main` passive points can only connect to connected `pure_main` nodes (NOT WS1-only, WS2-only, or isolated `From Nothing (Blood Magic)` nodes like `Prism Guard` / `Flamekeeper`), or allocate directly inside the `From Nothing (Blood Magic)` Small radius.

---

## 3. Token-Efficient Simulation CLI Workflow (MANDATORY — every build)
- **ALWAYS use the unified simulation CLI** ([pob_sim.py](pob_sim.py) backed by [pob_core.lua](pob_core.lua)) instead of writing ad-hoc inline `luajit` scripts or negative `customMods` hacks:
  - `python3 pob_sim.py summary <build>`: Full dual-weapon-set (`WS1` & `WS2`) summary, combo breakdown (`ComboIgniteDPS`, `EffectiveIgniteDuration`, `SkillType.Merging`), all `statSets`, support gem colors, and `BABY_IGNITE_HAZARD` / break warnings.
  - `python3 pob_sim.py diff <old> <new>`: Build diff + isolated per-change causal attribution (`Item`, `Jewel`, `Skill`, `Tree`).
  - `python3 pob_sim.py whatif <build> [--spec <scenarios.json> | inline flags]`: Clean real-object simulations (`replaceItems`, `setRunes`, `setCatalyst`, `setAnoint`, `setGems`, `setTree`) — **zero `customMods` item-replacement hacks**.
  - `python3 pob_sim.py supports <build> [--skill "<Name>"]`: Marginal support contribution + 1-for-1 swaps (including same-family Tier I/II/III swaps).
  - `python3 pob_sim.py tree <build>`: `allocMode`-aware (`Main`/`WS1`/`WS2`) + `From Nothing` passive optimizer and connectivity-verified refunds.
- Use [pob_advisor.py](pob_advisor.py) for a full build audit (`--no-trade` for offline; without it, it also runs the trade search below).
- [pob_web.py](pob_web.py): the same engine as a web page for the user (`python3 pob_web.py`, local only). Paste a PoB code or share link, read the stats of both weapon sets, try runes, supports, gem levels and pasted items. Page files are in `web/`. The page is English with a Thai switch: write every new text as a `tr(en, th)` or `both(en, th)` pair. The hosted copy (`vercel.json`, `api/*.py`) gives the same answers from `pob_web.answer`; `setup_engine.py` fetches the pinned PoB version. It offers only runes that fit the item and supports that fit the skill, and warns when a rune is used more often than the game allows.
- After any change run all: `python3 tests/verify_engine.py` (~35s), `python3 tests/verify_trade.py` (~10s, offline) and `python3 tests/verify_web.py` (~20s). Pass a name such as `test_2` to run one. Fixtures live in `tests/fixtures/`.
- `whatif` **fails** (exit 1, `ERROR`) when a gem, node, slot or anoint does not exist, and says `CHECK WARNING` for more than 5 supports, extra passive points or mods PoB does not count. Never report such a row as a result.
- **Reading results**:
  - `0%` in `tree` / `supports` only means no effect on the primary metric or EHP. Cooldown, AoE, extra projectiles, movement and immunities are **not** scored — never recommend refunding them on that basis alone.
  - `ComboIgniteDPS` is a model for comparing setups, not an in-game DPS reading.
  - It is the burn per second of ONE Ignite while it burns, at full Rage, cursed Pinnacle boss, every fragment hitting. Change that with the engine options `configInputs` (`enemyIsBoss`, `multiplierRage`, `conditionEnemyIgnited`), `noCurses` and `fragmentsHitPct`. The web page has no such settings on purpose: the user wants figures from the build alone.
  - To compare builds or archetypes use the neutral target (`--target neutral`, option `target`, the web page's default): no enemy resistance, armour or evasion, full Rage, and the owner's enemy settings ignored. The command line otherwise keeps the Pinnacle boss, so never put a number from one next to a number from the other.
  - Unconfirmed: whether Ignite magnitude multiplies the oil's "unscalable" part. `ComboIgniteDPS` assumes yes, `ComboIgniteDPSOilUnscaled` assumes no. Only an in-game measurement can settle it.
  - The combo includes `Emergency Reload` when the gem is enabled (`emergencyReloadPct`, from the gem's real level; bolts only, not the oil). `ComboIgniteDPSNoReload` is the figure without it. It is a burst on a long cooldown, so other metrics (`CombinedDPS` and the like) leave it out. Unconfirmed: whether it works on a skill with `Ratha's Assault` ("cannot Reload").
  - `uncounted` (command `inspect`, "ส่วนที่ไม่ได้นับ" on the web page) lists what the figures leave out: `unread` lines PoB cannot read and `conditional` lines whose condition is not met. Read it before comparing two builds.
  - **Heat**: skills that "consume 5 Heat if possible" (`Incendiary Shot`: 100% more Ignite magnitude; some grenades: 50% of damage as Fire) get their bonus when a skill that builds Heat (`Rapid Shot`) can be fired in the same weapon set. `heatIgnitePct` and `ComboIgniteDPSNoHeat` belong to it. The model does not check the timing: about 5 shots first, and Heat starts to fade 4 seconds after the last one. Profile `raw` and the export check leave Heat out, because PoB does.
  - **Weapon set and estimates**: a skill enabled in both sets is evaluated in both and keeps the stronger one (`ws`, `primaryMetric.weaponSet`). `EstimatedDPS` is the one figure per statSet for ranking and for the page's table; triggered skills (`perUse`) have none. `problem` marks skills PoB cannot calculate, and `primaryMetric.missing` means that the main figure is not the build's damage.
  - `Hideout` on a skill's statSet (command `inspect`) holds figures meant to be compared with the game's own skill window: buffs on, no Rage, no enemy, one fragment. Not yet compared with the game.
  - When sweeping one build in Lua, pass `metricRef = baseState.primaryMetric` to `evaluateBuildState` so every delta compares the same metric of the same skill.

## 4. Trade Search ([pob_trade.py](pob_trade.py)) — every build
- `python3 pob_trade.py <build> --budget "2 div" [--slots Ring,Gloves] [--require "Boots: movement speed >= 30"] [--mode dps|balanced|tank] [--config my_trade.json]`
- Settings per slot (budget, required / excluded / any-of stats, weights, rarity, base, item level, corrupted, listing age): copy [trade_config.example.json](trade_config.example.json). Unknown names are errors, never ignored. Find stat names with `--find-stat "words"`; preview the queries with `--dry-run`; re-rank the last search with `--reuse`.
- **How it searches**: a `ladder` per slot. First it demands what the build would lose (resistances, attributes), then one very strong mod, then three, then two good ones, and moves the minimum values until at most 40 listings are left, which are all read and simulated. Damage and EHP have separate steps. It is not a proof that nothing better exists.
- **Hazardous mods** (such as flat fire on a build whose setup skill can ignite) are tested in the engine and left out of the normal searches. When a support swap would remove the hazard, a separate `paired` search looks for them. Turn this off with `"avoidHazards": false`.
- **Reading the report**: "Fits as is" can be bought and worn. "Fits together with a support swap" needs the named swap as well; quote **Item adds**, not the combined number, as the value of the purchase, because the swap itself is free. "Big gain, big cost" loses more than `maxLoss` (default 10%): show it with both numbers and let the user decide. Never summarise those as "nothing better found".
- "Fits after changing its runes" is certain: the named runes were simulated in that item (rune prices are not included). "Good now, and can still be crafted on" is **not** certain: it lists what one Greater Exalted Orb could add. The odds of each modifier are not public, so never turn "useful / possible" into a chance, and name the harmful outcomes. Essences, omens, desecration and other crafts are not modelled.
- Support swaps are not scored for area, projectile count, fuse time or ground effects, and conditional bonuses ("against Ignited enemies") count as always active. Say so, and protect supports the user wants with `"keepSupports": ["Short Fuse II"]`.
- Pairs of two items are **not** tested. Check one with `pob_sim.py whatif` before recommending both.
- A slot holding a unique is searched only when it is named in `--slots` or in the config; otherwise the report lists it under "Not searched".
- **Links**: "exact item" opens a search that was checked to contain that item; "found by this search" opens the exact query that found it. Only give the user links printed by the tool; never build one by hand.
- Items without a known price are left out of the ranking and counted in the report. The ranking uses the build's primary metric and EHP, **never** standalone `Incendiary Shot` DPS.
- The site limits searches per IP, so the tool keeps to 30 requests per 5 minutes and 20 searches per 10 minutes, and waits in between: count on about 10 minutes per slot. If the site orders a pause of up to 11 minutes, the run waits it out and goes on. The best two items of a slot get their links checked before the next slot is searched. Name only the slots you need. If the report says `NOT SEARCHED`, that slot has **no result**: say so and run it again later with `--slots`. Do not work around the limit.
- Without a login a query holds about 4 weighted stats. The user may set `POESESSID` in their own shell for bigger queries; never ask for it in chat, print it or write it to a file.

## 5. Build Library ([pob_guides.py](pob_guides.py)) — every build
- `add <link> <link> ...` or `add --from-file links.txt` (one `<source> | <label>` per line): poe.ninja/poe2/pob, pobb.in, maxroll and poe2db links, PoB codes or files. A poe.ninja **character page** cannot be fetched by script: export the PoB from the page and use that link or code.
- `list`, `remove <id>`, `compare <build> [--simulate]`: what most builds share, where they split, what only yours has, and what their choices do on your build.
- Each build keeps its author's enemy and buff settings, so compare choices first and DPS numbers only roughly.
