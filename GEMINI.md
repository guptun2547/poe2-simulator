# PoE2 1.0 Build Rules & PoB2 Export Parsing Guardrails

> **SCOPE — these rules are for the `Gemling Legionnaire — Oil Grenade + Incendiary Shot Ignite` build.**
> - **Sections 1 and 2** (build identity, Rules B-E and the build-specific parts of Rule F) apply **ONLY** to this build: Gemling Legionnaire with `Oil Grenade` on WS1 (`Redemption`) and `Incendiary Shot` on WS2 (`Gale Core`).
> - **Every build**: Rule A (`activeSpec`), the node-type filter in Rule F, and Section 3 (simulation CLI).
> - For any other class, ascendancy or skill, do **NOT** carry over this build's weapon-set toggles, `Elemental Focus` / `Avatar of Fire` bans, `ComboIgniteDPS` metric or gem-colour requirements. Read that build's own setup and use the metric `pob_sim.py` picks for it.

## 1. Active Build Identity & Reference Guide (Conquerors of Wraeclast) — Gemling Oil Grenade Ignite ONLY
- **Build**: Gemling Legionnaire — **Oil Grenade (`Redemption`, WS1) + Incendiary Shot (`Gale Core`, WS2) Ignite**
- **Reference PoB (PoE2 1.0)**: `https://poe.ninja/poe2/pob/2fb89` (Raw: `https://poe.ninja/poe2/pob/raw/2fb89`)
- **Reference Videos (Redviles)**:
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
- **ALWAYS use the unified simulation CLI** ([pob_sim.py](file:///Users/saksornyoothong-in/Documents/path-of-exiles/pob_sim.py) backed by [pob_core.lua](file:///Users/saksornyoothong-in/Documents/path-of-exiles/pob_core.lua)) instead of writing ad-hoc inline `luajit` scripts or negative `customMods` hacks:
  - `python3 pob_sim.py summary <build>`: Full dual-weapon-set (`WS1` & `WS2`) summary, combo breakdown (`ComboIgniteDPS`, `EffectiveIgniteDuration`, `SkillType.Merging`), all `statSets`, support gem colors, and `BABY_IGNITE_HAZARD` / break warnings.
  - `python3 pob_sim.py diff <old> <new>`: Build diff + isolated per-change causal attribution (`Item`, `Jewel`, `Skill`, `Tree`).
  - `python3 pob_sim.py whatif <build> [--spec <scenarios.json> | inline flags]`: Clean real-object simulations (`replaceItems`, `setRunes`, `setCatalyst`, `setAnoint`, `setGems`, `setTree`) — **zero `customMods` item-replacement hacks**.
  - `python3 pob_sim.py supports <build> [--skill "<Name>"]`: Marginal support contribution + 1-for-1 swaps (including same-family Tier I/II/III swaps).
  - `python3 pob_sim.py tree <build>`: `allocMode`-aware (`Main`/`WS1`/`WS2`) + `From Nothing` passive optimizer and connectivity-verified refunds.
- Use [pob_advisor.py](file:///Users/saksornyoothong-in/Documents/path-of-exiles/pob_advisor.py) for full build audits and live Trade2 ROI market scanning (`--no-trade` for offline scan).
- Run `python3 tests/verify_engine.py` after any engine change (~30s, 6 independent tests in parallel; pass a name such as `test_2` to run one). Builds used by the tests live in `tests/fixtures/`.
- **Reading results**:
  - `0%` in `tree` / `supports` only means no effect on the primary metric or EHP. Cooldown, AoE, extra projectiles, movement and immunities are **not** scored — never recommend refunding them on that basis alone.
  - `ComboIgniteDPS` is a model for comparing setups, not an in-game DPS reading.
  - When sweeping one build in Lua, pass `metricRef = baseState.primaryMetric` to `evaluateBuildState` so every delta compares the same metric of the same skill.
