#!/usr/bin/env python3
"""Offline checks of the trade search, the build library and strict what-if. Never contacts the trade site."""

from __future__ import annotations

import concurrent.futures
import gzip
import json
import random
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
import trade_craft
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
        s = {**trade_plan.slot_settings(cfg, "Ring 1"), **over}
        plan = trade_plan.build_search(kind, s, hazard_ring(cat), {"mustReplace": {"fire": 30}}, cat, 600, None, 95, 100, set())
        return {f["id"] for g in plan["query"]["stats"] for f in g["filters"]} if plan else None

    check(FIRE not in ids("best") and FIRE not in ids("keep"), "a mod that causes a baby ignite must not be searched for")
    check(FIRE in ids("best", avoidHazards=False), "avoidHazards can be switched off")
    check(FIRE in ids("best", weights={"flat fire": 2.0}), "an explicit weight in the config wins")

    def ladder(kind: str, query: dict[str, Any], **over: Any) -> list[dict[str, Any]]:
        a = {"character": {"level": 95}, "tradeQueries": [query], "slotContributions": []}
        return trade_plan.run_searches(a, {**cfg, "searches": [kind], **over}, FakeClient([]), cat, {"ratesEx": RATES}, dry_run=True)[1]

    def groups(search: dict[str, Any], kind: str) -> set[str]:
        return {f["id"] for g in search["query"]["stats"] if g["type"] == kind for f in g["filters"]}

    check(all(FIRE not in groups(x, "count") for x in ladder("ladder", hazard_ring(cat))), "the ladder must avoid it too")
    check(FIRE in groups(ladder("paired", hazard_ring(cat))[0], "and"), "the paired search is where that mod is wanted")
    check(ladder("paired", ring_query(cat)) == [] and ladder("paired", hazard_ring(cat), avoidHazards=False) == [], "no paired search without a hazard")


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
    cfg = {**trade_plan.load_config(None, {}, cat), "searches": ["best"]}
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

    rings = [hazard_ring(cat), {**hazard_ring(cat), "slotName": "Ring 2"}]
    analysis = {"character": {"level": 95}, "tradeQueries": rings, "slotContributions": []}
    _, searches = trade_plan.run_searches(analysis, {**cfg, "searches": ["best"]}, FakeClient([listing]), cat, {"ratesEx": RATES})
    check([(x["slotName"], x["kind"]) for x in searches] == [("Ring 1", "best")], f"{[(x['slotName'], x['kind']) for x in searches]}")
    own = trade_plan.load_config(None, {}, cat)
    own.update(slots={"Ring 2": {"budget": "1 div"}}, searches=["best"])
    _, searches = trade_plan.run_searches(analysis, own, FakeClient([listing]), cat, {"ratesEx": RATES})
    check({x["slotName"] for x in searches} == {"Ring 1", "Ring 2"}, "a ring slot with its own settings needs its own search")

    client = trade_api.TradeClient("poe2", "Test League", cookie="", limiter=object())  # type: ignore[arg-type]
    urls: list[str] = []
    client._request = lambda kind, url, payload=None: urls.append(url) or {"result": [{"id": i} for i in url.split("/fetch/")[1].split("?")[0].split(",")]}  # type: ignore[method-assign]
    client.fetch(["a", "b"], "q")
    check([e["id"] for e in client.fetch(["b", "c"], "q")] == ["b", "c"] and "/fetch/c?" in urls[1], f"listings already read must not be read again: {urls}")


class Market(FakeClient):
    """Gloves that answer the queries the way the site does: requirements, counted stats with minimums, sorting, 50 names per search."""

    def __init__(self, items: list[dict[str, float]]):
        super().__init__([])
        self.items = {f"g{i}": stats for i, stats in enumerate(items)}
        self.requests = 0

    def search(self, query: dict[str, Any], sort: dict[str, str]) -> dict[str, Any]:
        self.requests += 1
        if trade_plan.complexity(query) > self.limit:
            raise trade_api.QueryTooComplex("Query is too complex")

        def has(stats: dict[str, float], f: dict[str, Any]) -> bool:
            return f["id"] in stats and stats[f["id"]] >= (f.get("value") or {}).get("min", 0)

        hits = [i for i, st in self.items.items() if all(
            sum(has(st, f) for f in g["filters"]) >= (len(g["filters"]) if g["type"] == "and" else g["value"]["min"]) for g in query["stats"])]
        key = next(iter(sort)).replace("stat.", "")
        hits.sort(key=lambda i: -self.items[i].get(key, 0))
        qid = trade_api.encode_query_id(query)
        return {"id": qid, "url": trade_api.search_url(self.realm, self.league, qid), "linkMatchesQuery": True, "total": len(hits), "inexact": False, "result": hits[:50]}

    def fetch(self, ids: list[str], query_id: str) -> list[dict[str, Any]]:
        new = [i for i in ids if i not in self.listings]
        self.requests += (len(new) + 9) // 10
        for i in new:
            mods = [{"description": "x", "hash": f"stat.{sid}"} for sid in self.items[i]]
            self.listings[i] = {"id": i, "item": {"baseType": "Mitts", "rarity": "Rare", "explicitMods": mods}, "listing": {"price": {"amount": 1, "currency": "divine"}}}
        return [self.listings[i] for i in ids]


