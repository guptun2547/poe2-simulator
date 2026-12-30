"""Items worth crafting on: what one more modifier could do for the build.

Only what the data supports is used: which modifiers an item can still roll (PoB's tables) and what each of them does to
the build (the engine). The real odds of each modifier are not public, so nothing here is a probability.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import tempfile
from pathlib import Path
from typing import Any

from pob_common import run_engine_json

WORKERS = 3
# A Greater Exalted Orb adds one random modifier of level 35 or higher to a rare item (community sources, 0.3 rules)
ORB, ORB_NAME, ORB_FLOOR = "greater-exalted-orb", "Greater Exalted Orb", 35
GOOD = 1.0  # score gain, in percent, from which an added modifier counts as useful


def open_affixes(entry: dict[str, Any]) -> dict[str, int]:
    """Open prefixes and suffixes of a listing; empty when nothing can be added to it."""
    item = entry.get("item") or {}
    if item.get("rarity") != "Rare" or item.get("identified") is False or any(item.get(k) for k in ("corrupted", "mirrored", "duplicated", "sanctified")):
        return {}
    used: set[tuple[str, str]] = set()
    for m in item.get("explicitMods") or []:
        if not isinstance(m, dict) or not m.get("mods"):
            return {}  # an unrevealed or unknown modifier: counting it wrong would promise room that is not there
        used |= {(str(x.get("name")), str(x.get("tier") or "?")) for x in m["mods"]}
    sides = [tier[0] for _, tier in used]
    if any(x not in "PS" for x in sides):
        return {}
    limit = 2 if "jewel" in str(item.get("baseType") or "").lower() or str(item.get("baseType")) in ("Ruby", "Emerald", "Sapphire", "Diamond") else 3
    room = {"Prefix": max(0, limit - sides.count("P")), "Suffix": max(0, limit - sides.count("S"))}
    return room if any(room.values()) else {}


def present_hashes(entry: dict[str, Any]) -> list[str]:
    return sorted({m["hash"].split("stat_")[-1].split("|")[0] for m in (entry.get("item") or {}).get("explicitMods") or [] if isinstance(m, dict) and m.get("hash")})


def _engine(xml_path: Path, options: dict[str, Any], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def run(chunk: list[dict[str, Any]]) -> list[dict[str, Any]]:
        with tempfile.TemporaryDirectory(prefix="pob2_craft_") as tmp:
            path = Path(tmp) / "items.json"
            path.write_text(json.dumps(chunk), encoding="utf-8")
            return run_engine_json("pob_craft_items.lua", options, xml_path, path)

    chunks = [c for c in (items[i::WORKERS] for i in range(WORKERS)) if c]
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as ex:
        return [r for part in ex.map(run, chunks) for r in part]


def repair_with_runes(xml_path: Path, options: dict[str, Any], rows: list[dict[str, Any]], weights: tuple[float, ...], top: int = 18) -> list[dict[str, Any]]:
    """Strong items that only lack an attribute or a resistance which other runes in their sockets give back.

    Unlike adding a modifier this is certain, so it comes first."""
    broken: dict[str, dict[str, Any]] = {}
    for r in sorted(rows, key=lambda r: -r["gain"]):
        item = r["entry"].get("item") or {}
        if r.get("breaks") and not r["newHazards"] and item.get("sockets") and not any(item.get(k) for k in ("corrupted", "mirrored", "duplicated", "sanctified")) and len(broken) < top:
            broken.setdefault(r["id"], r)
    if not broken:
        return []
    out = []
    for res in _engine(xml_path, {**options, "craftMode": "repair"}, [{k: r[k] for k in ("id", "slotName", "rawText")} for r in broken.values()]):
        fixed = res.get("repaired")
        if not fixed:
            continue
        before, after = list(fixed.get("before") or []), fixed["runes"]
        row = broken[res["id"]]
        gain = round(weights[0] * fixed["dPrimaryMetric"] + weights[1] * fixed["dTotalEHP"], 2)
        out.append({
            **row, "dPrimaryMetric": fixed["dPrimaryMetric"], "dTotalEHP": fixed["dTotalEHP"], "gain": gain, "breaks": [], "safe": True, "runes": after,
            "runeSwap": "; ".join(f"{before[i] if i < len(before) else 'empty'} -> {name}" for i, name in enumerate(after) if i >= len(before) or before[i] != name),
        })
    return sorted((r for r in out if r["gain"] > 0.5), key=lambda r: -r["gain"])


def outlook(
    xml_path: Path, options: dict[str, Any], rows: list[dict[str, Any]], weights: tuple[float, ...], base_hazards: set[str], rates_ex: dict[str, float], top: int = 9,
) -> list[dict[str, Any]]:
    """The items that are good now and can still improve, best first."""
    pool: dict[str, dict[str, Any]] = {}
    for r in sorted(rows, key=lambda r: -r["gain"]):
        room = open_affixes(r["entry"])
        if room and r["safe"] and r["id"] not in pool and len(pool) < top:
            pool[r["id"]] = {**r, "open": room}
    if not pool:
        return []

    results = _engine(xml_path, {**options, "craftFloor": ORB_FLOOR}, [
        {**{k: c[k] for k in ("id", "slotName", "rawText", "ilvl", "open")}, "runes": c.get("runes"), "present": present_hashes(c["entry"])} for c in pool.values()
    ])
    out = []
    for r in results:
        if r.get("error") or not r["outcomes"]:
            continue
        now = r["now"]
        rolls = []
        for o in r["outcomes"]:
            gain = weights[0] * (o["dPrimaryMetric"] - now["dPrimaryMetric"]) + weights[1] * (o["dTotalEHP"] - now["dTotalEHP"])
            rolls.append({**o, "gain": round(gain, 2), "newHazards": sorted(set(o["hazards"]) - set(now["hazards"]) - base_hazards), "text": re.sub(r"\((-?[\d.]+)-(-?[\d.]+)\)", r"\1-\2", o["text"])})
        rolls.sort(key=lambda o: (bool(o["newHazards"]), -o["gain"]))
        good = [o for o in rolls if o["gain"] >= GOOD and not o["newHazards"]]
        out.append({
            "id": r["id"], "item": pool[r["id"]], "open": pool[r["id"]]["open"], "possible": len(rolls), "useful": len(good), "best": good[:3],
            "harmful": [o["text"] for o in rolls if o["newHazards"]], "orb": ORB_NAME, "orbEx": rates_ex.get(ORB),
            # Not a forecast: only a fair way to compare items with each other, since the odds are unknown
            "evenAverage": round(sum(max(0.0, o["gain"]) for o in rolls if not o["newHazards"]) / len(rolls), 2),
        })
    out.sort(key=lambda x: -(x["item"]["gain"] + x["evenAverage"] * min(2, sum(x["open"].values()))))
    return [x for x in out if x["useful"]]
