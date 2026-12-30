"""Turns a build analysis plus a search config into trade queries, runs them and collects the listed items."""

from __future__ import annotations

import copy
import json
import math
import re
import time
from pathlib import Path
from typing import Any

import trade_api
from pob_common import CACHE_DIR

DEFAULTS: dict[str, Any] = {
    "league": "Conquerors of Wraeclast",
    "realm": "poe2",
    "mode": "balanced",  # dps | balanced | tank: how damage and EHP are weighed, in the queries and in the ranking
    "listing": "securable",  # securable = instant buyout, online, available, any
    "budget": "2 div",
    "minPrice": None,
    "listedWithin": None,  # 1hour 3hours 12hours 1day 3days 1week 2weeks 1month 2months
    "maxRequiredLevel": None,  # default: the character's level
    "minItemLevel": None,
    "rarity": "nonunique",
    "corrupted": None,  # true / false / null = both
    "baseType": None,
    "category": None,
    "equipment": {},  # site filters such as {"ar": {"min": 200}, "rune_sockets": {"min": 2}}
    "require": [],  # [{"stat": "fire resistance", "min": 30}]
    "anyOf": None,  # {"min": 2, "stats": [...]}
    "exclude": [],  # stats the item must not have
    "weights": {},  # {"stat": weight} overrides or adds to the build's own weights; 0 removes a stat
    "searches": ["ladder", "craft", "paired"],  # see SEARCH_KINDS
    "keepRequirements": True,
    "results": 20,  # listings read per search (steps of 10); a ladder step reads up to twice as many, at most 50
    "maxLoss": 10,  # percent of damage or EHP an upgrade may cost; bigger trades are listed apart (ignored in dps mode)
    "avoidHazards": True,  # do not search for mods that would create a hazard such as a baby ignite
    "pairSupports": True,  # also test the best items together with support gem swaps
    "keepSupports": [],  # supports a swap must never remove
    "craftIdeas": True,  # also show what one more modifier could do for items that have room for it
    "verifyTop": 10,  # recommended items whose own link is checked on the site
    "slots": {},
}
GLOBAL_ONLY = {"league", "realm", "mode", "verifyTop", "slots", "maxLoss", "pairSupports", "keepSupports", "craftIdeas"}
SLOT_KEYS = (set(DEFAULTS) - GLOBAL_ONLY) | {"enabled"}
SLOT_NAMES = [
    "Weapon 1", "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap", "Helmet", "Body Armour", "Gloves", "Boots",
    "Amulet", "Ring 1", "Ring 2", "Ring 3", "Belt",
]
SLOT_GROUPS = {"ring": "Ring", "weapon": "Weapon", "jewel": "Jewel"}
# Ladder searches ask for items that fit the build and tighten the demands until the whole answer can be read:
#   ladder = strong now; craft = good, uncorrupted and with an open modifier; paired = has a mod that needs a support swap
# Ranked searches read the top of one list: best = highest build value; keep = also replaces what the current item gives
# custom = only the config's own requirements, cheapest first
SEARCH_KINDS = ("ladder", "craft", "paired", "best", "keep", "custom")
LADDER_KINDS = ("ladder", "craft", "paired")
DEAD_STATS_PATH = CACHE_DIR / "trade_dead_stats.json"


class ConfigError(ValueError):
    pass


def canonical_slot(name: str) -> str:
    low = " ".join(str(name).lower().split())
    for slot in SLOT_NAMES:
        if slot.lower() == low:
            return slot
    if low in SLOT_GROUPS:
        return SLOT_GROUPS[low]
    if re.fullmatch(r"jewel \d+", low):
        return low.capitalize()
    raise ConfigError(f"Unknown slot '{name}'. Use one of: {', '.join(SLOT_NAMES)}, Ring, Weapon, Jewel, Jewel <socket id>")


def parse_require(text: str) -> tuple[str | None, dict[str, Any]]:
    """'Boots: movement speed >= 30' -> ('Boots', filter). Without a slot the filter applies to every slot."""
    slot, rest = None, text
    if ":" in text:
        slot, rest = text.split(":", 1)
        slot = canonical_slot(slot)
    m = re.fullmatch(r"\s*(.+?)\s*(?:(>=|<=|=)\s*(-?\d+(?:\.\d+)?))?\s*", rest)
    if not m:
        raise ConfigError(f"Cannot read the requirement '{text}'; write it like 'Boots: movement speed >= 30'")
    out: dict[str, Any] = {"stat": m.group(1)}
    if m.group(2):
        value = float(m.group(3))
        if m.group(2) in (">=", "="):
            out["min"] = value
        if m.group(2) in ("<=", "="):
            out["max"] = value
    return slot, out


def _number(value: Any, where: str, low: float | None = None, high: float | None = None, whole: bool = False) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (whole and int(value) != value):
        raise ConfigError(f"{where} must be a {'whole ' if whole else ''}number, not {json.dumps(value)}")
    if (low is not None and value < low) or (high is not None and value > high):
        raise ConfigError(f"{where} must be between {low:g} and {high:g}, not {value:g}")


