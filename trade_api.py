#!/usr/bin/env python3
"""Live PoE2 Currency Exchange & Trade2 API Candidate Fetcher."""

from __future__ import annotations

import base64
import copy
import gzip
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

USER_AGENT = "OAuth pob2-advisor/1.0 (contact: local-cli)"

CURRENCY_METADATA_MAP = {
    "Metadata/Items/Currency/CurrencyModValues": "divine",
    "Metadata/Items/Currency/CurrencyAddModToRare": "exalted",
    "Metadata/Items/Currency/CurrencyRerollRare": "chaos",
    "Metadata/Items/Currency/CurrencyUpgradeMagicToRare": "regal",
    "Metadata/Items/Currency/CurrencyUpgradeToRare": "alch",
    "Metadata/Items/Currency/CurrencyCorrupt": "vaal",
    "Metadata/Items/Currency/CurrencyRemoveMod": "annul",
    "Metadata/Items/Currency/CurrencyDuplicate": "mirror",
}

DEFAULT_RATES_EX = {
    "exalted": 1.0,
    "chaos": 13.7,
    "divine": 310.0,
    "regal": 0.25,
    "alch": 0.3,
    "vaal": 2.0,
    "annul": 25.0,
    "aug": 0.05,
    "transmute": 0.03,
    "mirror": 150000.0,
}

# Useful fallback stat IDs (PoE2 Trade2) if TradeQueryGenerator didn't emit a slot
FALLBACK_STATS: dict[str, list[str]] = {
    "Ring": [
        "explicit.stat_1573130764",  # Adds # to # Fire damage to Attacks
        "explicit.stat_3962278098",  # #% increased Fire Damage
        "explicit.stat_3299347043",  # +# to maximum Life
        "explicit.stat_3372524247",  # +#% to Fire Resistance
        "explicit.stat_4220027924",  # +#% to Cold Resistance
        "explicit.stat_1671376347",  # +#% to Lightning Resistance
        "explicit.stat_2923486259",  # +#% to Chaos Resistance
        "explicit.stat_2901986750",  # +#% to all Elemental Resistances
    ],
    "Gloves": [
        "explicit.stat_1202301673",  # +# to Level of all Projectile Skills
        "explicit.stat_1573130764",  # Adds # to # Fire damage to Attacks
        "explicit.stat_3299347043",  # +# to maximum Life
        "explicit.stat_3372524247",  # +#% to Fire Resistance
        "explicit.stat_4220027924",  # +#% to Cold Resistance
        "explicit.stat_1671376347",  # +#% to Lightning Resistance
        "explicit.stat_3261801346",  # +# to Dexterity
    ],
    "Helmet": [
        "explicit.stat_3299347043",  # +# to maximum Life
        "explicit.stat_328541901",   # +# to Intelligence
        "explicit.stat_3372524247",  # +#% to Fire Resistance
        "explicit.stat_1671376347",  # +#% to Lightning Resistance
        "explicit.stat_4220027924",  # +#% to Cold Resistance
        "explicit.stat_2923486259",  # +#% to Chaos Resistance
        "explicit.stat_1062208444",  # #% increased Armour
    ],
    "Amulet": [
        "explicit.stat_1202301673",  # +# to Level of all Projectile Skills
        "explicit.stat_4283407333",  # +# to Level of all Skills
        "explicit.stat_3299347043",  # +# to maximum Life
        "explicit.stat_1004011302",  # #% increased Cooldown Recovery Rate
        "explicit.stat_2901986750",  # +#% to all Elemental Resistances
        "explicit.stat_4220027924",  # +#% to Cold Resistance
        "explicit.stat_3981240776",  # +# to Spirit
    ],
    "Crossbow": [
        "explicit.stat_1202301673",  # +# to Level of all Projectile Skills
        "explicit.stat_709508406",   # Adds # to # Fire Damage
        "explicit.stat_3015669065",  # Gain #% of Damage as Extra Fire Damage
        "explicit.stat_3962278098",  # #% increased Fire Damage
        "explicit.stat_1509134228",  # #% increased Physical Damage
        "explicit.stat_1004011302",  # #% increased Cooldown Recovery Rate
    ],
    "Belt": [
        "explicit.stat_3299347043",  # +# to maximum Life
        "explicit.stat_3372524247",  # +#% to Fire Resistance
        "explicit.stat_4220027924",  # +#% to Cold Resistance
        "explicit.stat_1671376347",  # +#% to Lightning Resistance
        "explicit.stat_2923486259",  # +#% to Chaos Resistance
        "explicit.stat_3484657501",  # +# to Armour
        "explicit.stat_4080418644",  # +# to Strength
    ],
    "Jewel": [
        "explicit.stat_1852872083",  # #% increased Damage with Hits against Rare and Unique Enemies
        "explicit.stat_427684353",   # #% increased Damage with Crossbows
        "explicit.stat_1839076647",  # #% increased Projectile Damage
        "explicit.stat_3962278098",  # #% increased Fire Damage
        "explicit.stat_2843214518",  # #% increased Attack Damage
        "explicit.stat_3141070085",  # #% increased Elemental Damage
        "explicit.stat_3791899485",  # #% increased Ignite Magnitude
        "explicit.stat_1004011302",  # #% increased Cooldown Recovery Rate
    ],
}


def clean_ggg_text(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"\[(?:[^|\]]+\|)?([^\]]+)\]", r"\1", str(text))


def encode_trade2_slug(query_table: dict[str, Any]) -> str:
    payload = json.dumps(query_table, separators=(",", ":")).encode("utf-8")
    gz = gzip.compress(payload, mtime=0)
    return base64.urlsafe_b64encode(gz).decode("ascii").rstrip("=")


def build_direct_item_url(
    realm: str,
    league: str,
    category_opt: str,
    seller: str,
    base_type: str | None = None,
) -> str:
    q: dict[str, Any] = {
        "status": {"option": "securable"},
        "filters": {
            "type_filters": {"filters": {"category": {"option": category_opt}}},
            "trade_filters": {"filters": {"account": {"input": seller}}},
        },
    }
    if base_type:
        q["type"] = base_type
    slug = encode_trade2_slug(q)
    encoded_league = urllib.parse.quote(league)
    return f"https://www.pathofexile.com/trade2/search/{realm}/{encoded_league}/{slug}"


