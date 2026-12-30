#!/usr/bin/env python3
"""Offline checks of the trade search, the build library and strict what-if. Never contacts the trade site."""

from __future__ import annotations

import concurrent.futures
import gzip
import json
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

import pob_common
import pob_guides
import pob_trade
import trade_api
import trade_plan

FIXTURES = ROOT_DIR / "tests" / "fixtures"
RATES = {"exalted": 1.0, "divine": 300.0, "chaos": 20.0}
FIRE = "explicit.stat_1573130764"


def check(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)


def raises(kind: type[Exception], fn: Any, needle: str = "") -> None:
    try:
        fn()
    except kind as exc:
        check(needle.lower() in str(exc).lower(), f"wrong message: {exc}")
        return
    raise AssertionError(f"expected {kind.__name__} ({needle})")


def catalog() -> trade_api.TradeCatalog:
    data = json.loads(gzip.decompress((FIXTURES / "trade_catalog.json.gz").read_bytes()))
    return trade_api.TradeCatalog(data["stats"], data["filters"], data["items"], data["leagues"])


def ring_query(cat: trade_api.TradeCatalog) -> dict[str, Any]:
    names = ["flat fire", "fire damage", "fire resistance", "cold resistance", "lightning resistance", "life"]
    ids = [cat.resolve(n) for n in names]
    return {"slotName": "Ring 1", "category": "accessory.ring", "topWeights": [{"id": i, "label": cat.text[i], "weight": 2.5 - k * 0.2, "typicalGainPct": 6 - k} for k, i in enumerate(ids)]}


class FakeClient(trade_api.TradeClient):
    """Answers searches from memory and records what was asked."""

    def __init__(self, entries: list[dict[str, Any]], complexity_limit: int = 100):
        super().__init__("poe2", "Test League", cookie="", limiter=object())  # type: ignore[arg-type]
        self.entries, self.limit, self.asked = entries, complexity_limit, []

    def search(self, query: dict[str, Any], sort: dict[str, str]) -> dict[str, Any]:
        self.searches += 1
        if trade_plan.complexity(query) > self.limit:
            raise trade_api.QueryTooComplex("Query is too complex")
        self.asked.append(query)
        qid = trade_api.encode_query_id(query)
        return {"id": qid, "url": trade_api.search_url(self.realm, self.league, qid), "linkMatchesQuery": True, "total": len(self.entries), "inexact": False, "result": [e["id"] for e in self.entries]}

    def fetch(self, ids: list[str], query_id: str) -> list[dict[str, Any]]:
        return [e for e in self.entries if e["id"] in ids]


def test_links_carry_the_query(_: Path) -> None:
    query = {"status": {"option": "securable"}, "stats": [{"type": "and", "filters": [{"id": FIRE, "value": {"min": 10}}]}]}
    url = trade_api.search_url("poe2", "Conquerors of Wraeclast", trade_api.encode_query_id(query))
    check(" " not in url and trade_api.decode_query_id(url.rsplit("/", 1)[-1]) == query, "a link must decode to its query")
    check(trade_api.decode_query_id("abc") is None, "old style ids are not decodable")


def test_stats_resolve_strictly(_: Path) -> None:
    cat = catalog()
    check(cat.resolve("+44% to Fire Resistance") == cat.resolve("fire resistance") == "explicit.stat_3372524247", "mod text and friendly name must agree")
    check(cat.resolve("total life") == "pseudo.pseudo_total_life", "pseudo alias")
    raises(trade_api.UnknownStat, lambda: cat.resolve("ignite"), "similar")
    missing = [a for a in trade_api.STAT_ALIASES if not cat.resolve(a)]
    check(not missing, f"aliases that do not exist on the site: {missing}")