def _stat_entry(entry: Any, catalog: trade_api.TradeCatalog, where: str) -> dict[str, Any]:
    if isinstance(entry, str):
        entry = {"stat": entry}
    if not isinstance(entry, dict) or not entry.get("stat"):
        raise ConfigError(f"{where}: each stat needs a name, e.g. {{\"stat\": \"fire resistance\", \"min\": 30}}")
    unknown = set(entry) - {"stat", "min", "max", "source"}
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")
    try:
        sid = catalog.resolve(str(entry["stat"]), entry.get("source") or "explicit")
    except trade_api.UnknownStat as exc:
        raise ConfigError(f"{where}: {exc}") from exc
    for key in ("min", "max"):
        _number(entry.get(key), f"{where}.{key}")
    out: dict[str, Any] = {"id": sid}
    value = {k: entry[k] for k in ("min", "max") if entry.get(k) is not None}
    if value:
        out["value"] = value
    return out


def load_config(path: Path | None, overrides: dict[str, Any], catalog: trade_api.TradeCatalog) -> dict[str, Any]:
    """Merge defaults, the config file and command line overrides, and reject anything the site would ignore."""
    raw: dict[str, Any] = {}
    if path:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError(f"Cannot read {path}: {exc}") from exc
    raw = {k: v for k, v in raw.items() if not k.startswith("_")}
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ConfigError(f"Unknown setting(s): {', '.join(sorted(unknown))}. Known: {', '.join(DEFAULTS)}")
    cfg = copy.deepcopy(DEFAULTS)
    cfg.update(copy.deepcopy(raw))
    slots: dict[str, dict[str, Any]] = {}
    for name, body in (raw.get("slots") or {}).items():
        body = {k: v for k, v in (body or {}).items() if not k.startswith("_")}
        bad = set(body) - SLOT_KEYS
        if bad:
            raise ConfigError(f"slots.{name}: unknown setting(s) {', '.join(sorted(bad))}. Known: {', '.join(sorted(SLOT_KEYS))}")
        slots[canonical_slot(name)] = copy.deepcopy(body)
    cfg["slots"] = slots
    for key, value in overrides.items():
        if key == "require":
            for slot, entry in value:
                target = cfg if slot is None else slots.setdefault(slot, {})
                target["require"] = [*(target.get("require") or []), entry]
        elif value is not None:
            cfg[key] = value
            if key in SLOT_KEYS:
                for body in slots.values():
                    body.pop(key, None)

    if catalog.leagues and (cfg["realm"], cfg["league"]) not in catalog.leagues:
        names = ", ".join(name for realm, name in catalog.leagues if realm == cfg["realm"]) or "none for this realm"
        raise ConfigError(f"Unknown league '{cfg['league']}' for realm '{cfg['realm']}'. Leagues: {names}")
    _number(cfg["verifyTop"], "verifyTop", 0, 20, whole=True)
    _number(cfg["maxLoss"], "maxLoss", 0, 100)
    if not isinstance(cfg["keepSupports"], list) or not all(isinstance(x, str) for x in cfg["keepSupports"]):
        raise ConfigError("keepSupports must be a list of support names")
    for key in ("pairSupports", "craftIdeas"):
        if not isinstance(cfg[key], bool):
            raise ConfigError(f"{key} must be true or false")
    if cfg["mode"] not in ("dps", "balanced", "tank"):
        raise ConfigError("mode must be dps, balanced or tank")
    for where, body in [("config", cfg), *((f"slots.{n}", b) for n, b in slots.items())]:
        _validate(where, body, catalog)
    return cfg


def _validate(where: str, body: dict[str, Any], catalog: trade_api.TradeCatalog) -> None:
    def check(key: str, group: str, field: str) -> None:
        options = catalog.filters.get(group, {}).get(field) or []
        if body.get(key) is not None and body[key] not in options:
            raise ConfigError(f"{where}.{key}: '{body[key]}' is not offered by the trade site. Options: {', '.join(str(o) for o in options if o)}")

    check("listing", "status_filters", "status")
    check("listedWithin", "trade_filters", "indexed")
    check("rarity", "type_filters", "rarity")
    check("category", "type_filters", "category")
    for key in ("corrupted", "enabled", "keepRequirements", "avoidHazards"):
        if body.get(key) is not None and not isinstance(body[key], bool):
            raise ConfigError(f"{where}.{key} must be true or false")
    _number(body.get("results"), f"{where}.results", 10, 100, whole=True)
    _number(body.get("minItemLevel"), f"{where}.minItemLevel", 1, 100, whole=True)
    _number(body.get("maxRequiredLevel"), f"{where}.maxRequiredLevel", 1, 100, whole=True)
    for key in ("budget", "minPrice"):
        if body.get(key) is not None:
            try:
                trade_api.parse_budget(body[key], dict.fromkeys(trade_api.CURRENCY_METADATA.values(), 1.0))
            except ValueError as exc:
                raise ConfigError(f"{where}.{key}: {exc}") from exc
    if body.get("baseType") and catalog.bases and body["baseType"] not in catalog.bases:
        words = str(body["baseType"]).lower().split()
        near = sorted(b for b in catalog.bases if any(w[:4] in b.lower() for w in words[:1]))[:6]
        raise ConfigError(f"{where}.baseType: no base called '{body['baseType']}'. Similar: {', '.join(near) or 'none'}")
    for field, limits in (body.get("equipment") or {}).items():
        if field not in catalog.filters.get("equipment_filters", {}):
            raise ConfigError(f"{where}.equipment: unknown filter '{field}'. Known: {', '.join(catalog.filters.get('equipment_filters', {}))}")
        if not isinstance(limits, dict) or not limits or set(limits) - {"min", "max"}:
            raise ConfigError(f"{where}.equipment.{field} needs a min and/or max")
        for key, value in limits.items():
            _number(value, f"{where}.equipment.{field}.{key}")
    for key in ("require", "exclude"):
        for i, entry in enumerate(body.get(key) or []):
            _stat_entry(entry, catalog, f"{where}.{key}[{i}]")
    any_of = body.get("anyOf")
    if any_of:
        if set(any_of) - {"min", "stats"} or not any_of.get("stats"):
            raise ConfigError(f"{where}.anyOf needs \"stats\" and optionally \"min\"")
        _number(any_of.get("min"), f"{where}.anyOf.min", 1, len(any_of["stats"]), whole=True)
        for i, entry in enumerate(any_of["stats"]):
            _stat_entry(entry, catalog, f"{where}.anyOf.stats[{i}]")
    for name, weight in (body.get("weights") or {}).items():
        _stat_entry(name, catalog, f"{where}.weights")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ConfigError(f"{where}.weights.{name} must be a number")
    for kind in body.get("searches") or []:
        if kind not in SEARCH_KINDS:
            raise ConfigError(f"{where}.searches: '{kind}' is not one of {', '.join(SEARCH_KINDS)}")


