#!/usr/bin/env python3
"""Find item upgrades on the PoE2 trade site for a PoB2 build.

Every search is derived from the build (or from a config file), every listing is equipped in the PoB2 engine, and every
recommended item gets a link that has been checked to show that very item.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import trade_api
import trade_craft
import trade_plan
from pob_common import ROOT_DIR, BuildImportError, describe_import, fmt_num, fmt_pct, load_build_xml, run_engine_json
from pob_sim import run_pob_sim

# damage, EHP, physical max hit, chaos max hit
RANK_WEIGHTS = {"dps": (1.0, 0.1, 0.0, 0.0), "balanced": (1.0, 0.5, 0.2, 0.1), "tank": (0.4, 1.0, 0.5, 0.25)}
WORKERS = 3
BIG_GAIN = 5.0  # percent; from here an item is worth showing even when it costs more than maxLoss
MIN_PRICE_DIV = 0.1  # below this the price no longer matters, only the trouble of trading


def scan_for_trade(xml_path: Path, options: dict[str, Any], cfg: dict[str, Any], slots: list[str] | None) -> dict[str, Any]:
    return run_engine_json(
        "pob_scanner.lua",
        {
            **options,
            "mode": cfg["mode"],
            "sections": ["populateBaseline", "scanSlotContributions", "generateTradeQueries"],
            "skipModBreakdown": True,
            "tradeSlots": slots,
            "configuredSlots": trade_plan.configured_slots(cfg),
        },
        xml_path,
    )


def simulate(xml_path: Path, options: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Equip every candidate in PoB2, spread over a few engines."""
    def run(chunk: list[dict[str, Any]]) -> list[dict[str, Any]]:
        with tempfile.TemporaryDirectory(prefix="pob2_cand_") as tmp:
            path = Path(tmp) / "candidates.json"
            path.write_text(json.dumps([{k: c[k] for k in ("id", "slotName", "rawText")} for c in chunk]), encoding="utf-8")
            return run_engine_json("pob_eval_items.lua", options, xml_path, path)

    chunks = [c for c in (candidates[i::WORKERS] for i in range(WORKERS)) if c]
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        return [r for part in pool.map(run, chunks) for r in part]


def share_between_rings(candidates: list[dict[str, Any]], slots: list[str]) -> list[dict[str, Any]]:
    """A ring found for one finger may be the better swap on the other one."""
    rings = [s for s in slots if s.startswith("Ring")]
    out = {(c["id"], c["slotName"]): c for c in candidates}
    for c in candidates:
        if c["slotName"] in rings:
            for slot in rings:
                out.setdefault((c["id"], slot), {**c, "slotName": slot})
    return list(out.values())


def rank(candidates: list[dict[str, Any]], rows: list[dict[str, Any]], cfg: dict[str, Any], rates: dict[str, Any], base_hazards: set[str] | None = None) -> dict[str, Any]:
    """Join listings with their simulation. Listings without a usable price never enter a ranking."""
    by_key = {(r.get("id"), r.get("slotName")): r for r in rows}
    w = RANK_WEIGHTS[cfg["mode"]]
    per_div = float(rates["exPerDiv"])
    stats = {"listed": len(candidates), "unpriced": 0, "overBudget": 0, "notSimulated": 0, "notBetter": 0, "tradeOff": 0}
    upgrades: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    trade_offs: list[dict[str, Any]] = []
    eligible: list[dict[str, Any]] = []
    failures: list[str] = []
    for c in candidates:
        r = by_key.get((c["id"], c["slotName"])) or {}
        if c["priceEx"] is None:
            stats["unpriced"] += 1
            continue
        # The site converts currencies with its own rates; hold the listing to the budget with ours
        if c["priceEx"] > trade_api.parse_budget(trade_plan.slot_settings(cfg, c["slotName"])["budget"], rates["ratesEx"]) * 1.02:
            stats["overBudget"] += 1
            continue
        if not r.get("parsedOk"):
            stats["notSimulated"] += 1
            failures.append(f"{c['displayName']}: {r.get('parseError') or 'no result'}")
            continue
        row = {**c, **{k: v for k, v in r.items() if k not in ("id", "slotName")}}
        d = [float(row.get(k) or 0) for k in ("dPrimaryMetric", "dTotalEHP", "dPhysMaxHit", "dChaosMaxHit")]
        row["gain"] = round(sum(a * b for a, b in zip(w, d)), 2)
        row["priceDiv"] = round(c["priceEx"] / per_div, 3)
        row["gainPerDiv"] = round(row["gain"] / max(row["priceDiv"], MIN_PRICE_DIV), 2)
        row["newHazards"] = sorted({h["code"] for h in row.get("hazards") or []} - (base_hazards or set()))
        row["safe"] = not row.get("breaks") and not row["newHazards"]
        eligible.append(row)
        if cfg["mode"] != "dps" and min(d[0], d[1]) < -cfg["maxLoss"]:
            if max(d[0], d[1]) >= BIG_GAIN:
                stats["tradeOff"] += 1
                trade_offs.append(row)
                continue
            stats["notBetter"] += 1
            rejected.append(row)
            continue
        if row["gain"] <= 0.5:
            stats["notBetter"] += 1
            rejected.append(row)
            continue
        upgrades.append(row)
    upgrades.sort(key=lambda x: (x["safe"], x["gain"]), reverse=True)
    rejected.sort(key=lambda x: x["gain"], reverse=True)
    trade_offs.sort(key=lambda x: (x["safe"], x["gain"]), reverse=True)
    return {"upgrades": upgrades, "tradeOffs": trade_offs, "rejected": rejected, "eligible": eligible, "stats": stats, "failures": failures[:10]}