def test_config_is_validated(tmp: Path) -> None:
    cat = catalog()
    for body, needle in [
        ({"bugdet": "2 div"}, "bugdet"), ({"slots": {"Rign": {}}}, "Rign"), ({"slots": {"Ring": {"league": "x"}}}, "league"),
        ({"listing": "offline"}, "Options"), ({"listedWithin": "2days"}, "Options"), ({"require": [{"stat": "fire resistence"}]}, "fire resistence"),
        ({"require": [{"stat": "life", "minimum": 5}]}, "minimum"), ({"equipment": {"armor": {"min": 1}}}, "armor"), ({"searches": ["safe"]}, "safe"),
        ({"league": "Nope League"}, "Leagues:"), ({"results": -5}, "between"), ({"results": "many"}, "number"), ({"budget": "2 dvi"}, "2 dvi"),
        ({"slots": {"Ring": {"minItemLevel": "high"}}}, "Ring.minItemLevel"), ({"slots": {"Ring": {"baseType": "Topazz Ring"}}}, "Topaz Ring"),
        ({"equipment": {"ar": {"min": "many"}}}, "equipment.ar.min"), ({"require": [{"stat": "life", "min": "x"}]}, "require[0].min"),
        ({"corrupted": "no"}, "true or false"), ({"maxLoss": 500}, "between"), ({"keepSupports": "Short Fuse II"}, "list"),
    ]:
        path = tmp / "c.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        raises(trade_plan.ConfigError, lambda: trade_plan.load_config(path, {}, cat), needle)
    cfg = trade_plan.load_config(ROOT_DIR / "trade_config.example.json", {"budget": "5 div", "require": [trade_plan.parse_require("Ring 1: chaos resistance >= 10")]}, cat)
    r1, r2 = trade_plan.slot_settings(cfg, "Ring 1"), trade_plan.slot_settings(cfg, "Ring 2")
    check(r1["budget"] == "5 div", "the command line overrides the file")
    check(len(r1["require"]) == 2 and len(r2["require"]) == 1, "'Ring' applies to both rings, 'Ring 1' to one")
    check(not trade_plan.slot_settings(cfg, "Belt")["enabled"], "a slot can be switched off")
    check("Belt" not in trade_plan.configured_slots(cfg) and "Boots" in trade_plan.configured_slots(cfg), "configured slots are passed to the scan")


def test_queries_fit_and_match_the_config(_: Path) -> None:
    cat, contribution = catalog(), {"mustReplace": {"fire": 30, "dexterity": 12}}
    cfg = trade_plan.load_config(None, {"listedWithin": "3days", "corrupted": False}, cat)
    cfg["slots"]["Ring"] = {"require": [{"stat": "chaos resistance", "min": 10}], "exclude": ["life"]}
    s = trade_plan.slot_settings(cfg, "Ring 1")
    for kind in ("best", "keep", "custom"):
        plan = trade_plan.build_search(kind, s, ring_query(cat), contribution, cat, 600, None, 95, 100, set())
        q = plan["query"]
        check(trade_plan.complexity(q) <= 100, f"{kind} is too complex: {trade_plan.complexity(q)}")
        must = {f["id"]: f["value"]["min"] for g in q["stats"] if g["type"] == "and" for f in g["filters"]}
        check(must.get(cat.resolve("chaos resistance")) == 10, f"{kind} lost the user's requirement")
        check(any(g["type"] == "not" for g in q["stats"]) or plan["excludeLocally"] == [cat.resolve("life")], f"{kind} lost the exclusion")
        check(q["filters"]["trade_filters"]["filters"] == {"price": {"max": 600}, "indexed": {"option": "3days"}}, f"{kind} trade filters: {q['filters']}")
        check(q["filters"]["misc_filters"]["filters"]["corrupted"]["option"] == "false", "corrupted filter")
        if kind == "keep":
            check(must.get("pseudo.pseudo_total_fire_resistance") == 30, "keep must replace the lost resistance")
        if kind != "custom":
            check(plan["weights"], f"{kind} has no build stats left")
    crowded = {**s, "require": [{"stat": n, "min": 1} for n in ("life", "mana", "spirit", "strength", "dexterity", "intelligence", "fire resistance", "cold resistance", "lightning resistance", "chaos resistance", "flat fire", "fire damage")]}
    raises(trade_plan.ConfigError, lambda: trade_plan.build_search("best", crowded, ring_query(cat), {}, cat, 600, None, 95, 100, set()), "too complex")
    boots = trade_plan.build_search("best", trade_plan.slot_settings(cfg, "Boots"), {**ring_query(cat), "slotName": "Boots", "category": "armour.boots"}, {"modLines": ["30% increased Movement Speed"]}, cat, 600, None, 95, 100, set())
    check("Movement Speed >= 30" in boots["describe"], "boots must keep their movement speed")


def hazard_ring(cat: trade_api.TradeCatalog) -> dict[str, Any]:
    query = ring_query(cat)
    query["topWeights"][0]["hazard"] = "BABY_IGNITE_HAZARD"
    return query