def configured_slots(cfg: dict[str, Any]) -> list[str]:
    """Slots the config has settings for: they are searched even when a unique is equipped, or reported as not searched."""
    return [n for n, body in cfg["slots"].items() if body.get("enabled") is not False]


def slot_settings(cfg: dict[str, Any], slot: str) -> dict[str, Any]:
    """Settings for one slot: 'Ring 1' overrides 'Ring', which overrides the top level. Lists of requirements add up."""
    out = {k: copy.deepcopy(v) for k, v in cfg.items() if k not in GLOBAL_ONLY}
    out["enabled"] = True
    group = "Weapon" if slot.startswith("Weapon") else re.sub(r" \d+$", "", slot)
    for name in dict.fromkeys((group, slot)):
        for key, value in (cfg["slots"].get(name) or {}).items():
            if key in ("require", "exclude"):
                out[key] = [*out[key], *value]
            elif key in ("weights", "equipment"):
                out[key] = {**out[key], **value}
            else:
                out[key] = value
    return out


# --- Query building --------------------------------------------------------------------------------------------------

def complexity(query: dict[str, Any]) -> int:
    """Estimate of the site's complexity score, fitted to live answers; slightly high on purpose for count groups."""
    total = 10
    for group, body in (query.get("filters") or {}).items():
        for name in body.get("filters") or {}:
            total += 15 if name == "category" else 5
    total += 15 if query.get("type") else 0
    for g in query.get("stats") or []:
        n = len(g.get("filters") or [])
        total += {"weight": 45, "count": 15}.get(g["type"], 10) + 5 * n
    return total


def _base_query(s: dict[str, Any], category: str, max_ex: float, min_ex: float | None, level: int) -> dict[str, Any]:
    types: dict[str, Any] = {"category": {"option": s.get("category") or category}}
    if s.get("rarity"):
        types["rarity"] = {"option": s["rarity"]}
    if s.get("minItemLevel"):
        types["ilvl"] = {"min": int(s["minItemLevel"])}
    price: dict[str, Any] = {"max": max(1, round(max_ex))}
    if min_ex:
        price["min"] = round(min_ex)
    trade: dict[str, Any] = {"price": price}
    if s.get("listedWithin"):
        trade["indexed"] = {"option": s["listedWithin"]}
    filters: dict[str, Any] = {"type_filters": {"filters": types}, "trade_filters": {"filters": trade}}
    # No item asks for more than level 84, so the filter would only waste complexity on high level characters
    required = int(s.get("maxRequiredLevel") or level)
    if required < 84:
        filters["req_filters"] = {"filters": {"lvl": {"max": required}}}
    if s.get("corrupted") is not None:
        filters["misc_filters"] = {"filters": {"corrupted": {"option": "true" if s["corrupted"] else "false"}}}
    if s.get("equipment"):
        filters["equipment_filters"] = {"filters": copy.deepcopy(s["equipment"])}
    query: dict[str, Any] = {"status": {"option": s["listing"]}, "filters": filters, "stats": []}
    if s.get("baseType"):
        query["type"] = s["baseType"]
        types.pop("category")
    return query


def merged_weights(trade_query: dict[str, Any], s: dict[str, Any], catalog: trade_api.TradeCatalog, dead: set[str], avoid: bool = False) -> list[dict[str, Any]]:
    """The build's stat weights, strongest first, with the config's own weights applied and duplicates removed."""
    own = {_stat_entry(n, catalog, "weights")["id"]: float(w) for n, w in (s.get("weights") or {}).items()}
    rows = [{"id": i, "label": catalog.text[i], "weight": w, "gain": float("inf")} for i, w in own.items() if w > 0]
    seen = {trade_api.stat_key(r["label"]) for r in rows}
    weights = sorted(trade_query.get("topWeights") or [], key=lambda w: (-float(w.get("typicalGainPct") or 0), not w["id"].startswith("explicit."), w["label"]))
    for w in weights:
        key = trade_api.stat_key(w["label"])
        if (avoid and w.get("hazard")) or w["id"] in own or w["id"] in dead or key in seen or w["id"] not in catalog.text:
            continue
        seen.add(key)
        rows.append({"id": w["id"], "label": catalog.text[w["id"]], "weight": float(w["weight"]), "gain": float(w.get("typicalGainPct") or 0)})
    return rows


def risky_stats(trade_query: dict[str, Any]) -> set[str]:
    return {w["id"] for w in trade_query.get("topWeights") or [] if w.get("hazard")}