# --- Items together with support swaps -------------------------------------------------------------------------------

def _whatif(xml_path: Path, options: dict[str, Any], scenarios: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Simulate scenarios on parallel engines. Adds the change of the weaker weapon set's EHP, like the item simulation."""
    chunks = [scenarios[i::WORKERS] for i in range(WORKERS)]

    def run(chunk: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not chunk:
            return []
        data = run_pob_sim({"command": "whatif", "xmlPath": str(xml_path), "options": options, "scenarios": [{"name": str(i), "mutations": s["mutations"]} for i, s in enumerate(chunk)]})
        base = min(data["baseline"]["ws1EHP"], data["baseline"]["ws2EHP"]) or 1
        for r in data["scenarios"]:
            r["dEHP"] = round(100 * (min(r["ws1EHP"], r["ws2EHP"]) / base - 1), 2)
        return [{**s, "result": r} for s, r in zip(chunk, data["scenarios"])]

    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        return [r for part in pool.map(run, chunks) for r in part]


def _clean(result: dict[str, Any], base_hazards: set[str]) -> bool:
    return not result.get("errors") and not result.get("breaks") and not {h["code"] for h in result.get("hazards") or []} - base_hazards


def _swap(skill: str, old: str, new: str, fixes: str | None = None, about: str | None = None) -> dict[str, Any]:
    return {"skill": skill, "from": old, "to": new, "fixes": fixes, "about": about, "text": f"{skill}: {old} -> {new}", "mutations": {"setGems": [{"skillName": skill, "swapSupport": {"from": old, "to": new}}]}}


def choose_swaps(rows: list[dict[str, Any]], per_kind: int = 5) -> list[dict[str, Any]]:
    """The two strongest swaps, then the best one for each other support that could be given up, so there is a choice."""
    rows = sorted(rows, key=lambda r: -r["result"]["dPrimaryMetric"])
    out: list[dict[str, Any]] = []
    for r in rows:
        if len(out) < 2 and r["to"] not in {o["to"] for o in out}:
            out.append(r)
    for r in rows:
        if len(out) < per_kind and r["from"] not in {o["from"] for o in out}:
            out.append(r)
    return out


def find_swaps(xml_path: Path, options: dict[str, Any], analysis: dict[str, Any], cfg: dict[str, Any], base_hazards: set[str]) -> list[dict[str, Any]]:
    """Support swaps worth combining with an item: those that remove a hazard, and each main skill's best ones."""
    profile = run_pob_sim({"command": "profile", "xmlPath": str(xml_path), "options": options})
    supports: dict[str, list[str]] = {}
    for sk in profile["skills"]:
        supports.setdefault(sk["name"], sk["supports"])
    keep = {k.lower() for k in cfg["keepSupports"]}
    unknown = keep - {x.lower() for sups in supports.values() for x in sups}
    if unknown:
        raise trade_plan.ConfigError(f"keepSupports: the build does not use {', '.join(sorted(unknown))}")

    fixing = [
        _swap(fix["skillName"], old, new["name"], code, new.get("description"))
        for code, fix in (analysis.get("hazardFixes") or {}).items()
        for new in fix.get("supports") or []
        for old in supports.get(fix["skillName"], [])
        if old.lower() not in keep
    ]
    mains = [x for x in str(analysis["primaryMetric"].get("skillName") or "").split(" + ") if supports.get(x)]

    def best_of(skill: str) -> list[dict[str, Any]]:
        data = run_pob_sim({"command": "supports", "xmlPath": str(xml_path), "options": options, "skillName": skill, "top": 40})
        return [
            {**_swap(skill, r["fromSupport"], r["toSupport"], None, r.get("toDescription")), "result": {"dPrimaryMetric": r["dPrimaryMetric"], "breaks": r.get("breaks"), "hazards": r.get("hazards")}}
            for r in data.get("bestSwaps") or []
            if r["fromSupport"] in supports[skill] and r["fromSupport"].lower() not in keep
        ]

    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        general = [r for part in pool.map(best_of, mains) for r in part]
    fixed = [r for r in _whatif(xml_path, options, fixing) if _clean(r["result"], base_hazards) and r["result"]["dPrimaryMetric"] > -5] if fixing else []
    out = choose_swaps(fixed)
    for skill in mains:
        rows = [r for r in general if r["skill"] == skill and _clean(r["result"], base_hazards) and r["result"]["dPrimaryMetric"] > 1]
        out += [r for r in choose_swaps(rows, 2) if r["text"] not in {o["text"] for o in out}]
    return out


def pair_items(xml_path: Path, options: dict[str, Any], eligible: list[dict[str, Any]], swaps: list[dict[str, Any]], cfg: dict[str, Any], base_hazards: set[str]) -> list[dict[str, Any]]:
    """Items and support swaps simulated together. Only pairs in which the item adds something to the swap are kept."""
    w = RANK_WEIGHTS[cfg["mode"]]
    # A support cannot repair a missing attribute or resistance, so items that break those are not paired
    usable = sorted((r for r in eligible if not r.get("breaks")), key=lambda r: -float(r["dPrimaryMetric"]))
    # nor lost EHP. And one slot full of strong items must not crowd out the others.
    if cfg["mode"] != "dps":
        usable = [r for r in usable if float(r["dTotalEHP"]) >= -cfg["maxLoss"]]
    chosen: dict[str, dict[str, Any]] = {}
    for hazardous, total in ((True, 8), (False, 4)):
        group = [r for r in usable if bool(r["newHazards"]) == hazardous]
        place: dict[str, int] = {}
        turns = []
        for r in group:
            place[r["slotName"]] = place.get(r["slotName"], 0) + 1
            turns.append((place[r["slotName"]], r))
        for _, r in sorted(turns, key=lambda x: x[0])[:total]:
            chosen.setdefault(r["id"], r)
    scenarios = [
        {"item": item, "swap": swap, "mutations": {**swap["mutations"], "replaceItems": [{"slotName": item["slotName"], "rawText": item["rawText"], "preserveRunes": True, "preserveAnoint": True}]}}
        for item in chosen.values() for swap in swaps
        if swap["fixes"] or not item["newHazards"]
    ]
    out = []
    for s in _whatif(xml_path, options, scenarios) if scenarios else []:
        r, alone = s["result"], float(s["swap"]["result"]["dPrimaryMetric"])
        if not _clean(r, base_hazards) or r.get("warnings"):
            continue
        adds = 100 * ((1 + r["dPrimaryMetric"] / 100) / (1 + alone / 100) - 1)
        value = w[0] * adds + w[1] * r["dEHP"]
        if value <= 0.5 or (cfg["mode"] != "dps" and min(adds, r["dEHP"]) < -cfg["maxLoss"]):
            continue
        out.append({
            "id": s["item"]["id"], "item": s["item"], "swap": s["swap"]["text"], "from": s["swap"]["from"], "to": s["swap"]["to"], "fixes": s["swap"]["fixes"] if s["item"]["newHazards"] else None, "about": s["swap"]["about"], "swapAlone": alone,
            "together": r["dPrimaryMetric"], "itemAdds": round(adds, 2), "dEHP": r["dEHP"], "value": round(value, 2),
        })
    # Per item: the strongest pair, one with another new support, and one that gives up another old support
    kept: list[dict[str, Any]] = []
    items = sorted({x["id"] for x in out}, key=lambda i: (-max(x["value"] for x in out if x["id"] == i), i))
    for item_id in items[:5]:
        mine = sorted((x for x in out if x["id"] == item_id), key=lambda x: (-x["together"], x["swap"]))
        best = mine[0]
        other_new = next((x for x in mine if x["to"] != best["to"]), None)
        other_old = next((x for x in mine if x["from"] not in {best["from"], (other_new or best)["from"]}), None)
        kept += [x for x in (best, other_new, other_old) if x]
    return kept


def pick(upgrades: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    """Round-robin over the strongest and the best value upgrades, each item once, at most three per slot."""
    strongest = list(upgrades)
    value = sorted(upgrades, key=lambda x: (x["safe"], x["gainPerDiv"]), reverse=True)
    out: list[dict[str, Any]] = []
    ids: set[str] = set()
    per_slot: dict[str, int] = {}
    for pair in zip(strongest, value):
        for row in pair:
            if row["id"] in ids or per_slot.get(row["slotName"], 0) >= 3:
                continue
            ids.add(row["id"])
            per_slot[row["slotName"]] = per_slot.get(row["slotName"], 0) + 1
            out.append(row)
    return out[:count]


EARLY_CHECKS = 2  # links confirmed per slot before the next slot is searched


def verify_links(client: trade_api.TradeClient, catalog: trade_api.TradeCatalog, rows: list[dict[str, Any]], wanted: int, listing: str, known: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """Check items on the site, most important first, until enough are confirmed. Returns a link state per item id."""
    links: dict[str, dict[str, Any]] = dict(known or {})
    for row in rows:
        if row["id"] in links or sum(x["state"] != "gone" for x in links.values()) >= wanted:
            continue
        try:
            links[row["id"]] = trade_api.verify_item_link(client, catalog, row["entry"], listing)
        except trade_api.TradeError as exc:
            links[row["id"]] = {"state": "unverified", "url": None, "error": str(exc)}
    return links


def find_upgrades(
    xml_path: Path, analysis: dict[str, Any], cfg: dict[str, Any], options: dict[str, Any], client: trade_api.TradeClient,
    catalog: trade_api.TradeCatalog, rates: dict[str, Any], dry_run: bool = False, reuse: bool = False,
) -> dict[str, Any]:
    saved = xml_path.with_name("trade_candidates.json")
    wanted = int(cfg["verifyTop"])
    base_hazards = {h["code"] for h in analysis.get("hazards") or []}
    links: dict[str, dict[str, Any]] = {}

    def check_slot(found: list[dict[str, Any]]) -> None:
        """Confirm a slot's best items at once: a pause later in the scan must not leave every link unchecked."""
        ranked = rank(found, simulate(xml_path, options, found), cfg, rates, base_hazards)
        best = [r for r in ranked["upgrades"] + ranked["tradeOffs"] if r["safe"]][:EARLY_CHECKS]
        links.update(verify_links(client, catalog, best, len(best), cfg["listing"]))

    if reuse:
        if not saved.is_file():
            raise ValueError("--reuse needs an earlier search in the same --out-dir")
        data = json.loads(saved.read_text(encoding="utf-8"))
        candidates, searches = data["candidates"], data["searches"]
        for c in candidates:
            c["priceEx"] = trade_api.price_to_ex(c["priceAmount"], c["priceCurrency"], rates["ratesEx"])
    else:
        candidates, searches = trade_plan.run_searches(analysis, cfg, client, catalog, rates, dry_run, check_slot if wanted else None)
        if candidates:
            saved.write_text(json.dumps({"candidates": candidates, "searches": searches}, ensure_ascii=False), encoding="utf-8")
    result: dict[str, Any] = {"rates": rates, "searches": searches, "mode": cfg["mode"], "maxLoss": cfg["maxLoss"], "picks": [], "upgrades": [], "tradeOffs": [], "pairs": [], "repaired": [], "crafts": []}
    if dry_run:
        return result
    slots = [t["slotName"] for t in analysis.get("tradeQueries") or [] if trade_plan.slot_settings(cfg, t["slotName"])["enabled"]]
    candidates = share_between_rings(candidates, slots)
    print(f"      Simulating {len(candidates)} item swaps in PoB2...", flush=True)
    ranked = rank(candidates, simulate(xml_path, options, candidates), cfg, rates, base_hazards)
    swaps: list[dict[str, Any]] = []
    pairs: list[dict[str, Any]] = []
    if cfg["pairSupports"] and ranked["eligible"]:
        print("      Testing items together with support swaps...", flush=True)
        swaps = find_swaps(xml_path, options, analysis, cfg, base_hazards)
        pairs = pair_items(xml_path, options, ranked["eligible"], swaps, cfg, base_hazards)

    crafts: list[dict[str, Any]] = []
    repaired: list[dict[str, Any]] = []
    if cfg["craftIdeas"] and ranked["eligible"]:
        print("      Looking at what one more modifier could add...", flush=True)
        # A big EHP loss may be what the open modifier repairs, but an item that is worse overall is no start
        starts = [r for r in ranked["eligible"] if r["gain"] > 0 or max(r["dPrimaryMetric"], r["dTotalEHP"]) >= BIG_GAIN]
        repaired = trade_craft.repair_with_runes(xml_path, options, starts, RANK_WEIGHTS[cfg["mode"]])
        crafts = trade_craft.outlook(xml_path, options, repaired + starts, RANK_WEIGHTS[cfg["mode"]], base_hazards, rates["ratesEx"])[:5]

    picks = pick(ranked["upgrades"], 10)
    trade_offs = ranked["tradeOffs"][:5]
    if wanted and (picks or pairs or trade_offs or crafts or repaired):
        # What can be bought and worn comes first
        order = [p for p in picks if p["safe"]][:4] + [p["item"] for p in pairs[:3]] + repaired[:3] + [c["item"] for c in crafts[:2]] + picks + trade_offs + [p["item"] for p in pairs]
        print(f"      Checking the links of up to {wanted} items...", flush=True)
        links = verify_links(client, catalog, order, wanted, cfg["listing"], links)
    gone = {i for i, x in links.items() if x["state"] == "gone"}
    ranked["stats"]["goneSinceSearch"] = len(gone)

    def out(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**{k: v for k, v in r.items() if k not in ("entry", "rawText")}, "itemLink": links.get(r["id"])} for r in rows if r["id"] not in gone]

    result.update(
        picks=out(picks), upgrades=out(ranked["upgrades"]), tradeOffs=out(trade_offs), closest=out(ranked["rejected"][:5]),
        pairs=[{**p, "item": out([p["item"]])[0]} for p in pairs if p["id"] not in gone],
        repaired=out(repaired[:6]),
        crafts=[{**c, "item": out([c["item"]])[0]} for c in crafts if c["id"] not in gone],
        swaps=[{"text": x["text"], "fixes": x["fixes"], "dPrimaryMetric": x["result"]["dPrimaryMetric"]} for x in swaps],
        stats=ranked["stats"], failures=ranked["failures"], siteSearches=client.searches,
    )
    return result


def _link(row: dict[str, Any]) -> str:
    link = row.get("itemLink") or {}
    label = {"exact": "exact item", "listed": f"1 of {link.get('total')}"}.get(link.get("state"), "")
    return f"[{label}]({link['url']})" if link.get("url") else f"[its search]({row['searchUrl']}), result {row['searchRank']} (not checked)"


def _price(row: dict[str, Any]) -> str:
    return f"{row['priceAmount']:g} {row['priceCurrency']} (~{fmt_num(row['priceEx'], 0)} ex)"


def _table(rows: list[tuple[int, dict[str, Any]]], metric: str) -> list[str]:
    lines = [f"| # | Slot | Item | Price | Δ{metric} | ΔEHP | ΔPhys hit | Gain/div | Breaks | Link |", "|---:|---|---|---:|---:|---:|---:|---:|---|---|"]
    for i, p in rows:
        issues = [*(p.get("breaks") or []), *(p.get("newHazards") or [])]
        lines.append(
            f"| {i} | {p['slotName']} | {p['displayName']} | {_price(p)} | {fmt_pct(p.get('dPrimaryMetric'))} | "
            f"{fmt_pct(p.get('dTotalEHP'))} | {fmt_pct(p.get('dPhysMaxHit'))} | {fmt_num(p['gainPerDiv'])} | {', '.join(issues) or '-'} | {_link(p)} |"
        )
    return lines


def _details(i: int, p: dict[str, Any]) -> str:
    notes = f" **Not counted: {'; '.join(p['warnings'])}**" if p.get("warnings") else ""
    return f"{i}. **{p['displayName']}**: {'; '.join(p.get('modsPreview') or [])}.{notes} ([found by this search, result {p['searchRank']}]({p['searchUrl']}))"


def render(result: dict[str, Any], analysis: dict[str, Any]) -> list[str]:
    rates = result["rates"]
    metric = (analysis.get("primaryMetric") or {}).get("name") or "DPS"
    lines = [f"- Rates: 1 div = {fmt_num(rates['exPerDiv'])} ex, 1 chaos = {fmt_num(rates['exPerChaos'], 2)} ex ({rates['source']})"]
    if "fallback" in str(rates["source"]):
        lines.append("- **WARNING: live exchange rates are unavailable. Prices below use old rates; check them on the site.**")
    st = result.get("stats")
    if st:
        lines.append(
            f"- {st['listed']} item/slot pairs: {len(result['upgrades'])} upgrades, {st['tradeOff']} big trade-offs, {st['notBetter']} not better, {st['notSimulated']} not readable by PoB2, "
            f"{st['unpriced']} without a known price, {st['overBudget']} over budget, {st['goneSinceSearch']} sold or changed since the search"
        )
        listed = [*result["picks"], *result["tradeOffs"]]
        known = {p["id"] for p in listed}
        listed += {p["id"]: p["item"] for p in [*result["pairs"], *({"id": r["id"], "item": r} for r in result.get("repaired", [])), *result.get("crafts", [])] if p["id"] not in known}.values()
        numbered = list(enumerate(listed, 1))
        n = len(result["picks"])
        safe = [(i, p) for i, p in numbered[:n] if p["safe"]]
        unsafe = [(i, p) for i, p in numbered[:n] if not p["safe"]]
        lines += ["", "### Fits as is", *(_table(safe, metric) if safe else ["Nothing found: no item within the budget improves the build without breaking something or costing more than maxLoss."])]
        if result["pairs"]:
            of = {p["id"]: i for i, p in reversed(numbered)}
            lines += [
                "", "### Fits together with a support swap", f"| # | Item | Price | Support swap | Together Δ{metric} | Swap alone | Item adds | ΔEHP | Link |", "|---:|---|---:|---|---:|---:|---:|---:|---|",
                *(f"| {of[p['id']]} | {p['item']['slotName']}: {p['item']['displayName']} | {_price(p['item'])} | {p['swap']}{' (removes ' + p['fixes'] + ')' if p['fixes'] else ''} | {fmt_pct(p['together'])} | {fmt_pct(p['swapAlone'])} | {fmt_pct(p['itemAdds'])} | {fmt_pct(p['dEHP'])} | {_link(p['item'])} |" for p in result["pairs"]),
                "", *(f"- `{name}`: {about}" for name, about in {p["to"]: p["about"] for p in result["pairs"] if p.get("about")}.items()),
                "", "_\"Item adds\" is what the purchase brings on top of the free swap. The support you give up may matter for things that are not scored: area, extra projectiles, fuse time, ground effects. List it under keepSupports to protect it. A bonus with a condition (such as \"against Ignited enemies\") is counted as if the condition always holds._",
            ]
        if result.get("repaired"):
            of = {p["id"]: i for i, p in reversed(numbered)}
            lines += [
                "", "### Fits after changing its runes", f"| # | Slot | Item | Price | Runes to change | Δ{metric} | ΔEHP | Link |", "|---:|---|---|---:|---|---:|---:|---|",
                *(f"| {of[r['id']]} | {r['slotName']} | {r['displayName']} | {_price(r)} | {r['runeSwap']} | {fmt_pct(r['dPrimaryMetric'])} | {fmt_pct(r['dTotalEHP'])} | {_link(r)} |" for r in result["repaired"]),
                "", "_Compared with your current runes in the new item. This result is certain, unlike adding a modifier. The price of the runes is not included._",
            ]
        if result.get("crafts"):
            of = {p["id"]: i for i, p in reversed(numbered)}
            orb = result["crafts"][0]
            lines += [
                "", "### Good now, and can still be crafted on", f"| # | Item | Price | Now Δ{metric} | Now ΔEHP | Open | Useful / possible mods | Best that could be added | Link |", "|---:|---|---:|---:|---:|---|---:|---|---|",
                *(
                    f"| {of[c['id']]} | {c['item']['slotName']}: {c['item']['displayName']} | {_price(c['item'])} | {fmt_pct(c['item']['dPrimaryMetric'])} | {fmt_pct(c['item']['dTotalEHP'])} | "
                    f"{'after ' + c['item']['runeSwap'] + ', ' if c['item'].get('runeSwap') else ''}{', '.join(f'{n} {side.lower()}' for side, n in c['open'].items() if n)} | {c['useful']} / {c['possible']} | "
                    + "<br>".join(f"{b['text']} ({b['side'].lower()}): {metric} {fmt_pct(b['dPrimaryMetric'])}, EHP {fmt_pct(b['dTotalEHP'])}" for b in c["best"][:2]) + f" | {_link(c['item'])} |"
                    for c in result["crafts"]
                ),
                "", f"_One {orb['orb']} (~{fmt_num(orb['orbEx'])} ex) adds one random modifier to an open place. The mods shown are middle rolls. How likely each one is, is not public: \"useful / possible\" counts kinds of modifiers and is not a chance. "
                "Check the item in game before crafting._",
            ]
            harmful = sorted({h for c in result["crafts"] for h in c["harmful"]})
            if harmful:
                lines.append(f"- Careful, these could be added too and would create a hazard: {'; '.join(harmful[:4])}")
        if unsafe:
            lines += ["", "### Stronger, but only after fixing what they break", *_table(unsafe, metric)]
        if result["tradeOffs"]:
            lines += ["", f"### Big gain, big cost (loses more than {result['maxLoss']:g}% of damage or EHP)", *_table(numbered[n : n + len(result["tradeOffs"])], metric)]
        if numbered:
            lines += ["", *(_details(i, p) for i, p in numbered)]
            lines += ["", "_Simulated with your current runes and anoint moved to the new item where it can take them. Rings are searched once and tested in both slots. Items are not tested together with each other._"]
        elif result.get("closest"):
            lines += ["", "The closest ones:"]
            lines += [
                f"- {r['slotName']}: {r['displayName']} ({_price(r)}): {metric} {fmt_pct(r.get('dPrimaryMetric'))}, EHP {fmt_pct(r.get('dTotalEHP'))}{', breaks ' + ', '.join(r['breaks']) if r.get('breaks') else ''} ({'; '.join(r.get('modsPreview') or [])})"
                for r in result["closest"]
            ]
    for x in analysis.get("skippedSlots") or []:
        lines.append(f"- Not searched: **{x['slotName']}**, {x['reason']}")
    lines += ["", "### Searches (each link opens exactly the query described)"]
    for s in result["searches"]:
        if s.get("error"):
            link = f" ([open the search yourself]({s['url']}): {s['describe']})" if s.get("url") else ""
            lines.append(f"- **{s['slotName']}** ({s['kind']}): NOT SEARCHED, {s['error']}{link}")
            continue
        rough = " **Sorted by one stat only: these requirements leave no room for the full ranking without a login.**" if s.get("coarse") else ""
        rough = f"{rough} **Too many even at the strictest step: only the best of several sort orders were read.**" if s.get("whole") is False else rough
        total = f"{s['total']}{'+' if s.get('inexact') else ''} listings, read {s['read']}{', left out ' + str(s['leftOut']) if s.get('leftOut') else ''}" if "total" in s else "not run"
        flag = "" if s.get("linkMatchesQuery", True) else " **(link differs from the query)**"
        lines.append(f"- **{s['slotName']}** ({s['kind']}): [open]({s['url']}){flag} ({total}): {s['describe']}{rough}")
    return lines


def add_trade_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", type=Path, default=None, help="Search config (see trade_config.example.json)")
    p.add_argument("--league", default=None)
    p.add_argument("--realm", default=None)
    p.add_argument("--mode", choices=["balanced", "tank", "dps"], default=None, help="How damage and EHP are weighed")
    p.add_argument("--budget", default=None, help="Budget per item, e.g. '2 div', '300 ex', '50 chaos'")
    p.add_argument("--listed-within", default=None, help="1hour 3hours 12hours 1day 3days 1week 2weeks 1month 2months")
    p.add_argument("--slots", default=None, help="Only these slots, e.g. 'Ring,Gloves,Weapon 1 Swap'")
    p.add_argument("--require", action="append", default=[], metavar="'SLOT: STAT >= N'", help="Extra requirement; repeatable")
    p.add_argument("--results", type=int, default=None, help="Listings read per search (default 20)")
    p.add_argument("--reuse", action="store_true", help="Rank the items of the previous search again instead of searching")
    p.add_argument("--verify-top", type=int, default=None, help="Recommended items whose link is checked (default 10)")


def config_from_args(args: argparse.Namespace, catalog: trade_api.TradeCatalog) -> tuple[dict[str, Any], list[str] | None]:
    overrides = {
        "league": args.league, "realm": args.realm, "mode": args.mode, "budget": args.budget, "listedWithin": args.listed_within,
        "results": args.results, "verifyTop": args.verify_top, "require": [trade_plan.parse_require(r) for r in args.require],
    }
    cfg = trade_plan.load_config(args.config, overrides, catalog)
    slots = [trade_plan.canonical_slot(s) for s in args.slots.split(",") if s.strip()] if args.slots else None
    return cfg, slots


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("build", help="Share link (poe.ninja/poe2/pob, pobb.in, maxroll, poe2db), PoB code or XML file")
    add_trade_options(parser)
    parser.add_argument("--profile", default="auto", choices=["auto", "raw", "gemling_oil_ignite"])
    parser.add_argument("--skill-group", type=int, default=None, help="Optimize this skill group instead of the build's primary metric")
    parser.add_argument("--dry-run", action="store_true", help="Show the searches and their links without contacting the trade search")
    parser.add_argument("--find-stat", metavar="TEXT", default=None, help="List trade stats whose text contains these words, then exit")
    parser.add_argument("--out-dir", type=Path, default=ROOT_DIR / "output")
    args = parser.parse_args()

    try:
        catalog = trade_api.TradeCatalog.load()
        if args.find_stat:
            words = args.find_stat.lower().split()
            for sid, text in catalog.text.items():
                if all(x in text.lower() for x in words):
                    print(f"{sid:40} {text}")
            return 0
        cfg, slots = config_from_args(args, catalog)
        options = {"profile": args.profile, "mainSocketGroup": args.skill_group}
        args.out_dir.mkdir(parents=True, exist_ok=True)
        xml_path = args.out_dir / "trade_build.xml"
        load_build_xml(args.build, xml_path)
        print("[1/2] Measuring what each mod is worth to this build...", flush=True)
        analysis = scan_for_trade(xml_path, options, cfg, slots)
        for note in describe_import(analysis.get("initMeta") or {}):
            print(f"      {note}")
        for err in analysis.get("errors") or []:
            raise RuntimeError(f"engine stage {err['stage']} failed: {err['error']}")
        rates = trade_api.fetch_currency_rates(cfg["realm"], cfg["league"])
        print("[2/2] " + ("Building searches..." if args.dry_run else "Searching the trade site..."), flush=True)
        client = trade_api.TradeClient(cfg["realm"], cfg["league"])
        result = find_upgrades(xml_path, analysis, cfg, options, client, catalog, rates, args.dry_run, args.reuse)
    except (BuildImportError, trade_plan.ConfigError, trade_api.TradeError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    char, pm = analysis["character"], analysis["primaryMetric"]
    head = [f"# Trade upgrades: {char.get('ascendClassName')} Lv.{char.get('level')} ({cfg['league']}, {cfg['mode']})", f"- {pm['name']} {fmt_num(pm['value'])} ({pm.get('skillName')}), EHP {fmt_num(char.get('TotalEHP'), 0)}"]
    text = "\n".join(head + render(result, analysis)) + "\n"
    report = args.out_dir / "trade_report.md"
    report.write_text(text, encoding="utf-8")
    (args.out_dir / "trade.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n" + text + f"\nSaved: {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