def test_hazardous_mods_are_avoided(_: Path) -> None:
    cat = catalog()
    cfg = trade_plan.load_config(None, {}, cat)

    def ids(kind: str, **over: Any) -> set[str] | None:
        plan = trade_plan.build_search(kind, {**trade_plan.slot_settings(cfg, "Ring 1"), **over}, hazard_ring(cat), {"mustReplace": {"fire": 30}}, cat, 600, None, 95, 100, set())
        return {f["id"] for g in plan["query"]["stats"] for f in g["filters"]} if plan else None

    check(FIRE not in ids("best") and FIRE not in ids("keep"), "a mod that causes a baby ignite must not be searched for")
    check(FIRE in ids("paired"), "the paired search is where that mod is wanted")
    check(FIRE in ids("best", avoidHazards=False) and ids("paired", avoidHazards=False) is None, "avoidHazards can be switched off")
    check(FIRE in ids("best", weights={"flat fire": 2.0}), "an explicit weight in the config wins")
    weakest = ring_query(cat)
    weakest["topWeights"] = [*weakest["topWeights"][1:], {**weakest["topWeights"][0], "typicalGainPct": 0.1, "hazard": "BABY_IGNITE_HAZARD"}]
    plan = trade_plan.build_search("paired", trade_plan.slot_settings(cfg, "Ring 1"), weakest, {}, cat, 600, None, 95, 100, set())
    check(FIRE in {f["id"] for g in plan["query"]["stats"] for f in g["filters"]}, "a paired search without the risky mod repeats the normal one")
    safe = trade_plan.build_search("paired", trade_plan.slot_settings(cfg, "Ring 1"), ring_query(cat), {}, cat, 600, None, 95, 100, set())
    check(safe is None, "no paired search without a hazard")


def test_exclusion_keeps_the_ranking(_: Path) -> None:
    cat = catalog()
    listing = json.loads((FIXTURES / "trade_listing.json").read_text(encoding="utf-8"))
    cfg = trade_plan.load_config(None, {}, cat)
    s = {**trade_plan.slot_settings(cfg, "Ring 1"), "exclude": ["flat fire"], "searches": ["best"]}
    plan = trade_plan.build_search("best", s, ring_query(cat), {}, cat, 600, None, 95, 100, set())
    check(plan["sort"] == {"statgroup.0": "desc"} and len(plan["weights"]) == 4 and not plan["coarse"], "one exclusion must not cost the ranking")
    check("left out after reading" in plan["describe"], "the report must say who applies the exclusion")
    other = {**listing, "id": "listing-2", "item": {**listing["item"], "explicitMods": listing["item"]["explicitMods"][2:]}}
    client = FakeClient([listing, other])
    kept, skipped = trade_plan.read_listings(client, client.search(plan["query"], plan["sort"]), plan, s, set())
    check([e["id"] for e in kept] == ["listing-2"] and skipped == 1, "listings with the excluded stat must be left out")
    many = [{**listing, "id": f"risky-{i}"} for i in range(30)] + [{**other, "id": f"fine-{i}"} for i in range(30)]
    client = FakeClient(many)
    plan = trade_plan.build_search("best", {**s, "exclude": []}, hazard_ring(cat), {}, cat, 600, None, 95, 100, set())
    kept, _ = trade_plan.read_listings(client, client.search(plan["query"], plan["sort"]), plan, {**s, "exclude": []}, {FIRE})
    check(len(kept) == 50 and sum(e["id"].startswith("fine") for e in kept) == 20, "hazardous listings must not use up the reading quota")


def test_search_errors_are_not_empty_results(_: Path) -> None:
    cat = catalog()
    listing = json.loads((FIXTURES / "trade_listing.json").read_text(encoding="utf-8"))
    cfg = trade_plan.load_config(None, {}, cat)
    analysis = {"character": {"level": 95}, "tradeQueries": [ring_query(cat)], "slotContributions": []}
    cands, searches = trade_plan.run_searches(analysis, cfg, FakeClient([listing], complexity_limit=85), cat, {"ratesEx": RATES})
    check(len(cands) == 1 and cands[0]["searchUrl"] == searches[0]["url"], "a simpler query must be tried, and its link reported")
    check(trade_api.decode_query_id(searches[0]["url"].rsplit("/", 1)[-1]) == searches[0]["query"], "reported link must be the query that ran")
    _, searches = trade_plan.run_searches(analysis, cfg, FakeClient([listing], complexity_limit=20), cat, {"ratesEx": RATES})
    check("too complex" in searches[0].get("error", ""), "a refused search must be reported as an error")