KEEP_STATS = {k: f"pseudo.pseudo_total_{k}_resistance" for k in ("fire", "cold", "lightning")} | {
    k: f"pseudo.pseudo_total_{k}" for k in ("strength", "dexterity", "intelligence")
}


def keep_filters(contribution: dict[str, Any], catalog: trade_api.TradeCatalog) -> list[dict[str, Any]]:
    """What the new item must bring so that resistances stay capped and gear stays wearable."""
    lost = contribution.get("mustReplace") or {}
    rows = sorted(lost.items(), key=lambda kv: -kv[1]) if isinstance(lost, dict) else []
    return [{"id": KEEP_STATS[k], "value": {"min": v}} for k, v in rows if KEEP_STATS.get(k) in catalog.text]


def movement_filter(contribution: dict[str, Any], catalog: trade_api.TradeCatalog) -> list[dict[str, Any]]:
    """Boots keep their movement speed: neither damage nor EHP would show the loss."""
    for line in contribution.get("modLines") or []:
        m = re.fullmatch(r"(\d+)% increased Movement Speed", line.strip())
        if m:
            return [{"id": catalog.resolve("movement speed"), "value": {"min": int(m.group(1))}}]
    return []


def build_search(
    kind: str, s: dict[str, Any], trade_query: dict[str, Any], contribution: dict[str, Any], catalog: trade_api.TradeCatalog,
    max_ex: float, min_ex: float | None, level: int, limit: int, dead: set[str], max_weights: int = 35,
) -> dict[str, Any] | None:
    """One query that fits the site's complexity limit. User requirements are never dropped; automatic parts are."""
    query = _base_query(s, trade_query["category"], max_ex, min_ex, level)
    must = [_stat_entry(e, catalog, "require") for e in s.get("require") or []]
    asked = {f["id"] for f in must}
    if trade_query["slotName"] == "Boots":
        must += [f for f in movement_filter(contribution, catalog) if f["id"] not in asked]
    auto = [f for f in keep_filters(contribution, catalog) if f["id"] not in asked] if kind == "keep" and s.get("keepRequirements") else []
    if kind == "keep" and not auto:
        return None
    excluded = [_stat_entry(e, catalog, "exclude") for e in s.get("exclude") or []]
    any_of = s.get("anyOf") or {}
    fixed: list[dict[str, Any]] = []
    if any_of:
        fixed.append({"type": "count", "value": {"min": int(any_of.get("min") or 1)}, "filters": [_stat_entry(e, catalog, "anyOf") for e in any_of["stats"]]})
    weights = [] if kind == "custom" else merged_weights(trade_query, s, catalog, dead, avoid=bool(s.get("avoidHazards")))
    weights = weights[:max_weights]
    if kind == "best" and not weights:
        return None

    # A weighted ranking is expensive (45 points before its first stat). When little room is left next to the
    # requirements, ask for any of the strongest stats instead and sort by the strongest one.
    ranked = "weight"
    local = False  # exclusions checked after reading the listings instead of by the site

    def assemble() -> int:
        groups: list[dict[str, Any]] = []
        if weights and ranked == "weight":
            groups.append({"type": "weight", "value": {"min": 1}, "filters": [{"id": w["id"], "value": {"weight": round(w["weight"], 3)}} for w in weights]})
        if must or auto:
            groups.append({"type": "and", "filters": must + auto})
        if weights and ranked == "any":
            groups.append({"type": "count", "value": {"min": 1}, "filters": [{"id": w["id"]} for w in weights]})
        if excluded and not local:
            groups.append({"type": "not", "filters": excluded})
        query["stats"] = groups + fixed
        return complexity(query)

    all_weights = weights
    while assemble() > limit and len(weights) > 3:
        weights = weights[:-1]
    if weights and excluded and assemble() > limit:
        # Leaving the exclusions to us costs a few wasted listings; losing the ranking would cost the best ones
        local, weights = True, all_weights
        while assemble() > limit and len(weights) > 3:
            weights = weights[:-1]
        if assemble() > limit:
            local = False
    if weights and assemble() > limit:
        ranked, weights = "any", all_weights[:8]
        while assemble() > limit and len(weights) > 1:
            weights = weights[:-1]
    while (cost := assemble()) > limit:
        if len(auto) > 1:
            auto = auto[:-1]
        else:
            raise ConfigError(
                f"{trade_query['slotName']}: the search is too complex for the trade site (about {cost} of {limit} points). "
                "Remove a requirement, or set POESESSID to use your login's higher limit."
            )
    if not weights:
        sort = {"price": "asc"}
    elif ranked == "weight":
        sort = {"statgroup.0": "desc"}
    else:
        sort = {f"stat.{weights[0]['id']}": "desc"}
    describe = describe_query(query, catalog, sort)
    if local:
        describe += f" | left out after reading: [{'; '.join(catalog.text[f['id']] for f in excluded)}]"
    return {
        "kind": kind, "query": query, "sort": sort, "weights": weights, "describe": describe, "allWeights": [w["id"] for w in trade_query.get("topWeights") or []],
        "coarse": bool(weights) and ranked == "any", "excludeLocally": [f["id"] for f in excluded] if local else [],
    }