def test_ladder_finds_the_best(_: Path) -> None:
    cat = catalog()
    cfg = {**trade_plan.load_config(None, {"mode": "dps"}, cat), "searches": ["ladder"]}
    names = ["ignite magnitude", "Damaging Ailments deal damage #% faster", "#% increased Magnitude of Ailments you inflict", "#% increased Projectile Damage", "Adds # to # Physical Damage to Attacks", "#% increased Curse Magnitudes", "life"]
    ids = [cat.resolve(n) for n in names]
    typical = dict(zip(ids, (35.0, 14.0, 21.0, 26.0, 14.0, 22.0, 83.0)))
    gains = dict(zip(ids, (8.5, 5.5, 5.1, 4.5, 3.3, 9.0, 1.5)))
    dex = trade_plan.KEEP_STATS["dexterity"]
    unsold = cat.resolve("#% increased Curse Magnitudes")  # the best one on paper, but nobody sells it
    rnd = random.Random(7)
    items = []
    for _i in range(6000):
        st = {i: round(typical[i] * rnd.uniform(0.3, 1.25), 1) for i in ids if i != unsold and rnd.random() < 0.22}
        if rnd.random() < 0.5:
            st[dex] = 30.0
        items.append(st)
    query = {"slotName": "Gloves", "category": "armour.gloves", "topWeights": [
        {"id": i, "label": cat.text[i], "weight": gains[i] * 10 / typical[i], "typicalGainPct": gains[i], "damagePct": gains[i], "ehpPct": 0.0} for i in sorted(ids, key=lambda i: -gains[i])]}
    analysis = {"character": {"level": 95}, "tradeQueries": [query], "slotContributions": [{"slotName": "Gloves", "mustReplace": {"dexterity": 27}}]}
    market = Market(items)
    cands, searches = trade_plan.run_searches(analysis, cfg, market, cat, {"ratesEx": RATES})

    def value(name: str) -> float:
        return sum(gains[i] * v / typical[i] for i, v in market.items[name].items() if i in gains)

    wearable = sorted((i for i, st in market.items.items() if dex in st), key=value, reverse=True)
    read = {c["id"] for c in cands}
    check(wearable[0] in read and len(read & set(wearable[:10])) >= 6, f"best read: {wearable[0] in read}, of the top ten: {len(read & set(wearable[:10]))}")
    check(all(dex in market.items[i] for i in read) and len(read) <= 120, f"only items that keep the build intact: {len(read)}")
    first = market.requests
    check(first <= 30, f"too many requests: {first}")
    counted = [{f["id"] for g in x["query"]["stats"] if g["type"] == "count" for f in g["filters"]} for x in searches]
    check(unsold in counted[0] and not any(unsold in c for c in counted[1:]), "a stat nobody sells must give up its place")
    again = Market(items)
    trade_plan.run_searches(analysis, cfg, again, cat, {"ratesEx": RATES})
    check(again.requests < first, f"the next run starts where this one ended: {again.requests} vs {first}")
    trade_plan.DEAD_STATS_PATH.unlink(missing_ok=True)

    same = [{ids[0]: 35.0, ids[1]: 14.0, dex: 30.0}] * 300  # nothing tells these apart
    crowd = Market(same)
    cands, searches = trade_plan.run_searches(analysis, cfg, crowd, cat, {"ratesEx": RATES})
    check(cands and any(x.get("whole") is False for x in searches), "a crowd that no demand can split is read in part, and the report says so")
    trade_plan.DEAD_STATS_PATH.unlink(missing_ok=True)