def test_requests_are_not_wasted(_: Path) -> None:
    cat = catalog()
    listing = json.loads((FIXTURES / "trade_listing.json").read_text(encoding="utf-8"))
    cfg = trade_plan.load_config(None, {}, cat)
    legacy = [i for i in cat.text if i.startswith("explicit.stat_264262054|")]
    life = cat.resolve("life")

    class Belts(FakeClient):
        def search(self, query: dict[str, Any], sort: dict[str, str]) -> dict[str, Any]:
            res = super().search(query, sort)
            if any(f["id"] in legacy for g in query["stats"] for f in g["filters"]):
                res.update(total=0, result=[])  # only a unique has these
            return res

    belt = {"slotName": "Belt", "category": "accessory.belt", "topWeights": [
        *({"id": i, "label": cat.text[i], "weight": 90.0, "typicalGainPct": 9.0} for i in legacy[:6]), {"id": life, "label": cat.text[life], "weight": 0.2, "typicalGainPct": 1.5}]}
    client = Belts([listing])
    cands, searches = trade_plan.run_searches({"character": {"level": 95}, "tradeQueries": [belt], "slotContributions": []}, {**cfg, "searches": ["best"]}, client, cat, {"ratesEx": RATES})
    check(len(client.asked) == 2 and len(cands) == 1 and searches[0]["total"] == 1, f"mods of a unique must be replaced after one empty search: {len(client.asked)}")

    class Crowded(FakeClient):
        def search(self, query: dict[str, Any], sort: dict[str, str]) -> dict[str, Any]:
            paired = any(f["id"] == FIRE for g in query["stats"] for f in g["filters"])
            self.entries = fiery if paired else resisting
            return super().search(query, sort)

    flat = [m for m in listing["item"]["explicitMods"] if FIRE in m["hash"]]
    rest = [m for m in listing["item"]["explicitMods"] if FIRE not in m["hash"]]
    fiery = [{**listing, "id": f"f{i}", "item": {**listing["item"], "explicitMods": flat}} for i in range(12)]
    resisting = [{**listing, "id": f"r{i}", "item": {**listing["item"], "explicitMods": rest}} for i in range(12)]
    one_ring = {"character": {"level": 95}, "tradeQueries": [hazard_ring(cat)], "slotContributions": []}
    fire_damage = cat.resolve("fire damage")
    for run in ("first", "with what the paired search taught"):
        client = Crowded([])
        trade_plan.run_searches(one_ring, cfg, client, cat, {"ratesEx": RATES})
        check(fire_damage in {f["id"] for g in client.asked[0]["stats"] for f in g["filters"]}, f"{run} run: the paired search must not cost the normal one a stat")
    trade_plan.DEAD_STATS_PATH.unlink()

    rings = [hazard_ring(cat), {**hazard_ring(cat), "slotName": "Ring 2"}]
    analysis = {"character": {"level": 95}, "tradeQueries": rings, "slotContributions": []}
    _, searches = trade_plan.run_searches(analysis, cfg, FakeClient([listing]), cat, {"ratesEx": RATES})
    check([(x["slotName"], x["kind"]) for x in searches] == [("Ring 1", "best"), ("Ring 1", "paired")], f"{[(x['slotName'], x['kind']) for x in searches]}")
    own = trade_plan.load_config(None, {}, cat)
    own["slots"] = {"Ring 2": {"budget": "1 div"}}
    _, searches = trade_plan.run_searches(analysis, own, FakeClient([listing]), cat, {"ratesEx": RATES})
    check({x["slotName"] for x in searches} == {"Ring 1", "Ring 2"}, "a ring slot with its own settings needs its own search")

    client = trade_api.TradeClient("poe2", "Test League", cookie="", limiter=object())  # type: ignore[arg-type]
    urls: list[str] = []
    client._request = lambda kind, url, payload=None: urls.append(url) or {"result": [{"id": i} for i in url.split("/fetch/")[1].split("?")[0].split(",")]}  # type: ignore[method-assign]
    client.fetch(["a", "b"], "q")
    check([e["id"] for e in client.fetch(["b", "c"], "q")] == ["b", "c"] and "/fetch/c?" in urls[1], f"listings already read must not be read again: {urls}")


