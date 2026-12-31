# PoE2 Simulator

Paste a Path of Building code for **Path of Exile 2**, see what the build really does, and find out what a change is worth before you pay for it.

The numbers come from [Path of Building PoE2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) itself, run without its window. This project adds a web page and command line tools around it. The page is in English and Thai.

## What it does

- **Web page**: shows damage, EHP, Life regen, resistances and skills for both weapon sets. Swap runes, supports, gem levels or whole items and see each gain and loss.
- **Same scale for every build**: the main figure uses a target without resistances, so you can compare your build with someone else's.
- **DPS by skill**: an estimate for every skill, with the weapon set that is stronger for it. Skills that Path of Building cannot calculate yet, such as Summon Squire, are named instead of counted.
- **Says what it leaves out**: the page lists every line on your items, gems and passives that Path of Building does not count.
- **Trade search**: looks for upgrades on the official trade site, tests each item in your build, and links to the exact listing.
- **Build library**: imports builds other players share and shows where they agree, where they differ, and what their choices do on yours.

Builds from patch 1.0 onwards are supported.

## Run it on your computer

You need Python 3.9 or newer, git and [LuaJIT](https://luajit.org/). Nothing has to be installed with pip.

```bash
brew install luajit          # macOS
python3 setup_engine.py      # once: fetches Path of Building into vendor/
python3 pob_web.py           # opens http://localhost:8765
```

On Linux, `python3 setup_engine.py --luajit` builds LuaJIT for you if you have `make` and a C compiler. Windows has not been tested.

## Put it on Vercel

1. Push this repository to GitHub.
2. In Vercel, choose **Add New → Project** and import the repository.
3. Press **Deploy**. The settings are already in `vercel.json`.

The build step fetches Path of Building and compiles LuaJIT, so neither is stored in this repository. The functions run in Singapore (`sin1`); change `regions` in `vercel.json` to move them closer to you.

Only the web page is hosted. The trade search and the build library run on your computer.

## Command line

`<build>` is an exported XML file, a PoB code, or a link from poe.ninja/poe2/pob, pobb.in, maxroll or poe2db.

| Command | What you get |
|---|---|
| `python3 pob_sim.py summary <build>` | Stats of both weapon sets, skills and warnings |
| `python3 pob_sim.py diff <old> <new>` | What changed between two builds, and what each change did |
| `python3 pob_sim.py supports <build>` | What each support is worth, and better swaps |
| `python3 pob_sim.py tree <build>` | Passives worth taking or refunding |
| `python3 pob_trade.py <build> --slots Ring --budget "1 div"` | Upgrades for sale, tested in the build |
| `python3 pob_guides.py compare <build>` | Your build next to the ones in the library |
| `python3 pob_advisor.py <build>` | A full audit, with the trade search |

Add `-h` to any of them for all options. For detailed trade settings, copy `trade_config.example.json` and pass it with `--config`.

The trade search stays within the site's request limits, so one slot can take about ten minutes.

## How far to trust the numbers

- They are estimates for comparing builds, not the damage you will see on a boss.
- Whatever Path of Building cannot read is missing from the total. The page lists it under "Not counted".
- For Oil Grenade ignite builds, the game does not say whether Ignite Magnitude applies to the "unscalable" oil damage. The page shows the figure for both cases.
- "Can still be crafted on" in the trade report means possible, not likely. The odds of each modifier are not public.

## Privacy

- On your computer, the page listens on `localhost` only. Builds are calculated there, and a share link is fetched from the site it belongs to.
- On a hosted copy, the pasted build is sent to that server to be calculated. The app does not save it; recent results stay in the server's memory until it restarts.
- Your browser remembers the last build and the language.
- `POESESSID` is optional for bigger trade searches. It is read from your environment and never written to a file.

## Development

```bash
python3 tests/verify_engine.py
python3 tests/verify_trade.py
python3 tests/verify_web.py
```

The tests need no network. Add a name such as `test_2` to run one.

| Path | Contents |
|---|---|
| `pob_core.lua`, `pob_*.lua` | The engine: loads a build into Path of Building, changes it, reads the results |
| `pob_*.py`, `trade_*.py` | Command line tools and the page's server |
| `web/` | The page, in plain HTML, CSS and JavaScript |
| `api/` | The two functions Vercel runs |
| `setup_engine.py`, `shims/` | Fetches Path of Building at a fixed version and adapts it to plain LuaJIT |
| `guides/`, `tests/fixtures/` | Example builds |

Page texts are written as English and Thai pairs in `web/app.js` and `web/index.html`.

## Credits

Path of Building PoE2 is made by the [Path of Building Community](https://github.com/PathOfBuildingCommunity) and is under the MIT licence. LuaJIT is by Mike Pall, also under the MIT licence.

This is a fan project. It is not affiliated with or endorsed by Grinding Gear Games.