def build_trade2_search_url(realm: str, league: str, search_id: str | None) -> str | None:
    if not search_id:
        return None
    return f"https://www.pathofexile.com/trade2/search/{realm}/{urllib.parse.quote(league)}/{search_id}"


def fetch_currency_rates(
    realm: str = "poe2", league: str = "Conquerors of Wraeclast"
) -> dict[str, Any]:
    """Pull hourly GGG Currency Exchange VWAP rates normalized to Exalted Orbs."""
    rates = dict(DEFAULT_RATES_EX)
    now_hour = (int(time.time()) // 3600) * 3600
    data = None
    used_ts = None

    for offset in (1, 2, 3):
        ts = now_hour - offset * 3600
        url = f"https://web.poecdn.com/api/currency-exchange/{realm}/{ts}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                used_ts = ts
                if data and data.get("markets"):
                    break
        except Exception:
            continue

    if not data or not data.get("markets"):
        return {
            "ratesEx": rates,
            "exPerDiv": rates["divine"],
            "exPerChaos": rates["chaos"],
            "source": "fallback",
        }

    pair_rates: dict[tuple[str, str], tuple[float, int]] = {}
    for m in data.get("markets", []):
        if m.get("league") != league:
            continue
        mp = m.get("market_pair") or []
        if len(mp) != 2:
            continue
        c1 = CURRENCY_METADATA_MAP.get(mp[0])
        c2 = CURRENCY_METADATA_MAP.get(mp[1])
        if not c1 or not c2:
            continue
        vol = m.get("volume_traded") or {}
        v1 = float(vol.get(mp[0], 0) or 0)
        v2 = float(vol.get(mp[1], 0) or 0)
        if v1 <= 0 or v2 <= 0:
            continue
        # ratio = how many c2 per 1 c1
        pair_rates[(c1, c2)] = (v2 / v1, int(v1 + v2))
        pair_rates[(c2, c1)] = (v1 / v2, int(v1 + v2))

    # Direct rates vs exalted
    for cur in list(CURRENCY_METADATA_MAP.values()):
        if cur == "exalted":
            rates[cur] = 1.0
        elif (cur, "exalted") in pair_rates:
            rates[cur] = round(pair_rates[(cur, "exalted")][0], 4)

    # Bridge any missing currency via chaos or divine
    for cur in list(CURRENCY_METADATA_MAP.values()):
        if (cur, "exalted") not in pair_rates and cur != "exalted":
            if (cur, "divine") in pair_rates and "divine" in rates:
                rates[cur] = round(pair_rates[(cur, "divine")][0] * rates["divine"], 4)
            elif (cur, "chaos") in pair_rates and "chaos" in rates:
                rates[cur] = round(pair_rates[(cur, "chaos")][0] * rates["chaos"], 4)

    return {
        "ratesEx": rates,
        "exPerDiv": round(rates.get("divine", 310.0), 1),
        "exPerChaos": round(rates.get("chaos", 13.7), 2),
        "timestamp": used_ts,
        "source": "ggg_cx_api",
    }


def price_to_ex(amount: Any, currency: str | None, rates_ex: dict[str, float]) -> float:
    try:
        amt = float(amount or 0)
    except Exception:
        return 0.0
    cur = (currency or "exalted").lower()
    mult = float(rates_ex.get(cur, 1.0))
    return round(amt * mult, 2)


def _format_mod_line(mod_entry: Any) -> str:
    if isinstance(mod_entry, str):
        return clean_ggg_text(mod_entry)
    if not isinstance(mod_entry, dict):
        return ""
    flags = mod_entry.get("flags") or {}
    prefix = ""
    for flag_name, flag_val in flags.items():
        if flag_val:
            prefix += "{" + str(flag_name) + "}"
    desc = clean_ggg_text(mod_entry.get("description") or "")
    return prefix + desc


def trade_item_to_pob_raw(trade_entry: dict[str, Any]) -> tuple[str, list[str]]:
    """Convert a Trade2 fetch entry into PoB2 Item raw text (TradeQueryRequests.lua:318-448)."""
    item = trade_entry.get("item") or {}
    armour = None
    evasion = None
    es = None
    spirit = None
    charm_slots = None
    quality = None
    radius = None
    limit = None

    for prop in item.get("properties") or []:
        name = clean_ggg_text(prop.get("name") or "")
        vals = prop.get("values") or []
        val0 = vals[0][0] if vals and vals[0] else None
        if not val0:
            continue
        if name == "Armour":
            armour = str(val0)
        elif name == "Evasion Rating":
            evasion = str(val0)
        elif name == "Energy Shield":
            es = str(val0)
        elif name == "Quality":
            quality = str(val0).strip().lstrip("+").rstrip("%")
        elif name == "Spirit":
            spirit = str(val0)
        elif name == "Charm Slots":
            charm_slots = str(val0)
        elif name == "Radius":
            radius = str(val0)
        elif name == "Limited to":
            limit = str(val0)

    rarity = str(item.get("rarity") or "Rare").upper()
    raw_lines = [f"Rarity: {rarity}"]
    name_str = (item.get("name") or "").strip()
    if name_str:
        raw_lines.append(name_str)
    type_line = clean_ggg_text(item.get("typeLine") or item.get("baseType") or "")
    raw_lines.append(type_line)

    if charm_slots:
        raw_lines.append(f"Charm Slots: {charm_slots}")
    if spirit:
        raw_lines.append(f"Spirit: {spirit}")
    if armour:
        raw_lines.append(f"Armour: {armour}")
    if evasion:
        raw_lines.append(f"Evasion: {evasion}")
    if es:
        raw_lines.append(f"Energy Shield: {es}")
    if item.get("ilvl"):
        raw_lines.append(f"Item Level: {item['ilvl']}")
    if quality:
        raw_lines.append(f"Quality: {quality}")
    if item.get("sockets"):
        raw_lines.append("Sockets: " + " ".join("S" for _ in item["sockets"]))

    for req in item.get("requirements") or []:
        if clean_ggg_text(req.get("name") or "") == "Level":
            rvals = req.get("values") or []
            if rvals and rvals[0]:
                raw_lines.append(f"LevelReq: {rvals[0][0]}")

    if radius:
        raw_lines.append(f"Radius: {radius}")
    if limit:
        raw_lines.append(f"Limited to: {limit}")

    enchant_mods = item.get("enchantMods") or []
    rune_mods = item.get("runeMods") or []
    implicit_mods = item.get("implicitMods") or []
    explicit_mods = item.get("explicitMods") or []

    raw_lines.append(f"Implicits: {len(enchant_mods) + len(rune_mods) + len(implicit_mods)}")
    for ml in enchant_mods:
        line = _format_mod_line(ml)
        if line:
            raw_lines.append("{enchant}" + line)
    for ml in rune_mods:
        line = _format_mod_line(ml)
        if line:
            raw_lines.append("{enchant}{rune}" + line)
    for ml in implicit_mods:
        line = _format_mod_line(ml)
        if line:
            raw_lines.append(line)

    preview: list[str] = []
    for ml in explicit_mods:
        line = _format_mod_line(ml)
        if line:
            raw_lines.append(line)
            preview.append(re.sub(r"^(\{[^}]+\})+", "", line))

    if item.get("mirrored"):
        raw_lines.append("Mirrored")
    if item.get("doubleCorrupted"):
        raw_lines.append("Twice Corrupted")
    elif item.get("corrupted"):
        raw_lines.append("Corrupted")
    if item.get("sanctified"):
        raw_lines.append("Sanctified")

    return "\n".join(raw_lines), preview


def _respect_rate_limits(headers: Any) -> None:
    limit_hdr = headers.get("X-Rate-Limit-Ip") or ""
    state_hdr = headers.get("X-Rate-Limit-Ip-State") or ""
    if not limit_hdr or not state_hdr:
        return
    limits = [p.strip().split(":") for p in limit_hdr.split(",") if ":" in p]
    states = [p.strip().split(":") for p in state_hdr.split(",") if ":" in p]
    delay = 0.0
    for lim, st in zip(limits, states):
        try:
            max_h = int(lim[0])
            period = int(lim[1])
            cur_h = int(st[0])
            active_pen = int(st[2])
        except (IndexError, ValueError):
            continue
        if active_pen > 0:
            delay = max(delay, min(active_pen + 1, 70))
        elif period <= 20 and cur_h >= max(1, max_h - 1):
            delay = max(delay, min(period / max(max_h, 1) + 0.6, 8.0))
    if delay > 0:
        time.sleep(delay)


def _http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    cookie: str = "",
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = f"POESESSID={cookie}"
    req = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw_body = resp.read().decode("utf-8")
                _respect_rate_limits(resp.headers)
                return json.loads(raw_body)
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", "ignore")
            if exc.code == 429 and attempt < 2:
                retry_after = int(exc.headers.get("Retry-After", "10") or "10")
                if retry_after > 70:
                    raise RuntimeError(
                        f"HTTP 429 rate-limit wait too long ({retry_after}s) on {url}: {err_body}"
                    ) from exc
                wait_s = retry_after + 1
                print(f"[rate-limit] HTTP 429 waiting {wait_s}s...", flush=True)
                time.sleep(wait_s)
                continue
            raise RuntimeError(f"HTTP {exc.code} on {url}: {err_body}") from exc
    raise RuntimeError(f"HTTP request failed after retries: {url}")


def _search_and_fetch(
    realm: str,
    league: str,
    query_obj: dict[str, Any],
    sort_obj: dict[str, str],
    limit: int = 10,
    cookie: str = "",
) -> tuple[str | None, int, list[dict[str, Any]]]:
    encoded_league = urllib.parse.quote(league)
    search_url = f"https://www.pathofexile.com/api/trade2/search/{realm}/{encoded_league}"
    res = _http_json(search_url, {"query": query_obj, "sort": sort_obj}, cookie=cookie)
    sid = res.get("id")
    total = int(res.get("total", 0) or 0)
    ids = (res.get("result") or [])[: min(limit, 10)]
    if not ids or not sid:
        return sid, total, []
    time.sleep(1.6)
    fetch_url = (
        f"https://www.pathofexile.com/api/trade2/fetch/{','.join(ids)}?query={sid}"
    )
    fres = _http_json(fetch_url, payload=None, cookie=cookie)
    return sid, total, fres.get("result") or []


def _extract_top_stat_ids(
    analysis: dict[str, Any], slot_aliases: list[str], fallback_key: str
) -> list[str]:
    tqs = analysis.get("tradeQueries") or []
    for tq in tqs:
        sname = (tq.get("slotName") or "").lower()
        lbl = (tq.get("label") or "").lower()
        if any(a.lower() == sname or a.lower() in lbl for a in slot_aliases):
            qt = tq.get("queryTable") or {}
            out_ids: list[str] = []
            for grp in qt.get("stats") or []:
                if isinstance(grp, dict) and grp.get("type") == "weight":
                    sorted_f = sorted(
                        (grp.get("filters") or []),
                        key=lambda f: float((f.get("value") or {}).get("weight", 0) or 0),
                        reverse=True,
                    )
                    for f in sorted_f:
                        fid = f.get("id")
                        if fid and fid.startswith("explicit.") and fid not in out_ids:
                            out_ids.append(fid)
            if out_ids:
                return out_ids
    return list(FALLBACK_STATS.get(fallback_key, []))


def _merge_stat_ids(primary: list[str], secondary: list[str], cap: int = 8) -> list[str]:
    merged: list[str] = []
    for sid in primary + secondary:
        if sid not in merged:
            merged.append(sid)
        if len(merged) >= cap:
            break
    return merged


def _build_base_query(
    category: str,
    char_level: int,
    max_ex: int,
    min_ex: int = 0,
    extra_filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    price_f: dict[str, Any] = {"max": max(1, int(round(max_ex)))}
    if min_ex > 0 and min_ex < price_f["max"]:
        price_f["min"] = int(round(min_ex))
    filters: dict[str, Any] = {
        "type_filters": {
            "filters": {"category": {"option": category}, "rarity": {"option": "nonunique"}}
        },
        "misc_filters": {"disabled": False, "filters": {"mirrored": False}},
        "req_filters": {"disabled": False, "filters": {"lvl": {"max": int(char_level)}}},
        "trade_filters": {"filters": {"price": price_f}},
    }
    if extra_filters:
        for k, v in extra_filters.items():
            filters[k] = v
    return {
        "status": {"option": "securable"},
        "filters": filters,
        "stats": [],
    }


def _detect_current_proj_levels(analysis: dict[str, Any], slot_name: str) -> int:
    for sc in analysis.get("slotContributions") or []:
        if sc.get("slotName") == slot_name:
            for mb in sc.get("modBreakdown") or []:
                m = re.search(r"\+(\d+) to Level of all Projectile Skills", mb.get("line") or "")
                if m:
                    return int(m.group(1))
    return 0


def _needs_ammunition_for_slot(analysis: dict[str, Any], weapon_slot: str) -> bool:
    """Return True if an active non-grenade skill on this weapon set requires firing Ammunition."""
    is_swap = "Swap" in weapon_slot
    for sa in analysis.get("skillsAudit") or []:
        uses_slot = bool(sa.get("set2")) if is_swap else bool(sa.get("set1"))
        if not uses_slot:
            continue
        sname = (sa.get("skillName") or "").lower()
        if "shot" in sname or "bolt" in sname:
            return True
    return False


def _is_trarthan_cannon(entry: dict[str, Any]) -> bool:
    item = entry.get("item") or {}
    base = clean_ggg_text(item.get("baseType") or item.get("typeLine") or "")
    if "Trarthan Cannon" in base:
        return True
    for ml in item.get("implicitMods") or []:
        if "Cannot load or fire Ammunition" in clean_ggg_text(ml):
            return True
    return False


def fetch_candidates_for_slots(
    analysis: dict[str, Any],
    realm: str,
    league: str,
    rates: dict[str, Any],
    budget_div: float = 2.0,
    slot_filter: list[str] | None = None,
    max_per_slot: int = 26,
    cookie: str = "",
) -> list[dict[str, Any]]:
    """Fetch live Trade2 candidates per slot and convert them to PoB2 item format."""
    ex_per_div = float(rates.get("exPerDiv") or 310.0)
    rates_ex = rates.get("ratesEx") or dict(DEFAULT_RATES_EX)
    char = analysis.get("character") or {}
    char_level = int(char.get("level") or 90)
    budget_ex = max(10.0, float(budget_div) * ex_per_div)

    # Determine active Crossbow and replaceable Jewel slots
    weapon_slot = "Weapon 1 Swap"
    jewel_slot = "Jewel 60735"
    tqs = analysis.get("tradeQueries") or []
    for tq in tqs:
        sn = tq.get("slotName") or ""
        if sn.startswith("Weapon"):
            weapon_slot = sn
            break
    for tq in tqs:
        sn = tq.get("slotName") or ""
        if sn.startswith("Jewel "):
            jewel_slot = sn
            break

    # Define slot groups; Ring 1 and Ring 2 share one fetch pool
    pools = [
        {
            "poolName": "Ring",
            "targetSlots": ["Ring 2", "Ring 1"],
            "category": "accessory.ring",
            "budgetEx": max(budget_ex, ex_per_div * 2.5) if budget_div >= 2.5 else (min(budget_ex, max(120.0, ex_per_div * 1.0)) if budget_div <= 2.5 else budget_ex),
            "fallbackKey": "Ring",
            "aliases": ["Ring 2", "Ring 1"],
        },
        {
            "poolName": "Gloves",
            "targetSlots": ["Gloves"],
            "category": "armour.gloves",
            "budgetEx": min(budget_ex, max(150.0, ex_per_div * 1.5)) if budget_div <= 2.5 else budget_ex,
            "fallbackKey": "Gloves",
            "aliases": ["Gloves"],
        },
        {
            "poolName": "Helmet",
            "targetSlots": ["Helmet"],
            "category": "armour.helmet",
            "budgetEx": min(budget_ex, max(150.0, ex_per_div * 1.5)) if budget_div <= 2.5 else budget_ex,
            "fallbackKey": "Helmet",
            "aliases": ["Helmet"],
        },
        {
            "poolName": "Amulet",
            "targetSlots": ["Amulet"],
            "category": "accessory.amulet",
            "budgetEx": max(budget_ex, ex_per_div * 3.0) if budget_div >= 2.0 else budget_ex,
            "fallbackKey": "Amulet",
            "aliases": ["Amulet"],
        },
        {
            "poolName": "Crossbow",
            "targetSlots": [weapon_slot],
            "category": "weapon.crossbow",
            "budgetEx": max(budget_ex, ex_per_div * 4.0) if budget_div >= 2.0 else budget_ex,
            "fallbackKey": "Crossbow",
            "aliases": [weapon_slot, "Crossbow"],
        },
        {
            "poolName": "Jewel",
            "targetSlots": [jewel_slot],
            "category": "jewel",
            "budgetEx": min(budget_ex, ex_per_div * 2.5),
            "fallbackKey": "Jewel",
            "aliases": [jewel_slot, "Jewel"],
        },
        {
            "poolName": "Belt",
            "targetSlots": ["Belt"],
            "category": "accessory.belt",
            "budgetEx": min(budget_ex, max(120.0, ex_per_div * 1.0)) if budget_div <= 2.5 else budget_ex,
            "fallbackKey": "Belt",
            "aliases": ["Belt"],
        },
    ]

    if slot_filter:
        wanted_lower = {s.strip().lower() for s in slot_filter if s.strip()}
        filtered_pools = []
        for p in pools:
            kept_slots = [
                ts for ts in p["targetSlots"]
                if ts.lower() in wanted_lower or p["poolName"].lower() in wanted_lower
            ]
            if kept_slots:
                p_copy = dict(p)
                p_copy["targetSlots"] = kept_slots
                filtered_pools.append(p_copy)
        pools = filtered_pools

    all_candidates: list[dict[str, Any]] = []
    first_call = True

    def pace() -> None:
        nonlocal first_call
        if not first_call:
            time.sleep(1.6)
        first_call = False

    for pool in pools:
        pname = pool["poolName"]
        cat = pool["category"]
        max_ex = int(round(pool["budgetEx"]))
        pob_ids = _extract_top_stat_ids(analysis, pool["aliases"], pool["fallbackKey"])
        stat_ids = _merge_stat_ids(pob_ids, FALLBACK_STATS.get(pool["fallbackKey"], []), cap=7)

        raw_entries: dict[str, tuple[dict[str, Any], str | None]] = {}
        exclude_ammo_locked = (
            pname == "Crossbow" and _needs_ammunition_for_slot(analysis, weapon_slot)
        )

        def run_search(
            q_obj: dict[str, Any], sort_obj: dict[str, str], limit: int = 10
        ) -> int:
            pace()
            try:
                sid, total, items = _search_and_fetch(
                    realm, league, q_obj, sort_obj, limit=limit, cookie=cookie
                )
            except Exception as exc:
                print(f"[WARN] Trade2 search failed for {pname}: {exc}", flush=True)
                return 0
            s_url = build_trade2_search_url(realm, league, sid)
            added = 0
            for it in items:
                if exclude_ammo_locked and _is_trarthan_cannon(it):
                    continue
                iid = it.get("id")
                if iid and iid not in raw_entries:
                    raw_entries[iid] = (it, s_url)
                    added += 1
            return total if not exclude_ammo_locked else added

        # Build pool-specific complementary searches (cost-efficient + upper-tier / res-safe)
        if pname == "Ring":
            def run_ring_search(min_ex_val, stats, sort_spec, limit, fallback_stats):
                q = _build_base_query(cat, char_level, max_ex, min_ex=min_ex_val)
                q["stats"] = stats
                if run_search(q, sort_spec, limit) > 0:
                    return
                q["stats"] = fallback_stats
                run_search(q, sort_spec, limit)

            ring_full_res = [
                {"id": "explicit.stat_3372524247", "value": {"min": 20}},
                {"id": "implicit.stat_3372524247", "value": {"min": 18}},
                {"id": "explicit.stat_4220027924", "value": {"min": 20}},
                {"id": "implicit.stat_4220027924", "value": {"min": 18}},
                {"id": "explicit.stat_1671376347", "value": {"min": 20}},
                {"id": "implicit.stat_1671376347", "value": {"min": 18}},
                {"id": "explicit.stat_2901986750", "value": {"min": 10}},
                {"id": "implicit.stat_2901986750", "value": {"min": 7}},
                {"id": "explicit.stat_2923486259", "value": {"min": 15}},
                {"id": "implicit.stat_2923486259", "value": {"min": 9}},
                {"id": "explicit.stat_378817135", "value": {"min": 12}},    # Fire+Chaos
                {"id": "explicit.stat_3465022881", "value": {"min": 12}},   # Light+Chaos
                {"id": "explicit.stat_3393628375", "value": {"min": 12}},   # Cold+Chaos
            ]
            is_hi_ring = max_ex >= 700
            ring_lim = 9 if is_hi_ring else 8

            # Search A: Dual-Fire + Chaos Res Ring 2 (2 groups, <=9 filters)
            run_ring_search(
                30 if is_hi_ring else 10,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3962278098", "value": {"min": 20}},
                            {"id": "explicit.stat_2923486259", "value": {"min": 16}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 1},
                        "filters": [
                            {"id": "explicit.stat_1671376347", "value": {"min": 22}},
                            {"id": "implicit.stat_1671376347", "value": {"min": 20}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 22}},
                            {"id": "implicit.stat_3372524247", "value": {"min": 20}},
                            {"id": "explicit.stat_2901986750", "value": {"min": 12}},
                            {"id": "implicit.stat_2901986750", "value": {"min": 8}},
                        ],
                    },
                ],
                {"price": "asc"},
                ring_lim,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_2923486259", "value": {"min": 15}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 2},
                        "filters": [
                            {"id": "explicit.stat_3962278098", "value": {"min": 20}},
                            {"id": "explicit.stat_3299347043", "value": {"min": 70}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 20}},
                            {"id": "implicit.stat_3372524247", "value": {"min": 20}},
                            {"id": "explicit.stat_1671376347", "value": {"min": 22}},
                            {"id": "implicit.stat_1671376347", "value": {"min": 20}},
                            {"id": "explicit.stat_2901986750", "value": {"min": 12}},
                        ],
                    },
                ],
            )

            # Search B: Drop-in Safe Chaos+Light+Fire Ring 2 (2 groups, <=9 filters)
            run_ring_search(
                25 if is_hi_ring else 10,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_2923486259", "value": {"min": 16}},
                            {"id": "explicit.stat_1671376347", "value": {"min": 22}},
                            {"id": "explicit.stat_1573130764"},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 1},
                        "filters": [
                            {"id": "explicit.stat_3372524247", "value": {"min": 22}},
                            {"id": "implicit.stat_3372524247", "value": {"min": 20}},
                            {"id": "explicit.stat_2901986750", "value": {"min": 12}},
                            {"id": "implicit.stat_2901986750", "value": {"min": 8}},
                            {"id": "explicit.stat_3962278098", "value": {"min": 22}},
                            {"id": "explicit.stat_3299347043", "value": {"min": 75}},
                        ],
                    },
                ],
                {"price": "asc"},
                ring_lim,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_2923486259", "value": {"min": 16}},
                            {"id": "explicit.stat_3962278098", "value": {"min": 22}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 2},
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3299347043", "value": {"min": 70}},
                            {"id": "explicit.stat_1671376347", "value": {"min": 22}},
                            {"id": "implicit.stat_1671376347", "value": {"min": 20}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 22}},
                            {"id": "implicit.stat_3372524247", "value": {"min": 20}},
                            {"id": "explicit.stat_2901986750", "value": {"min": 12}},
                        ],
                    },
                ],
            )

            # Search C: Drop-in Safe Cold+Dual-Fire Ring 1 (2 groups, <=9 filters)
            run_ring_search(
                25 if is_hi_ring else 10,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_4220027924", "value": {"min": 28}},
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3962278098", "value": {"min": 20}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 1},
                        "filters": [
                            {"id": "explicit.stat_2901986750", "value": {"min": 12}},
                            {"id": "implicit.stat_2901986750", "value": {"min": 8}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 20}},
                            {"id": "implicit.stat_2923486259", "value": {"min": 9}},
                            {"id": "explicit.stat_2923486259", "value": {"min": 12}},
                            {"id": "explicit.stat_3299347043", "value": {"min": 75}},
                        ],
                    },
                ],
                {"price": "asc"},
                ring_lim,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_4220027924", "value": {"min": 28}},
                            {"id": "explicit.stat_2901986750", "value": {"min": 12}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 2},
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3962278098", "value": {"min": 20}},
                            {"id": "explicit.stat_3299347043", "value": {"min": 75}},
                            {"id": "explicit.stat_2923486259", "value": {"min": 10}},
                            {"id": "implicit.stat_2923486259", "value": {"min": 9}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 20}},
                        ],
                    },
                ],
            )

            # Search D: Upper-Tier 1.5-5 Div GG Rings (2 groups, price desc)
            run_ring_search(
                max(250, int(max_ex * 0.25)) if is_hi_ring else max(25, int(max_ex * 0.25)),
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3962278098", "value": {"min": 24}},
                            {"id": "explicit.stat_3299347043", "value": {"min": 75}},
                        ],
                    },
                    {"type": "count", "value": {"min": 2}, "filters": ring_full_res},
                ],
                {"price": "desc"},
                ring_lim,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3299347043", "value": {"min": 75}},
                        ],
                    },
                    {"type": "count", "value": {"min": 2}, "filters": ring_full_res},
                ],
            )

        def run_armor_search(ar_min, req_sockets, min_ex_val, stats, sort_spec, limit, relax_fn):
            q = _build_base_query(
                cat,
                char_level,
                max_ex,
                min_ex=min_ex_val,
                extra_filters={
                    "equipment_filters": {
                        "disabled": False,
                        "filters": {"ar": {"min": ar_min}, "rune_sockets": {"min": req_sockets}},
                    }
                },
            )
            q["stats"] = stats
            if run_search(q, sort_spec, limit) > 0:
                return
            relax_fn(q)
            if run_search(q, sort_spec, limit) == 0 and req_sockets > 1:
                q["filters"]["equipment_filters"]["filters"]["rune_sockets"]["min"] = 1
                run_search(q, sort_spec, limit)

        is_leapfrog = max_ex >= 700
        req_sockets = 2 if is_leapfrog else 1
        base_min_ex = 50 if is_leapfrog else 10
        mid_min_ex = 120 if is_leapfrog else 10
        top_min_ex = max(250, int(max_ex * 0.22)) if is_leapfrog else max(30, int(max_ex * 0.2))

        if pname == "Gloves":
            glove_flat_adds = [
                {"id": "explicit.stat_4067062424"},  # Cold to Attacks
                {"id": "explicit.stat_1754445556"},  # Lightning to Attacks
                {"id": "explicit.stat_3032590688"},  # Phys to Attacks
            ]
            glove_opt_pool = [
                {"id": "explicit.stat_3299347043", "value": {"min": 90}},   # Life
                {"id": "explicit.stat_3261801346", "value": {"min": 18}},   # Dex
                {"id": "explicit.stat_3362812763", "value": {"min": 20}},   # Armour also applies to Ele
                {"id": "explicit.stat_2923486259", "value": {"min": 15}},   # Chaos Res
                *glove_flat_adds,
            ]
            glove_full_pool = [
                {"id": "explicit.stat_3362812763", "value": {"min": 20}},
                {"id": "explicit.stat_4220027924", "value": {"min": 28}},
                {"id": "explicit.stat_3372524247", "value": {"min": 28}},
                {"id": "explicit.stat_1671376347", "value": {"min": 28}},
                {"id": "explicit.stat_2923486259", "value": {"min": 15}},
                {"id": "explicit.stat_3261801346", "value": {"min": 18}},
                {"id": "explicit.stat_378817135", "value": {"min": 12}},    # Fire+Chaos
                {"id": "explicit.stat_3465022881", "value": {"min": 12}},   # Light+Chaos
                {"id": "explicit.stat_3393628375", "value": {"min": 12}},   # Cold+Chaos
                *glove_flat_adds,
            ]

            def relax_glove_a(q):
                q["filters"]["equipment_filters"]["filters"]["ar"]["min"] = 100
                q["stats"][0]["filters"][1]["value"]["min"] = 22
                q["stats"][0]["filters"][2]["value"]["min"] = 22

            def relax_glove_b(q):
                q["filters"]["equipment_filters"]["filters"]["ar"]["min"] = 120
                q["stats"][0]["filters"][1]["value"]["min"] = 85

            def relax_glove_c(q):
                q["filters"]["equipment_filters"]["filters"]["ar"]["min"] = 120
                q["stats"][0]["filters"][1]["value"]["min"] = 80 if is_leapfrog else 20

            # Search A: Drop-in Safe 2S Tank+DPS Gloves preserving Fire+Cold Res + Armour + Fire Attack Dmg
            run_armor_search(
                200 if is_leapfrog else 150,
                req_sockets,
                base_min_ex,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3372524247", "value": {"min": 28}},
                            {"id": "explicit.stat_4220027924", "value": {"min": 28}},
                        ],
                    },
                    {"type": "count", "value": {"min": 1}, "filters": glove_opt_pool},
                ],
                {"price": "asc"},
                8 if is_leapfrog else 10,
                relax_glove_a,
            )

            # Search B: High-Armour 2S + Life >= 100 + Fire Dmg + Res/Dex/Armour-to-Ele Gloves
            run_armor_search(
                200 if is_leapfrog else 180,
                req_sockets,
                mid_min_ex,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3299347043", "value": {"min": 100}},
                        ],
                    },
                    {"type": "count", "value": {"min": 2}, "filters": glove_full_pool},
                ],
                {"price": "asc"},
                9 if is_leapfrog else 10,
                relax_glove_b,
            )

            # Search C: Upper-tier Endgame 1-5 Div Leapfrog Gloves
            run_armor_search(
                220 if is_leapfrog else 150,
                req_sockets,
                top_min_ex,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_1573130764"},
                            {"id": "explicit.stat_3299347043", "value": {"min": 100}}
                            if is_leapfrog
                            else {"id": "explicit.stat_4220027924", "value": {"min": 25}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 2},
                        "filters": [
                            {"id": "explicit.stat_3362812763", "value": {"min": 22}},
                            {"id": "explicit.stat_4220027924", "value": {"min": 28}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 28}},
                            {"id": "explicit.stat_1671376347", "value": {"min": 28}},
                            {"id": "explicit.stat_3261801346", "value": {"min": 18}},
                            {"id": "explicit.stat_2923486259", "value": {"min": 15}},
                            *glove_flat_adds,
                        ],
                    },
                ],
                {"price": "desc"},
                9 if is_leapfrog else 10,
                relax_glove_c,
            )

        elif pname == "Helmet":
            dual_chaos_helm = [
                {"id": "explicit.stat_378817135", "value": {"min": 12}},    # Fire+Chaos
                {"id": "explicit.stat_3465022881", "value": {"min": 12}},   # Light+Chaos
                {"id": "explicit.stat_3393628375", "value": {"min": 12}},   # Cold+Chaos
            ]

            def relax_helm_a(q):
                q["filters"]["equipment_filters"]["filters"]["ar"]["min"] = 280
                q["stats"][0]["filters"][1]["value"]["min"] = 24
                q["stats"][0]["filters"][2]["value"]["min"] = 24

            def relax_helm_b(q):
                q["filters"]["equipment_filters"]["filters"]["ar"]["min"] = 260
                q["stats"][0]["filters"][1]["value"]["min"] = 18
                q["stats"][1]["value"]["min"] = 1

            def relax_helm_c(q):
                q["filters"]["equipment_filters"]["filters"]["ar"]["min"] = 320
                q["stats"][0]["filters"][1]["value"]["min"] = 90

            # Search A: Drop-in Safe 2S High-Armour + Int + Fire/Light Res + Life/Chaos/Armour-to-Ele
            run_armor_search(
                420 if is_leapfrog else 350,
                req_sockets,
                base_min_ex,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_328541901", "value": {"min": 25}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 30}},
                            {"id": "explicit.stat_1671376347", "value": {"min": 28}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 1},
                        "filters": [
                            {"id": "explicit.stat_3299347043", "value": {"min": 110}},
                            {"id": "explicit.stat_3362812763", "value": {"min": 20}},
                            {"id": "explicit.stat_2923486259", "value": {"min": 18}},
                            {"id": "explicit.stat_4220027924", "value": {"min": 20}},
                            *dual_chaos_helm,
                        ],
                    },
                ],
                {"price": "asc"},
                8 if is_leapfrog else 10,
                relax_helm_a,
            )

            # Search B: Endgame 2S Armour + Armour also applies to Elemental Damage + Int + Life/Res
            run_armor_search(
                420 if is_leapfrog else 350,
                req_sockets,
                mid_min_ex,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_328541901", "value": {"min": 24}},
                            {"id": "explicit.stat_3362812763", "value": {"min": 25}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 2},
                        "filters": [
                            {"id": "explicit.stat_3299347043", "value": {"min": 100}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 28}},
                            {"id": "explicit.stat_1671376347", "value": {"min": 28}},
                            {"id": "explicit.stat_4220027924", "value": {"min": 25}},
                            {"id": "explicit.stat_2923486259", "value": {"min": 15}},
                            *dual_chaos_helm,
                        ],
                    },
                ],
                {"price": "asc"},
                9 if is_leapfrog else 10,
                relax_helm_b,
            )

            # Search C: Upper-tier Endgame 1-5 Div Leapfrog Tank Helmet
            run_armor_search(
                520 if is_leapfrog else 450,
                req_sockets,
                top_min_ex,
                [
                    {
                        "type": "and",
                        "filters": [
                            {"id": "explicit.stat_328541901", "value": {"min": 24}},
                            {"id": "explicit.stat_3299347043", "value": {"min": 110}},
                        ],
                    },
                    {
                        "type": "count",
                        "value": {"min": 2},
                        "filters": [
                            {"id": "explicit.stat_3362812763", "value": {"min": 25}},
                            {"id": "explicit.stat_3372524247", "value": {"min": 30}},
                            {"id": "explicit.stat_1671376347", "value": {"min": 30}},
                            {"id": "explicit.stat_4220027924", "value": {"min": 25}},
                            {"id": "explicit.stat_2923486259", "value": {"min": 18}},
                            {"id": "explicit.stat_378817135", "value": {"min": 14}},
                            {"id": "explicit.stat_3465022881", "value": {"min": 14}},
                            {"id": "explicit.stat_3393628375", "value": {"min": 14}},
                        ],
                    },
                ],
                {"price": "desc"},
                9 if is_leapfrog else 10,
                relax_helm_c,
            )

        elif pname == "Amulet":
            proj_lvl = max(3, _detect_current_proj_levels(analysis, "Amulet"))
            amu_rest = [s for s in FALLBACK_STATS["Amulet"] if s != "explicit.stat_1202301673"]
            q_a = _build_base_query(cat, char_level, max_ex)
            q_a["stats"] = [
                {"type": "and", "filters": [{"id": "explicit.stat_1202301673", "value": {"min": proj_lvl}}]},
                {"type": "count", "value": {"min": 2}, "filters": [{"id": s} for s in amu_rest]},
            ]
            if run_search(q_a, {"price": "asc"}, 10) == 0:
                q_a["stats"][1]["value"]["min"] = 1
                run_search(q_a, {"price": "asc"}, 10)

            q_b = _build_base_query(cat, char_level, max_ex, min_ex=max(30, int(max_ex * 0.25)))
            q_b["stats"] = [
                {"type": "and", "filters": [{"id": "explicit.stat_1202301673", "value": {"min": proj_lvl}}]},
                {"type": "count", "value": {"min": 2}, "filters": [{"id": s} for s in amu_rest]},
            ]
            run_search(q_b, {"price": "desc"}, 10)

        elif pname == "Crossbow":
            proj_lvl = max(4, _detect_current_proj_levels(analysis, weapon_slot))
            xbow_dps_stats = [
                "explicit.stat_709508406",   # Adds # to # Fire Damage
                "explicit.stat_3015669065",  # Gain #% of Damage as Extra Fire Damage
                "explicit.stat_3336890334",  # Adds # to # Lightning Damage
                "explicit.stat_1037193709",  # Adds # to # Cold Damage
                "explicit.stat_3131442032",  # #% increased Grenade Damage
                "explicit.stat_387439868",   # #% increased Elemental Damage with Attacks
                "explicit.stat_1509134228",  # #% increased Physical Damage
            ]
            # Search A: +5+ Projectile Skills + dps >= 360 + 2 sockets
            q_a = _build_base_query(
                cat,
                char_level,
                max_ex,
                min_ex=20,
                extra_filters={"equipment_filters": {"disabled": False, "filters": {"dps": {"min": 360}, "rune_sockets": {"min": 2}}}},
            )
            q_a["stats"] = [
                {"type": "and", "filters": [{"id": "explicit.stat_1202301673", "value": {"min": max(5, proj_lvl + 1)}}]},
            ]
            if run_search(q_a, {"price": "asc"}, 10) == 0:
                q_a["filters"]["equipment_filters"]["filters"]["dps"]["min"] = 280
                run_search(q_a, {"price": "asc"}, 10)

            # Search B: +4+ Projectile Skills + high weapon DPS >= 520 + 2 sockets + DPS mod
            q_b = _build_base_query(
                cat,
                char_level,
                max_ex,
                min_ex=20,
                extra_filters={"equipment_filters": {"disabled": False, "filters": {"dps": {"min": 520}, "rune_sockets": {"min": 2}}}},
            )
            q_b["stats"] = [
                {"type": "and", "filters": [{"id": "explicit.stat_1202301673", "value": {"min": proj_lvl}}]},
                {"type": "count", "value": {"min": 1}, "filters": [{"id": s} for s in xbow_dps_stats]},
            ]
            if run_search(q_b, {"price": "asc"}, 10) == 0:
                q_b["filters"]["equipment_filters"]["filters"]["dps"]["min"] = 440
                run_search(q_b, {"price": "asc"}, 10)

            # Search C: Upper-tier Endgame Crossbow (dps >= 480 + 2 sockets)
            q_c = _build_base_query(
                cat,
                char_level,
                max_ex,
                min_ex=max(100, int(max_ex * 0.25)),
                extra_filters={"equipment_filters": {"disabled": False, "filters": {"dps": {"min": 480}, "rune_sockets": {"min": 2}}}},
            )
            q_c["stats"] = [
                {"type": "and", "filters": [{"id": "explicit.stat_1202301673", "value": {"min": proj_lvl}}]},
                {"type": "count", "value": {"min": 1}, "filters": [{"id": s} for s in xbow_dps_stats]},
            ]
            if run_search(q_c, {"price": "desc"}, 10) == 0:
                q_c["filters"]["equipment_filters"]["filters"]["dps"]["min"] = 380
                run_search(q_c, {"price": "desc"}, 10)

        elif pname == "Jewel":
            jewel_filters = [{"id": s} for s in FALLBACK_STATS["Jewel"]]
            # Search A: Affordable 3-4 mod DPS Jewel
            q_a = _build_base_query(cat, char_level, max_ex, min_ex=10)
            q_a["stats"] = [{"type": "count", "value": {"min": 3}, "filters": jewel_filters}]
            if run_search(q_a, {"price": "asc"}, 10) == 0:
                q_a["stats"][0]["value"]["min"] = 2
                run_search(q_a, {"price": "asc"}, 10)

            # Search B: High-tier 4-mod DPS Jewel
            q_b = _build_base_query(cat, char_level, max_ex, min_ex=max(30, int(max_ex * 0.2)))
            q_b["stats"] = [{"type": "count", "value": {"min": 4}, "filters": jewel_filters}]
            if run_search(q_b, {"price": "desc"}, 10) == 0:
                q_b["stats"][0]["value"]["min"] = 3
                run_search(q_b, {"price": "desc"}, 10)

        else:
            # Belt or generic slot (avoid 1-Ex campaign belts)
            belt_filters = [
                {"id": "explicit.stat_3299347043", "value": {"min": 70}},
                {"id": "explicit.stat_1671376347", "value": {"min": 20}},
                {"id": "explicit.stat_3372524247", "value": {"min": 20}},
                {"id": "explicit.stat_4220027924", "value": {"min": 20}},
                {"id": "explicit.stat_2923486259", "value": {"min": 15}},
                {"id": "explicit.stat_4080418644", "value": {"min": 20}},
            ]
            q_a = _build_base_query(cat, char_level, max_ex, min_ex=5)
            q_a["stats"] = [{"type": "count", "value": {"min": 3}, "filters": belt_filters}]
            if run_search(q_a, {"price": "asc"}, 10) == 0:
                q_a["stats"][0]["value"]["min"] = 2
                run_search(q_a, {"price": "asc"}, 10)

            q_b = _build_base_query(cat, char_level, max_ex, min_ex=max(15, int(max_ex * 0.2)))
            q_b["stats"] = [{"type": "count", "value": {"min": 3}, "filters": belt_filters}]
            if run_search(q_b, {"price": "desc"}, 10) == 0:
                q_b["stats"][0]["value"]["min"] = 2
                run_search(q_b, {"price": "desc"}, 10)

        # Materialize candidate records for every target slot in this pool
        pool_records: list[dict[str, Any]] = []
        for iid, (entry, s_url) in list(raw_entries.items())[:max_per_slot]:
            raw_text, preview = trade_item_to_pob_raw(entry)
            listing = entry.get("listing") or {}
            price_obj = listing.get("price") or {}
            amt = price_obj.get("amount") or 0
            cur = price_obj.get("currency") or "exalted"
            p_ex = price_to_ex(amt, cur, rates_ex)
            p_div = round(p_ex / ex_per_div, 3) if ex_per_div > 0 else 0.0
            account = (listing.get("account") or {}).get("name") or ""
            item_obj = entry.get("item") or {}
            item_name = (item_obj.get("name") or "").strip()
            base_type = clean_ggg_text(item_obj.get("baseType") or item_obj.get("typeLine") or "")
            display_name = f"{item_name}, {base_type}" if item_name else base_type
            direct_url = (
                build_direct_item_url(realm, league, cat, account, base_type)
                if account
                else s_url
            )
            pool_records.append(
                {
                    "id": iid,
                    "poolName": pname,
                    "category": cat,
                    "displayName": display_name,
                    "baseType": base_type,
                    "ilvl": item_obj.get("ilvl"),
                    "priceAmount": amt,
                    "priceCurrency": cur,
                    "priceEx": p_ex,
                    "priceDiv": p_div,
                    "seller": account,
                    "directUrl": direct_url,
                    "searchUrl": s_url,
                    "modsPreview": preview,
                    "rawText": raw_text,
                }
            )

        for target_slot in pool["targetSlots"]:
            for rec in pool_records:
                rec_copy = copy.deepcopy(rec)
                rec_copy["slotName"] = target_slot
                all_candidates.append(rec_copy)

    return all_candidates