def test_prices(_: Path) -> None:
    check(trade_api.price_to_ex(2, "divine", RATES) == 600, "divine")
    check(trade_api.price_to_ex(5, "some-new-orb", RATES) is None, "unknown currencies have no price")
    check(trade_api.parse_budget("1.5 div", RATES) == 450 and trade_api.parse_budget("300ex", RATES) == 300, "budgets")
    raises(ValueError, lambda: trade_api.parse_budget("2 dvi", RATES), "2 dvi")
    markets = [{"league": "L", "market_pair": ["a/CurrencyAddModToRare3", "a/CurrencyAddModToRare"], "volume_traded": {"a/CurrencyAddModToRare3": 2, "a/CurrencyAddModToRare": 1500}}]
    check(trade_api.rates_from_markets(markets, "L") == {"exalted": 1.0, "perfect-exalted-orb": 750.0}, "perfect orbs have their own rate")


def test_ranking(_: Path) -> None:
    cat = catalog()
    cfg = trade_plan.load_config(None, {"mode": "dps"}, cat)
    base = {"slotName": "Ring 1", "displayName": "x", "entry": {}, "rawText": "", "priceAmount": 1, "priceCurrency": "divine"}
    cands = [{**base, "id": i, "priceEx": p} for i, p in [("good", 100.0), ("incendiary", 100.0), ("unpriced", None), ("dear", 5000.0), ("broken", 100.0), ("unsafe", 100.0)]]
    rows = [
        {"id": "good", "slotName": "Ring 1", "parsedOk": True, "dPrimaryMetric": 5, "dropInSafe": True},
        {"id": "incendiary", "slotName": "Ring 1", "parsedOk": True, "dPrimaryMetric": 0, "dIncendiaryWithIgniteDPS": 40, "dropInSafe": True},
        {"id": "unpriced", "slotName": "Ring 1", "parsedOk": True, "dPrimaryMetric": 90, "dropInSafe": True},
        {"id": "dear", "slotName": "Ring 1", "parsedOk": True, "dPrimaryMetric": 90, "dropInSafe": True},
        {"id": "broken", "slotName": "Ring 1", "parsedOk": False, "parseError": "?"},
        {"id": "unsafe", "slotName": "Ring 1", "parsedOk": True, "dPrimaryMetric": 20, "breaks": ["[WS1] FireRes 60%"], "dropInSafe": False},
    ]
    out = pob_trade.rank(cands, rows, cfg, {"exPerDiv": 300.0, "ratesEx": RATES})
    check([u["id"] for u in out["upgrades"]] == ["good", "unsafe"], f"ranking: {[u['id'] for u in out['upgrades']]}")
    check((out["stats"]["unpriced"], out["stats"]["overBudget"], out["stats"]["notSimulated"], out["stats"]["notBetter"]) == (1, 1, 1, 1), f"{out['stats']}")


