#!/usr/bin/env python3
"""Find item upgrades on the PoE2 trade site for a PoB2 build.

Every search is derived from the build (or from a config file), every listing is equipped in the PoB2 engine, and every
recommended item gets a link that has been checked to show that very item.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import trade_api
import trade_plan
from pob_common import ROOT_DIR, BuildImportError, describe_import, fmt_num, fmt_pct, load_build_xml, run_engine_json

# damage, EHP, physical max hit, chaos max hit
RANK_WEIGHTS = {"dps": (1.0, 0.1, 0.0, 0.0), "balanced": (1.0, 0.5, 0.2, 0.1), "tank": (0.4, 1.0, 0.5, 0.25)}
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
        },
        xml_path,
    )


def simulate(xml_path: Path, options: dict[str, Any], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not candidates:
        return []
    with tempfile.TemporaryDirectory(prefix="pob2_cand_") as tmp:
        path = Path(tmp) / "candidates.json"
        path.write_text(json.dumps([{k: c[k] for k in ("id", "slotName", "rawText")} for c in candidates]), encoding="utf-8")
        return run_engine_json("pob_eval_items.lua", options, xml_path, path)


def share_between_rings(candidates: list[dict[str, Any]], slots: list[str]) -> list[dict[str, Any]]:
    """A ring found for one finger may be the better swap on the other one."""
    rings = [s for s in slots if s.startswith("Ring")]
    out = {(c["id"], c["slotName"]): c for c in candidates}
    for c in candidates:
        if c["slotName"] in rings:
            for slot in rings:
                out.setdefault((c["id"], slot), {**c, "slotName": slot})
    return list(out.values())


def rank(candidates: list[dict[str, Any]], rows: list[dict[str, Any]], cfg: dict[str, Any], rates: dict[str, Any]) -> dict[str, Any]:
    """Join listings with their simulation. Listings without a usable price never enter a ranking."""
    by_key = {(r.get("id"), r.get("slotName")): r for r in rows}
    w = RANK_WEIGHTS[cfg["mode"]]
    per_div = float(rates["exPerDiv"])
    stats = {"listed": len(candidates), "unpriced": 0, "overBudget": 0, "notSimulated": 0, "notBetter": 0}
    upgrades: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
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
        row["safe"] = bool(row.get("dropInSafe"))
        if row["gain"] <= 0.5 or (cfg["mode"] != "dps" and min(d[0], d[1]) < -10):
            stats["notBetter"] += 1
            rejected.append(row)
            continue
        upgrades.append(row)
    upgrades.sort(key=lambda x: (x["safe"], x["gain"]), reverse=True)
    rejected.sort(key=lambda x: x["gain"], reverse=True)
    return {"upgrades": upgrades, "rejected": rejected, "stats": stats, "failures": failures[:10]}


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


def verify_links(client: trade_api.TradeClient, catalog: trade_api.TradeCatalog, picks: list[dict[str, Any]], wanted: int, listing: str) -> tuple[list[dict[str, Any]], int]:
    """Check each pick on the site until enough are confirmed; items that are gone are dropped."""
    kept: list[dict[str, Any]] = []
    gone = 0
    for row in picks:
        if len(kept) >= wanted:
            break
        try:
            link = trade_api.verify_item_link(client, catalog, row["entry"], listing)
        except trade_api.TradeError as exc:
            link = {"state": "unverified", "url": None, "error": str(exc)}
        if link["state"] == "gone":
            gone += 1
            continue
        kept.append({**row, "itemLink": link})
    return kept, gone


def find_upgrades(
    xml_path: Path, analysis: dict[str, Any], cfg: dict[str, Any], options: dict[str, Any], client: trade_api.TradeClient,
    catalog: trade_api.TradeCatalog, rates: dict[str, Any], dry_run: bool = False, reuse: bool = False,
) -> dict[str, Any]:
    saved = xml_path.with_name("trade_candidates.json")
    if reuse:
        if not saved.is_file():
            raise ValueError("--reuse needs an earlier search in the same --out-dir")
        data = json.loads(saved.read_text(encoding="utf-8"))
        candidates, searches = data["candidates"], data["searches"]
        for c in candidates:
            c["priceEx"] = trade_api.price_to_ex(c["priceAmount"], c["priceCurrency"], rates["ratesEx"])
    else:
        candidates, searches = trade_plan.run_searches(analysis, cfg, client, catalog, rates, dry_run)
        if candidates:
            saved.write_text(json.dumps({"candidates": candidates, "searches": searches}, ensure_ascii=False), encoding="utf-8")
    result: dict[str, Any] = {"rates": rates, "searches": searches, "mode": cfg["mode"], "picks": [], "upgrades": []}
    if dry_run:
        return result
    slots = [t["slotName"] for t in analysis.get("tradeQueries") or [] if trade_plan.slot_settings(cfg, t["slotName"])["enabled"]]
    candidates = share_between_rings(candidates, slots)
    print(f"      Simulating {len(candidates)} item swaps in PoB2...", flush=True)
    ranked = rank(candidates, simulate(xml_path, options, candidates), cfg, rates)
    wanted = int(cfg["verifyTop"])
    picks = pick(ranked["upgrades"], wanted + 5 if wanted else 10)
    gone = 0
    if wanted and picks:
        print(f"      Checking the links of the top {min(wanted, len(picks))} items...", flush=True)
        picks, gone = verify_links(client, catalog, picks, wanted, cfg["listing"])
    ranked["stats"]["goneSinceSearch"] = gone
    drop = ("entry", "rawText")
    result.update(
        picks=[{k: v for k, v in p.items() if k not in drop} for p in picks],
        upgrades=[{k: v for k, v in u.items() if k not in drop} for u in ranked["upgrades"]],
        closest=[{k: v for k, v in r.items() if k not in drop} for r in ranked["rejected"][:5]],
        stats=ranked["stats"], failures=ranked["failures"], siteSearches=client.searches,
    )
    return result


def render(result: dict[str, Any], analysis: dict[str, Any]) -> list[str]:
    rates = result["rates"]
    metric = (analysis.get("primaryMetric") or {}).get("name") or "DPS"
    lines = [f"- Rates: 1 div = {fmt_num(rates['exPerDiv'])} ex, 1 chaos = {fmt_num(rates['exPerChaos'], 2)} ex ({rates['source']})"]
    st = result.get("stats")
    if st:
        lines.append(
            f"- {st['listed']} item/slot pairs: {len(result['upgrades'])} upgrades, {st['notBetter']} not better, {st['notSimulated']} not readable by PoB2, "
            f"{st['unpriced']} without a known price, {st['overBudget']} over budget, {st['goneSinceSearch']} sold or changed since the search"
        )
    if result["picks"]:
        numbered = list(enumerate(result["picks"], 1))
        if not any(p["safe"] for _, p in numbered):
            lines += ["", "**No upgrade fits as is. Each one below breaks something that has to be fixed first.**"]
        for title, safe in (("Recommended items", True), ("Stronger, but only after fixing what they break", False)):
            rows = [(i, p) for i, p in numbered if p["safe"] is safe]
            if not rows:
                continue
            lines += ["", f"### {title}", f"| # | Slot | Item | Price | Δ{metric} | ΔEHP | ΔPhys hit | Gain/div | Breaks | Link |", "|---:|---|---|---:|---:|---:|---:|---:|---|---|"]
            for i, p in rows:
                link = p.get("itemLink") or {}
                label = {"exact": "exact item", "listed": f"1 of {link.get('total')}"}.get(link.get("state"), "")
                cell = f"[{label}]({link['url']})" if link.get("url") else "link not checked"
                issues = [*(p.get("breaks") or []), *(h.get("code") for h in p.get("hazards") or [])]
                lines.append(
                    f"| {i} | {p['slotName']} | {p['displayName']} | {p['priceAmount']:g} {p['priceCurrency']} (~{fmt_num(p['priceEx'], 0)} ex) | {fmt_pct(p.get('dPrimaryMetric'))} | "
                    f"{fmt_pct(p.get('dTotalEHP'))} | {fmt_pct(p.get('dPhysMaxHit'))} | {fmt_num(p['gainPerDiv'])} | {', '.join(issues) or '-'} | {cell} |"
                )
        lines.append("")
        for i, p in enumerate(result["picks"], 1):
            lines.append(f"{i}. **{p['displayName']}**: {'; '.join(p.get('modsPreview') or [])} ([found by this search, result {p['searchRank']}]({p['searchUrl']}))")
        lines += ["", "_Simulated with your current runes and anoint moved to the new item where it can take them. Each change is measured alone; two swaps together can differ._"]
    elif st:
        lines += ["", "No listed item within the budget beats the current gear. The closest ones:"]
        for r in result.get("closest") or []:
            lines.append(
                f"- {r['slotName']}: {r['displayName']} ({r['priceAmount']:g} {r['priceCurrency']}): {metric} {fmt_pct(r.get('dPrimaryMetric'))}, "
                f"EHP {fmt_pct(r.get('dTotalEHP'))}{', breaks ' + ', '.join(r['breaks']) if r.get('breaks') else ''} ({'; '.join(r.get('modsPreview') or [])})"
            )
    lines += ["", "### Searches (each link opens exactly the query described)"]
    for s in result["searches"]:
        if s.get("error"):
            link = f" ([open the search yourself]({s['url']}): {s['describe']})" if s.get("url") else ""
            lines.append(f"- **{s['slotName']}** ({s['kind']}): NOT SEARCHED, {s['error']}{link}")
            continue
        total = f"{s['total']}{'+' if s.get('inexact') else ''} listings, read {s['read']}" if "total" in s else "not run"
        flag = "" if s.get("linkMatchesQuery", True) else " **(link differs from the query)**"
        lines.append(f"- **{s['slotName']}** ({s['kind']}): [open]({s['url']}){flag} ({total}): {s['describe']}")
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