def describe_query(query: dict[str, Any], catalog: trade_api.TradeCatalog, sort: dict[str, str]) -> str:
    """The query in words, read back from what is actually sent."""
    def rng(value: dict[str, Any]) -> str:
        lo, hi = value.get("min"), value.get("max")
        if lo is not None and lo == hi:
            return f" = {lo:g}"
        return (f" >= {lo:g}" if lo is not None else "") + (f" <= {hi:g}" if hi is not None else "")

    parts = [query["status"]["option"]]
    if query.get("type"):
        parts.append(query["type"])
    for body in (query.get("filters") or {}).values():
        for name, value in body["filters"].items():
            parts.append(str(value["option"]) if "option" in value and name in ("category", "rarity") else name + (f": {value['option']}" if "option" in value else rng(value)))
    for g in query["stats"]:
        names = [catalog.text[f["id"]] + rng({k: v for k, v in (f.get("value") or {}).items() if k != "weight"}) for f in g["filters"]]
        label = {"and": "must have", "not": "must not have", "count": f"at least {(g.get('value') or {}).get('min')} of", "weight": "ranked by"}[g["type"]]
        parts.append(f"{label} [{'; '.join(names)}]")
    key = next(iter(sort))
    if key.startswith("stat."):
        parts.append(f"highest '{catalog.text[key[5:]]}' first")
    else:
        parts.append("best match first" if key == "statgroup.0" else "cheapest first")
    return " | ".join(parts)


# --- Running the searches --------------------------------------------------------------------------------------------