def test_trade_offs_and_report(_: Path) -> None:
    cat = catalog()
    cfg = trade_plan.load_config(None, {}, cat)
    base = {"slotName": "Gloves", "entry": {}, "rawText": "", "priceAmount": 1, "priceCurrency": "divine", "priceEx": 300.0, "searchUrl": "https://s", "searchRank": 1, "modsPreview": ["mod"]}
    cands = [{**base, "id": i, "displayName": i} for i in ("fits", "costly", "bad", "hazard")]
    row = {"slotName": "Gloves", "parsedOk": True, "dropInSafe": True, "breaks": [], "hazards": []}
    rows = [
        {**row, "id": "fits", "dPrimaryMetric": 6, "dTotalEHP": 1, "warnings": ["PoB skips: Strange mod"]},
        {**row, "id": "costly", "dPrimaryMetric": 9.4, "dTotalEHP": -12.2},
        {**row, "id": "bad", "dPrimaryMetric": 1, "dTotalEHP": -30},
        {**row, "id": "hazard", "dPrimaryMetric": 9, "dTotalEHP": 0, "hazards": [{"code": "H"}]},
    ]
    out = pob_trade.rank(cands, rows, cfg, {"exPerDiv": 300.0, "ratesEx": RATES})
    check([r["id"] for r in out["tradeOffs"]] == ["costly"] and [r["id"] for r in out["rejected"]] == ["bad"], "a big gain at a big cost is not 'not better'")
    check([(r["id"], r["safe"]) for r in out["upgrades"]] == [("fits", True), ("hazard", False)], "hazards are not safe")
    same = pob_trade.rank(cands, rows, cfg, {"exPerDiv": 300.0, "ratesEx": RATES}, {"H"})
    check(all(r["safe"] for r in same["upgrades"]), "a hazard the build already has is not the item's fault")
    result = {"rates": {"exPerDiv": 300, "exPerChaos": 20, "source": "fallback (outdated)"}, "stats": {**out["stats"], "goneSinceSearch": 0}, "maxLoss": 10, "picks": out["upgrades"], "upgrades": out["upgrades"], "tradeOffs": out["tradeOffs"], "pairs": [], "searches": []}
    text = "\n".join(pob_trade.render(result, {"primaryMetric": {"name": "DPS"}, "skippedSlots": [{"slotName": "Boots", "reason": "a unique is equipped"}]}))
    fits, rest = text.split("### Stronger")
    check("fits" in fits and "hazard" not in fits.split("### Fits as is")[1], "only safe items may be listed as fitting")
    check("costly" in rest and "Strange mod" in text and "WARNING: live exchange rates" in text and "Not searched: **Boots**" in text, text)


def test_items_pair_with_supports(_: Path) -> None:
    cat, build = catalog(), FIXTURES / "build9.xml"
    cfg = trade_plan.load_config(None, {"pairSupports": True}, cat)
    cfg["keepSupports"] = ["Short Fuse II", "Multishot II", "Nova Projectiles"]
    raw = "Rarity: RARE\nHot Band\nTopaz Ring\nImplicits: 1\n+30% to Lightning Resistance\nAdds 28 to 44 Fire damage to Attacks\n37% increased Fire Damage\n+25 to Dexterity\n+14% to all Elemental Resistances\n+30% to Fire Resistance"
    item = {"id": "r", "slotName": "Ring 1", "rawText": raw}
    weak = {"id": "w", "slotName": "Ring 1", "rawText": raw.replace("Implicits: 1\n+30% to Lightning Resistance\n", "")}
    sims = {r["id"]: r for r in pob_trade.simulate(build, {"profile": "auto"}, [item, weak])}
    sim = sims["r"]
    check(not sim["breaks"] and sims["w"]["breaks"], "only the ring without lightning resistance may break the cap")
    check(any(h["code"] == "BABY_IGNITE_HAZARD" for h in sim["hazards"]), "the ring alone must be flagged")
    eligible = [{**x, **{k: sims[x["id"]][k] for k in ("dPrimaryMetric", "breaks")}, "newHazards": ["BABY_IGNITE_HAZARD"]} for x in (item, weak)]
    analysis = {"primaryMetric": {"skillName": "Oil Grenade"}, "hazardFixes": {"BABY_IGNITE_HAZARD": {"skillName": "Oil Grenade", "supports": [{"name": "Elemental Focus"}]}}}
    swaps = [s for s in pob_trade.find_swaps(build, {"profile": "auto"}, analysis, cfg, set()) if s["fixes"]]
    check([s["from"] for s in swaps] and not {s["from"] for s in swaps} & set(cfg["keepSupports"]), f"keepSupports was ignored: {[s['text'] for s in swaps]}")
    pairs = pob_trade.pair_items(build, {"profile": "auto"}, eligible, swaps, cfg, set())
    check(pairs and pairs[0]["to"] == "Elemental Focus" and pairs[0]["together"] > pairs[0]["swapAlone"] + 5, f"{pairs}")
    check({p["id"] for p in pairs} == {"r"}, "a support cannot repair a missing resistance, so that item must not be paired")
    cfg["keepSupports"] = ["Short Fues"]
    raises(trade_plan.ConfigError, lambda: pob_trade.find_swaps(build, {}, analysis, cfg, set()), "short fues")