def test_shipped_example_config_works(_: Path) -> None:
    cat = catalog()
    cfg = trade_plan.load_config(Path(pob_common.ROOT_DIR) / "trade_config.example.json", {}, cat)
    gloves = {**ring_query(cat), "slotName": "Gloves", "category": "armour.gloves"}
    a = {"character": {"level": 95}, "tradeQueries": [gloves], "slotContributions": [{"slotName": "Gloves", "mustReplace": {"dexterity": 27, "cold": 8}}]}
    _, searches = trade_plan.run_searches(a, cfg, FakeClient([]), cat, {"ratesEx": RATES}, dry_run=True)
    check({x["kind"] for x in searches} >= {"ladder", "craft"} and all(trade_plan.complexity(x["query"]) <= 100 for x in searches), f"{[x['kind'] for x in searches]}")
    wanted = {cat.resolve("projectile levels"), cat.resolve("ignite magnitude")}
    check(all(any({f["id"] for f in g["filters"]} == wanted for g in x["query"]["stats"]) for x in searches), "the config's own requirement must be in every query")
    texts = [json.dumps(x["query"], sort_keys=True) for x in searches]
    check(len(texts) == len(set(texts)), "the same query must not be sent twice")


def test_open_modifiers(_: Path) -> None:
    def item(*tiers: str, **over: Any) -> dict[str, Any]:
        mods = [{"description": "x", "hash": f"stat.explicit.stat_{n}", "mods": [{"name": f"m{n}", "tier": t}]} for n, t in enumerate(tiers)]
        return {"item": {"rarity": "Rare", "baseType": "Vaal Mitts", "explicitMods": mods, **over}}

    check(trade_craft.open_affixes(item("P1", "P2", "S1")) == {"Prefix": 1, "Suffix": 2}, "open places")
    check(trade_craft.open_affixes(item("P1", "P2", "P3", "S1", "S2", "S3")) == {}, "a full item")
    check(trade_craft.open_affixes(item("P1", corrupted=True)) == {} and trade_craft.open_affixes(item("P1", mirrored=True)) == {}, "nothing can be added to these")
    check(trade_craft.open_affixes(item("P1", "S1", baseType="Ruby")) == {"Prefix": 1, "Suffix": 1}, "jewels have two of each")
    hybrid = item("P1", "S1")
    hybrid["item"]["explicitMods"].append({"description": "y", "hash": "stat.explicit.stat_9", "mods": [{"name": "m0", "tier": "P1"}]})
    check(trade_craft.open_affixes(hybrid) == {"Prefix": 2, "Suffix": 2}, "two lines of one modifier use one place")
    unknown = item("P1")
    unknown["item"]["explicitMods"].append("Unrevealed")
    check(trade_craft.open_affixes(unknown) == {}, "an unknown modifier must not count as room")


def test_crafting_outlook(_: Path) -> None:
    build, w = FIXTURES / "build9.xml", pob_trade.RANK_WEIGHTS["balanced"]
    raw = "Rarity: RARE\nHot Hands\nDestroyer Mitts\nItem Level: 81\nQuality: 20\nSockets: S S\nImplicits: 0\n39% increased Ignite Magnitude\n+100 to maximum Life\n+36 to Dexterity"
    mods = [("3791899485", "Hot", "P1"), ("3299347043", "Fit", "P2"), ("3261801346", "of X", "S1")]
    entry = {"item": {"rarity": "Rare", "baseType": "Destroyer Mitts", "sockets": [{}, {}], "explicitMods": [{"description": "x", "hash": f"stat.explicit.stat_{h}", "mods": [{"name": n, "tier": t}]} for h, n, t in mods]}}
    row = {"id": "hands", "slotName": "Gloves", "rawText": raw, "ilvl": 81, "entry": entry}
    sim = pob_trade.simulate(build, {"profile": "auto"}, [row])[0]
    check(sim["breaks"] and all("ColdRes" in b for b in sim["breaks"]), f"the test item lacks cold resistance only: {sim['breaks']}")
    row.update(gain=5.0, newHazards=[], safe=False, breaks=sim["breaks"])
    cursed = {**row, "id": "corrupted", "entry": {"item": {**entry["item"], "corrupted": True}}}
    fixed = trade_craft.repair_with_runes(build, {"profile": "auto"}, [row, cursed], w)
    check([f["id"] for f in fixed] == ["hands"], f"{[f['id'] for f in fixed]}")
    check(fixed[0]["runeSwap"].endswith("-> Perfect Glacial Rune") and ";" not in fixed[0]["runeSwap"] and fixed[0]["breaks"] == [], f"one cold rune is enough: {fixed[0]['runeSwap']}")
    check(trade_craft.outlook(build, {"profile": "auto"}, [row], w, set(), {}) == [], "an item that breaks the build is not a base for crafting")
    out = trade_craft.outlook(build, {"profile": "auto"}, fixed, w, set(), {"greater-exalted-orb": 4.5})
    check(len(out) == 1 and out[0]["open"] == {"Prefix": 1, "Suffix": 2} and 0 < out[0]["useful"] < out[0]["possible"], f"{out}")
    texts = [b["text"] for b in out[0]["best"]]
    check(not any("to maximum Life" in t or "to Dexterity" in t for t in texts), f"a modifier the item already has cannot come again: {texts}")
    check(any("Fire damage to Attacks" in t for t in out[0]["harmful"]), "flat fire is a risk of this craft and has to be named")
    check(all(b["dPrimaryMetric"] > fixed[0]["dPrimaryMetric"] or b["dTotalEHP"] > fixed[0]["dTotalEHP"] for b in out[0]["best"]), "useful means better than now")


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
    eligible = [{**x, **{k: sims[x["id"]][k] for k in ("dPrimaryMetric", "dTotalEHP", "breaks")}, "newHazards": ["BABY_IGNITE_HAZARD"]} for x in (item, weak)]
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