def _load_dead_stats() -> dict[str, Any]:
    try:
        if time.time() - DEAD_STATS_PATH.stat().st_mtime < trade_api.CATALOG_TTL_S:
            return json.loads(DEAD_STATS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {}


def item_stat_ids(entry: dict[str, Any]) -> set[str]:
    item = entry.get("item") or {}
    out = set()
    for key, value in item.items():
        if key.endswith("Mods") and isinstance(value, list):
            out |= {str(m.get("hash") or "").removeprefix("stat.") for m in value if isinstance(m, dict)}
    return out


def to_candidate(entry: dict[str, Any], slot: str, search: dict[str, Any], rank: int, rates_ex: dict[str, float]) -> dict[str, Any]:
    item, listing = entry.get("item") or {}, entry.get("listing") or {}
    price = listing.get("price") or {}
    raw, preview = trade_api.trade_item_to_pob_raw(entry)
    base = trade_api.clean_ggg_text(item.get("baseType") or item.get("typeLine") or "")
    name = (item.get("name") or "").strip()
    return {
        "id": entry.get("id"),
        "slotName": slot,
        "displayName": f"{name}, {base}" if name else base,
        "baseType": base,
        "ilvl": item.get("ilvl"),
        "corrupted": bool(item.get("corrupted")),
        "priceAmount": price.get("amount"),
        "priceCurrency": price.get("currency"),
        "priceEx": trade_api.price_to_ex(price.get("amount"), price.get("currency"), rates_ex),
        "listedAt": listing.get("indexed"),
        "searchUrl": search["url"],
        "searchKind": search["kind"],
        "searchRank": rank,
        "modsPreview": preview,
        "rawText": raw,
        "entry": entry,
    }


def read_listings(client: trade_api.TradeClient, res: dict[str, Any], plan: dict[str, Any], s: dict[str, Any], risky: set[str]) -> tuple[list[dict[str, Any]], int]:
    """Read until enough usable listings are in. Returns them and how many were left out for an excluded stat."""
    wanted = int(s["results"]) * (2 if plan["coarse"] else 1)  # a rough order needs a deeper look
    avoid = risky if s.get("avoidHazards") else set()
    banned = set(plan["excludeLocally"])
    entries: list[dict[str, Any]] = []
    skipped = usable = 0
    for start in range(0, min(len(res["result"]), wanted + 2 * int(s["results"])), 10):
        if usable >= wanted:
            break
        for e in client.fetch(res["result"][start : start + 10], res["id"]):
            ids = item_stat_ids(e)
            if ids & banned:
                skipped += 1
                continue
            entries.append(e)
            usable += not ids & avoid
    return entries, skipped


# --- The ladder ------------------------------------------------------------------------------------------------------

EMPTY_AFFIX = "pseudo.pseudo_number_of_empty_affix_mods"
PAGE = 50  # listings the site names per search


def ladder_stats(tq: dict[str, Any], s: dict[str, Any], catalog: trade_api.TradeCatalog, axis: str, dead: set[str]) -> list[dict[str, Any]]:
    """Mods that help on one axis (damagePct, ehpPct or typicalGainPct), best first, with their gain per point."""
    own = {_stat_entry(n, catalog, "weights")["id"]: float(w) for n, w in (s.get("weights") or {}).items()}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    known = {w["id"]: w for w in tq.get("topWeights") or []}
    for sid, w in {**{i: {"id": i, "weight": 0} for i in own if i not in known}, **known}.items():
        weight, combined = float(w.get("weight") or 0), float(w.get("typicalGainPct") or 0)
        typical = combined * 10 / weight if weight and combined else 20.0  # the roll the gain was measured with
        gain = float(w.get(axis, combined if axis != "ehpPct" else 0) or 0)
        if sid in own:
            gain = own[sid] / 10 * typical
        # Options such as "Legacy of ..." exist on uniques only
        if gain < 0.5 or sid in dead or sid not in catalog.text or ("|" in sid and s.get("rarity") == "nonunique") or (s.get("avoidHazards") and w.get("hazard") and sid not in own):
            continue
        rows.append({"id": sid, "gain": gain, "unit": gain / typical})
    rows.sort(key=lambda r: (-r["gain"], not r["id"].startswith("explicit."), r["id"]))
    out = []
    for r in rows:
        key = trade_api.stat_key(catalog.text[r["id"]])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def ladder_query(
    kind: str, s: dict[str, Any], tq: dict[str, Any], contribution: dict[str, Any], catalog: trade_api.TradeCatalog,
    max_ex: float, min_ex: float | None, level: int, limit: int, stats: list[dict[str, Any]], count: int, gain: float, runes: bool = False,
) -> dict[str, Any] | None:
    """Items that keep the build intact and have `count` mods worth at least `gain` percent each."""
    if kind == "craft":
        s = {**s, "corrupted": False}  # nothing can be added to a corrupted item
    query = _base_query(s, tq["category"], max_ex, min_ex, level)
    must = [_stat_entry(e, catalog, "require") for e in s.get("require") or []]
    if kind == "craft":
        must.append({"id": EMPTY_AFFIX, "value": {"min": 1}})
    auto: list[dict[str, Any]] = []
    if kind == "paired":
        must.append({"id": next(w["id"] for w in tq["topWeights"] if w.get("hazard"))})
    asked = {f["id"] for f in must}
    if tq["slotName"] == "Boots":
        must += [f for f in movement_filter(contribution, catalog) if f["id"] not in asked]
    if s.get("keepRequirements"):
        if runes:
            # One rune in the new item can give a single missing resistance or attribute back
            cover = tq.get("runeCover") or {}
            lost = contribution.get("mustReplace") or {}
            easy = [k for k, v in lost.items() if v <= (cover.get(k) or {}).get("value", 0)]
            contribution = {**contribution, "mustReplace": {k: v for k, v in lost.items() if k != max(easy, key=lambda k: lost[k], default=None)}}
        auto = [f for f in keep_filters(contribution, catalog) if f["id"] not in asked]
    any_of = s.get("anyOf") or {}
    fixed: list[dict[str, Any]] = []
    if any_of:
        fixed.append({"type": "count", "value": {"min": int(any_of.get("min") or 1)}, "filters": [_stat_entry(e, catalog, "anyOf") for e in any_of["stats"]]})
    best, stats = stats[0]["id"], stats[:6]
    while True:
        chosen = [{"id": r["id"], **({"value": {"min": round(gain / r["unit"], 1)}} if gain else {})} for r in stats]
        needed = [{"type": "and", "filters": must + auto}] if must + auto else []
        query["stats"] = needed + fixed + ([{"type": "count", "value": {"min": min(count, len(stats))}, "filters": chosen}] if stats else [])
        if complexity(query) <= limit:
            break
        # The user's own requirements stay; what was added for them gives way, the weakest stat first
        if stats:
            stats = stats[:-1]
        elif auto:
            auto = auto[:-1]
        else:
            return None
    sort = {f"stat.{best}": "desc"}
    excluded = [_stat_entry(e, catalog, "exclude")["id"] for e in s.get("exclude") or []]
    describe = describe_query(query, catalog, sort) + (f" | left out after reading: [{'; '.join(catalog.text[i] for i in excluded)}]" if excluded else "")
    return {"kind": kind, "query": query, "sort": sort, "describe": describe, "coarse": False, "excludeLocally": excluded, "stats": stats}


def climb(ask: Any, gains: list[float], count: int, room: int, start: float | None = None, probes: int = 4) -> tuple[float, dict[str, Any]] | None:
    """Find the lowest demand whose whole answer fits in `room`. `ask(gain)` returns a search result with its total.

    The number of matches falls roughly exponentially with the demand, so the next guess is made on a log scale. When no
    answer fits, the smallest one that does not is returned: better a rough look than none."""
    if len(gains) < count:
        return None
    lo, hi, t_lo, t_hi = 0.0, gains[count - 1] * 1.4, None, None
    gain = start if start is not None else (0.0 if count >= 3 else gains[count - 1] * 0.65)
    fits: tuple[float, dict[str, Any]] | None = None
    over: tuple[float, dict[str, Any]] | None = None
    for _ in range(probes):
        res = ask(gain)
        total = res["total"]
        if total > room:
            lo, t_lo, over = gain, total, (gain, res)
        else:
            hi, t_hi = gain, total
            if total:
                fits = (gain, res)
            if gain == 0 or total >= room * 0.35:
                break
        if t_lo and t_hi is not None:
            share = math.log(t_lo / (room * 0.7)) / math.log(t_lo / max(t_hi, 0.5))
            gain = lo + (hi - lo) * min(0.85, max(0.15, share))
        else:
            gain = (lo + hi) / 2
    return fits or over


def run_ladder(
    kind: str, s: dict[str, Any], tq: dict[str, Any], contribution: dict[str, Any], catalog: trade_api.TradeCatalog, client: trade_api.TradeClient,
    max_ex: float, min_ex: float | None, level: int, mode: str, memory: dict[str, Any], key: str, dry_run: bool, stopped: str | None,
) -> Any:
    """Yields (search record, listings) for every step of one ladder."""
    if kind == "paired":
        if not (s.get("avoidHazards") and risky_stats(tq)):
            return
        steps = [("damagePct", 1)]
    elif kind == "craft":
        steps = [("typicalGainPct", 2)]
    else:
        damage, defence = [("damagePct", 1), ("damagePct", 3), ("damagePct", 2)], [("ehpPct", 2)]
        steps = {"dps": damage, "tank": [("ehpPct", 1), ("ehpPct", 3), ("ehpPct", 2), ("damagePct", 1)]}.get(mode, damage + defence)
    room = min(PAGE, 2 * int(s["results"]))
    dead = set(memory.get(f"{key}|unsold") or [])
    limit = client.max_complexity
    done: set[tuple[str, int]] = set()
    for axis, count in steps:
        stats = ladder_stats(tq, s, catalog, axis, dead)
        count = min(count, len(stats))
        if not count:
            continue
        # The step with the widest choice also takes items that lack what a rune can give back
        runes = kind == "craft" or (kind == "ladder" and (axis, count) == ("damagePct", 2))
        base = {"slotName": tq["slotName"], "kind": kind, "budgetEx": round(max_ex)}
        plan: dict[str, Any] | None = None

        candidates = stats

        def build(gain: float) -> dict[str, Any]:
            nonlocal plan
            plan = ladder_query(kind, s, tq, contribution, catalog, max_ex, min_ex, level, limit, candidates, count, gain, runes)
            if not plan:
                raise ConfigError(
                    f"{tq['slotName']}: the search is too complex for the trade site. "
                    "Remove a requirement, or set POESESSID to use your login's higher limit."
                )
            return plan

        def ask(gain: float) -> dict[str, Any]:
            nonlocal limit
            while True:
                p = build(gain)
                try:
                    return {**client.search(p["query"], p["sort"]), "plan": p}
                except trade_api.QueryTooComplex:
                    limit -= 10
                    if limit < 60:
                        raise

        # Requirements of the config may leave room for fewer stats, or for none: then there is nothing to tighten
        stats = build(0.0)["stats"]
        count = min(count, len(stats))
        step = (axis if count else "", count)
        if step in done:
            continue
        done.add(step)
        step_key = f"{key}|{kind}|{axis}|{count}"
        start = memory.get(step_key) if count else 0.0
        gains = [r["gain"] for r in stats]
        if dry_run or stopped:
            p = build(start if start is not None else (0.0 if count >= 3 or not gains else gains[count - 1] * 0.65))
            yield {**base, **{k: p[k] for k in ("query", "sort", "describe", "coarse")}, "url": trade_api.search_url(client.realm, client.league, trade_api.encode_query_id(p["query"])), "error": stopped}, []
            continue
        try:
            hit = climb(ask, gains, count, room, start) if count else (0.0, ask(0.0))
            if not hit:
                continue
            gain, res = hit
            p = res["plan"]
            ids = res["result"]
            whole = res["total"] <= room
            if not whole:
                # Too many even so: also ask for the lists by two other stats and read what ranks high in several
                lists = [ids] + [client.search(p["query"], {f"stat.{r['id']}": "desc"})["result"] for r in p["stats"][1:3]]
                merit: dict[str, float] = {}
                for found in lists:
                    for n, i in enumerate(found):
                        merit[i] = merit.get(i, 0) + 1 / (10 + n)
                ids = sorted(merit, key=lambda i: -merit[i])
            entries = client.fetch(ids[:room], res["id"])
        except trade_api.RateBudgetExceeded as exc:
            stopped = str(exc)
            yield {**base, **{k: plan[k] for k in ("query", "sort", "describe", "coarse")}, "url": trade_api.search_url(client.realm, client.league, trade_api.encode_query_id(plan["query"])), "error": stopped}, []  # type: ignore[index]
            continue
        except trade_api.TradeError as exc:
            yield {**base, **{k: plan[k] for k in ("query", "sort", "describe", "coarse")}, "error": str(exc)}, []  # type: ignore[index]
            continue
        memory[step_key] = round(gain, 3)
        banned = set(p["excludeLocally"])
        kept = [e for e in entries if not item_stat_ids(e) & banned]
        if count == 1 and kind == "ladder":
            # A stat that never appears while a weaker one does is not for sale. Without the whole answer this only holds
            # for the stats the lists were sorted by: items that have them would have come first
            seen = set().union(*(item_stat_ids(e) for e in entries)) if entries else set()
            weakest = min((r["gain"] for r in p["stats"] if r["id"] in seen), default=float("inf"))
            dead |= {r["id"] for r in p["stats"] if r["id"] not in seen and r["gain"] >= weakest and (whole or r in p["stats"][:3])}
            memory[f"{key}|unsold"] = sorted(dead)
        yield {
            **base, **{k: p[k] for k in ("query", "sort", "describe")}, "coarse": False, "url": res["url"], "total": res["total"], "inexact": res["inexact"],
            "linkMatchesQuery": res["linkMatchesQuery"], "read": len(entries), "leftOut": len(entries) - len(kept), "whole": whole,
        }, kept


def _missing_stats(plan: dict[str, Any], entries: list[dict[str, Any]], total: int) -> set[str]:
    """Weighted stats that are not on the market at this price, so that their place in the query can be used better."""
    automatic = [w["id"] for w in plan["weights"] if w["gain"] != float("inf")]
    if not total:
        # Options of one stat ("Legacy of ...") belong to a unique: when nothing has them, the other options are no use either
        families = {i.split("|")[0] for i in automatic if "|" in i}
        return {i for i in plan["allWeights"] if i.split("|")[0] in families}
    if len(entries) < 10:
        return set()
    if "statgroup.0" not in plan["sort"]:
        automatic = automatic[:1]  # only the stat the results are sorted by has to show up
    present = set().union(*(item_stat_ids(e) for e in entries))
    return {i for i in automatic if i not in present}


def run_searches(
    analysis: dict[str, Any], cfg: dict[str, Any], client: trade_api.TradeClient, catalog: trade_api.TradeCatalog,
    rates: dict[str, Any], dry_run: bool = False, after_slot: Any = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Returns (candidates, searches). Every candidate carries the link of the search that found it.

    after_slot(candidates of one slot) runs before the next slot is searched, unless the site has told us to stop."""
    rates_ex = rates["ratesEx"]
    level = int((analysis.get("character") or {}).get("level") or 100)
    contributions = {c["slotName"]: c for c in analysis.get("slotContributions") or []}
    dead_by_key = _load_dead_stats()
    memory = dead_by_key.setdefault("ladder", {})  # where each ladder ended last time: a good place to start
    candidates: list[dict[str, Any]] = []
    searches: list[dict[str, Any]] = []
    stopped: str | None = None
    searched_rings: dict[str, str] = {}

    for tq in analysis.get("tradeQueries") or []:
        slot = tq["slotName"]
        s = slot_settings(cfg, slot)
        if not s["enabled"]:
            continue
        if not tq.get("category") or (tq.get("error") and "custom" not in s["searches"]):
            searches.append({"slotName": slot, "kind": "-", "error": tq.get("error") or "slot type not supported"})
            continue
        max_ex = trade_api.parse_budget(s["budget"], rates_ex)
        min_ex = trade_api.parse_budget(s["minPrice"], rates_ex) if s.get("minPrice") else None
        contribution = contributions.get(slot) or {}
        # Which stats never show up depends on the price and on what the build ranks first
        slot_key = f"{tq['category']}|{round(max_ex)}|{','.join(w['id'] for w in (tq.get('topWeights') or [])[:4])}"
        found: dict[str, dict[str, Any]] = {}

        # Items found for one ring are tested in both ring slots; only searches that replace what the ring gives differ
        twin = searched_rings.get(json.dumps(s, sort_keys=True)) if tq["category"] == "accessory.ring" else None
        for kind in s["searches"]:
            if twin and kind not in ("keep", *LADDER_KINDS):
                continue
            if kind in LADDER_KINDS:
                for record, entries in run_ladder(kind, s, tq, contribution, catalog, client, max_ex, min_ex, level, cfg["mode"], memory, slot_key, dry_run, stopped):
                    searches.append(record)
                    stopped = record.get("error") if "asks to wait" in str(record.get("error")) or "used up" in str(record.get("error")) else stopped
                    for rank, entry in enumerate(entries, 1):
                        if entry.get("id") and entry["id"] not in found:
                            found[entry["id"]] = to_candidate(entry, slot, {"url": record["url"], "kind": kind}, rank, rates_ex)
                continue
            # Kept per kind: what one search cannot find may still be the best stat of another
            dead_key = f"{kind}|{slot_key}"
            dead = set(dead_by_key.get(dead_key) or [])
            max_weights, limit, rounds = 35, client.max_complexity, 0
            while True:
                plan = build_search(kind, s, tq, contribution, catalog, max_ex, min_ex, level, limit, dead, max_weights)
                if not plan:
                    break
                record = {"slotName": slot, "budgetEx": round(max_ex), **{k: plan[k] for k in ("kind", "query", "sort", "describe", "coarse")}}
                if dry_run or stopped:
                    record.update(url=trade_api.search_url(client.realm, client.league, trade_api.encode_query_id(plan["query"])), error=stopped)
                    searches.append(record)
                    break
                try:
                    res = client.search(plan["query"], plan["sort"])
                    # Judge the weights by the first results; reading all of them for a query that is replaced is a waste
                    first = client.fetch(res["result"][:20], res["id"])
                    wasted = _missing_stats(plan, first, res["total"])
                    if wasted and rounds < (2 if kind == "best" else 1):
                        dead |= wasted
                        if first:
                            dead_by_key[dead_key] = sorted(dead)
                        rounds += 1
                        continue
                    entries, skipped = read_listings(client, res, plan, s, risky_stats(tq))
                except trade_api.QueryTooComplex as exc:
                    # The estimate was too low: ask for less rather than pretend that nothing was found
                    limit -= 10
                    if limit >= 60:
                        continue
                    searches.append({**record, "error": str(exc)})
                    break
                except trade_api.RateBudgetExceeded as exc:
                    stopped = str(exc)
                    continue
                except trade_api.TradeError as exc:
                    searches.append({**record, "error": str(exc)})
                    break

                record.update(url=res["url"], total=res["total"], inexact=res["inexact"], linkMatchesQuery=res["linkMatchesQuery"], read=len(entries) + skipped, leftOut=skipped, coarse=plan["coarse"])
                searches.append(record)
                for rank, entry in enumerate(entries, 1):
                    if entry.get("id") and entry["id"] not in found:
                        found[entry["id"]] = to_candidate(entry, slot, {"url": res["url"], "kind": kind}, rank, rates_ex)
                break
        if tq["category"] == "accessory.ring":
            searched_rings.setdefault(json.dumps(s, sort_keys=True), slot)
        candidates.extend(found.values())
        if not dry_run:
            print(f"      {slot}: {len(found)} items{f' and those of {twin}' if twin else ''}", flush=True)
            if after_slot and found and not stopped:
                after_slot(list(found.values()))

    if not dry_run:
        DEAD_STATS_PATH.parent.mkdir(parents=True, exist_ok=True)
        DEAD_STATS_PATH.write_text(json.dumps(dead_by_key), encoding="utf-8")
    return candidates, searches