def test_scan_flags_hazards_and_skips(_: Path) -> None:
    cfg = trade_plan.load_config(None, {}, catalog())
    cfg["slots"] = {"Weapon 2": {}}
    a = pob_trade.scan_for_trade(FIXTURES / "build9.xml", {"profile": "auto"}, cfg, ["Ring 1", "Weapon"])
    check(a["errors"] == [], f"{a['errors']}")
    flagged = {t["slotName"]: [w["id"] for w in t["topWeights"] if w.get("hazard")] for t in a["tradeQueries"]}
    check(flagged == {"Weapon 1 Swap": [], "Ring 1": [FIRE]}, f"{flagged}")
    check("Elemental Focus" in {x["name"] for x in a["hazardFixes"]["BABY_IGNITE_HAZARD"]["supports"]}, f"{a['hazardFixes']}")
    check({x["slotName"] for x in a["skippedSlots"]} == {"Weapon 1", "Weapon 2"}, f"{a['skippedSlots']}")


def test_item_links(_: Path) -> None:
    cat = catalog()
    listing = json.loads((FIXTURES / "trade_listing.json").read_text(encoding="utf-8"))
    query = trade_api.item_fingerprint(listing, cat)
    values = {f["id"]: f["value"]["min"] for f in query["stats"][0]["filters"]}
    check(query["type"] == listing["item"]["baseType"] and values[FIRE] == 28.0, f"fingerprint: {query}")
    check(trade_plan.complexity(query) <= 100, "fingerprint must work without a login")
    check(trade_api.verify_item_link(FakeClient([listing]), cat, listing)["state"] == "exact", "exact")
    check(trade_api.verify_item_link(FakeClient([]), cat, listing)["state"] == "gone", "a sold item must not get a link")


def test_rate_limiter(tmp: Path) -> None:
    now = time.time()
    lim = trade_api.RateLimiter(tmp / "r.json")
    lim.calls["search"] = [now]
    lim.observe("search", {"X-Rate-Limit-Rules": "Ip", "X-Rate-Limit-Ip": "5:10:60,15:60:300,30:300:1800,300:21600:3600", "X-Rate-Limit-Ip-State": "1:10:0,1:60:0,3:300:0,47:21600:0"})
    check(len(lim.calls["search"]) == 47 and lim.required_wait("search", time.time()) == 0, "old hits must not block new searches")
    lim.calls["search"] = [now - 1] * 4
    check(8 < lim.required_wait("search", now) < 11, "the short window must hold")
    lim.calls = {"search": [now - 200 + 8 * i for i in range(10)], "fetch": [now - 100 + 4 * i for i in range(20)]}
    check(95 < lim.required_wait("fetch", now) < 105 and lim.required_wait("search", now) > 95, "searches and fetches share our own limit")
    lim.calls = {"search": [now - 1] * 4, "fetch": []}
    lim._save()
    check(len(trade_api.RateLimiter(tmp / "r.json").calls["search"]) == 4, "limits must survive a restart")
    lim.block(600)
    raises(trade_api.RateBudgetExceeded, lambda: trade_api.RateLimiter(tmp / "r.json").acquire("search"), "10 minutes")
    lim.blocked_until = 0
    lim.calls["search"] = [now - 1] * 299
    raises(trade_api.RateBudgetExceeded, lambda: lim.acquire("search"), "minutes")


def test_build_sources(tmp: Path) -> None:
    for link, raw in [
        ("https://poe.ninja/poe2/pob/2fb89", "https://poe.ninja/poe2/pob/raw/2fb89"), ("https://pobb.in/abc-1", "https://pobb.in/pob/abc-1"),
        ("https://pobb.in/pob/abc", "https://pobb.in/pob/abc"), ("https://maxroll.gg/poe2/pob/xy", "https://maxroll.gg/poe2/api/pob/xy"),
    ]:
        check(pob_common.extract_remote_pob_url(link) == raw, f"{link} -> {pob_common.extract_remote_pob_url(link)}")
    raises(pob_common.BuildImportError, lambda: pob_common.read_build_xml("https://poe.ninja/poe2/builds/l/character/a/b"), "Path of Building")
    raises(pob_common.BuildImportError, lambda: pob_common.read_build_xml("hello"), "PoB code")