def test_slots_are_checked_before_the_next_search(_: Path) -> None:
    cat = catalog()
    listing = json.loads((FIXTURES / "trade_listing.json").read_text(encoding="utf-8"))
    cfg = {**trade_plan.load_config(None, {}, cat), "searches": ["best"], "slots": {"Ring 2": {"budget": "1 div"}}}
    rings = [hazard_ring(cat), {**hazard_ring(cat), "slotName": "Ring 2"}]
    log: list[str] = []

    class Paused(FakeClient):
        def search(self, query: dict[str, Any], sort: dict[str, str]) -> dict[str, Any]:
            log.append("search")
            if len(log) > 2:
                raise trade_api.RateBudgetExceeded("The trade site asks to wait 10 minutes")
            return super().search(query, sort)

    trade_plan.run_searches({"character": {"level": 95}, "tradeQueries": rings, "slotContributions": []}, cfg, Paused([listing]), cat, {"ratesEx": RATES}, False, lambda found: log.append(found[0]["slotName"]))
    check(log == ["search", "Ring 1", "search"], f"{log}")
    known = {"a": {"state": "exact"}}
    check(pob_trade.verify_links(None, cat, [{"id": "a"}, {"id": "b"}], 1, "securable", known) == known, "an item confirmed earlier must not be searched again")  # type: ignore[arg-type]


def test_pair_shortlist(_: Path) -> None:
    def row(i: str, slot: str, damage: float, ehp: float) -> dict[str, Any]:
        return {"id": i, "slotName": slot, "rawText": i, "dPrimaryMetric": damage, "dTotalEHP": ehp, "breaks": [], "newHazards": ["H"]}

    items = [row(f"frail{i}", "Gloves", 30 - i, -20) for i in range(9)] + [row(f"glove{i}", "Gloves", 15 - i, -5) for i in range(9)] + [row("ring", "Ring 1", 1, 0)]
    swap = {"mutations": {}, "fixes": "H", "result": {"dPrimaryMetric": 0}, "text": "", "from": "", "to": "", "about": None}
    tried: list[str] = []
    original = pob_trade._whatif
    pob_trade._whatif = lambda path, options, scenarios: tried.extend(s["item"]["id"] for s in scenarios) or []
    try:
        pob_trade.pair_items(Path("x"), {}, items, [swap], trade_plan.load_config(None, {}, catalog()), set())
    finally:
        pob_trade._whatif = original
    check("ring" in tried and len(tried) == 8 and not any(i.startswith("frail") for i in tried), f"{tried}")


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
    lim.calls = {"search": [now - 500 + 20 * i for i in range(20)], "fetch": []}
    check(95 < lim.required_wait("search", now) < 105 and lim.required_wait("fetch", now) == 0, "20 searches in 10 minutes are the most we send")
    lim.block(600)
    check(590 < trade_api.RateLimiter(tmp / "r.json").required_wait("search", time.time()) < lim.max_wait_s, "the usual pause is waited out, also by a later run")
    lim.block(900)
    raises(trade_api.RateBudgetExceeded, lambda: trade_api.RateLimiter(tmp / "r.json").acquire("search"), "15 minutes")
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
    # The ladder test checks what one run leaves in DEAD_STATS_PATH for the next: other tests write there too
    alone = [t for t in tests if t is test_ladder_finds_the_best]
    failures = [f for f in map(run_one, alone) if f]
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        failures += [f for f in pool.map(run_one, [t for t in tests if t not in alone]) if f]
    for failure in failures:
        print("\n" + failure)
    print(f"\n{len(tests) - len(failures)}/{len(tests)} trade and library tests passed")
    return 1 if failures or not tests else 0


if __name__ == "__main__":
    sys.exit(main())