def test_guides(tmp: Path) -> None:
    lib = tmp / "lib"
    links = tmp / "links.txt"
    links.write_text(f"# my list\n{FIXTURES / 'build8.xml'} | Second\n\n{FIXTURES / 'ref_2fb89.xml'} | First\nbroken\n", encoding="utf-8")
    base = [sys.executable, "-B", str(ROOT_DIR / "pob_guides.py"), "--dir", str(lib)]
    add = subprocess.run([*base, "add", "--from-file", str(links)], capture_output=True, text=True, check=False)
    check(add.returncode == 1 and add.stdout.count("Added g") == 2 and "NOT ADDED broken" in add.stderr, f"{add.stdout}{add.stderr}")
    again = subprocess.run([*base, "add", str(FIXTURES / "build8.xml")], capture_output=True, text=True, check=False)
    check("already in the library" in again.stderr, "duplicates must not count twice")
    cmp = subprocess.run([*base, "compare", str(FIXTURES / "build9.xml"), "--simulate", "--json", "--out", str(tmp / "r.md")], capture_output=True, text=True, check=False)
    check(cmp.returncode == 0, cmp.stderr)
    data = json.loads(cmp.stdout)
    uniques = {r["name"]: r for r in data["adoption"]["unique"]}
    check(uniques["Belt: Mageblood"]["count"] == 1 and uniques["Weapon: Redemption"]["mine"], f"{uniques}")
    sims = {s["name"]: s["result"]["dPrimaryMetric"] for s in data["simulated"] if not s["result"].get("errors")}
    check(any("Elemental Focus" in n and v > 10 for n, v in sims.items()), f"{sims}")


def test_export_and_whatif_strictness(tmp: Path) -> None:
    prof = pob_guides.run_pob_sim({"command": "profile", "xmlPath": str(FIXTURES / "ref_2fb89.xml"), "options": {}})
    check(prof["initMeta"]["exportCheck"]["different"] == 0 and len(prof["initMeta"]["restoredQuests"]) == 16, f"{prof['initMeta']}")
    spec = tmp / "s.json"
    scenarios = {
        "gem": {"setGems": [{"skillName": "Oil Grenade", "addSupport": {"name": "Fierry Doom"}}]},
        "skill": {"setGems": [{"skillName": "Oil Granade", "removeSupport": "Wildfire"}]},
        "anoint": {"setAnoint": [{"slotName": "Amulet", "notable": "No Such Node"}]},
        "node": {"setTree": {"add": [{"id": 1, "allocMode": 0}]}},
        "sixth": {"setGems": [{"skillName": "Oil Grenade", "addSupport": {"name": "Zerphi's Infamy"}}]},
        "mod": {"replaceItems": [{"slotName": "Ring 1", "rawText": "Rarity: RARE\nA\nRuby Ring\n+50 to maximum Life\n77% increased Nonsense"}]},
    }
    spec.write_text(json.dumps([{"name": n, "mutations": m} for n, m in scenarios.items()]), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-B", str(ROOT_DIR / "pob_sim.py"), "whatif", str(FIXTURES / "build9.xml"), "--spec", str(spec), "--json"], capture_output=True, text=True, check=False)
    check(proc.returncode == 1, "a scenario that was not applied must fail the command")
    rows = {s["name"]: s for s in json.loads(proc.stdout)["scenarios"]}
    for name in ("gem", "skill", "anoint", "node"):
        check(bool(rows[name].get("errors")), f"{name} was accepted silently")
    for name in ("sixth", "mod"):
        check(not rows[name].get("errors") and bool(rows[name].get("warnings")), f"{name} needs a warning: {rows[name].get('warnings')}")


TESTS = [v for k, v in list(globals().items()) if k.startswith("test_")]


def run_one(test: Any) -> str | None:
    start = time.time()
    try:
        with tempfile.TemporaryDirectory(prefix="pob2verify_") as tmp:
            test(Path(tmp))
    except Exception:
        return f"{test.__name__} FAILED\n{traceback.format_exc()}"
    print(f"  PASS {test.__name__} ({time.time() - start:.1f}s)")
    return None


def main() -> int:
    wanted = sys.argv[1:]
    tests = [t for t in TESTS if not wanted or any(w in t.__name__ for w in wanted)]
    shared = tempfile.TemporaryDirectory()  # never write to the cache that real searches use
    trade_plan.DEAD_STATS_PATH = Path(shared.name) / "dead.json"
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        failures = [f for f in pool.map(run_one, tests) if f]
    for failure in failures:
        print("\n" + failure)
    print(f"\n{len(tests) - len(failures)}/{len(tests)} trade and library tests passed")
    return 1 if failures or not tests else 0


if __name__ == "__main__":
    sys.exit(main())
