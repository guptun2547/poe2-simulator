#!/usr/bin/env python3
"""Headless Path of Building (PoE2) Build Analyzer & Upgrade Advisor CLI."""

from __future__ import annotations

import argparse
import base64
import copy
import gzip
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any

import trade_api

ROOT_DIR = Path(__file__).resolve().parent
POB_SRC_DIR = ROOT_DIR / "vendor" / "PathOfBuilding-PoE2" / "src"
SHIMS_DIR = ROOT_DIR / "shims"
SCANNER_LUA = ROOT_DIR / "pob_scanner.lua"
EVAL_LUA = ROOT_DIR / "pob_eval_items.lua"
LUAJIT_BIN = "/opt/homebrew/bin/luajit"


def extract_remote_pob_url(source: str) -> str | None:
    s = source.strip()
    m_pobb = re.search(r"https?://(?:www\.)?pobb\.in/([A-Za-z0-9_-]+)", s)
    if m_pobb:
        return f"https://pobb.in/{m_pobb.group(1)}/raw"
    m_ninja = re.search(r"https?://(?:www\.)?poe\.ninja/poe2/pob/(?:raw/)?([A-Za-z0-9_-]+)", s)
    if m_ninja:
        return f"https://poe.ninja/poe2/pob/raw/{m_ninja.group(1)}"
    return None


def decode_pob_code(code: str) -> str:
    cleaned = code.strip().replace("-", "+").replace("_", "/")
    cleaned += "=" * ((4 - len(cleaned) % 4) % 4)
    raw_bytes = base64.b64decode(cleaned)
    return zlib.decompress(raw_bytes).decode("utf-8")


def load_build_xml(source: str, xml_out_path: Path) -> str:
    source_stripped = source.strip()
    remote_url = extract_remote_pob_url(source_stripped)
    if remote_url:
        req = urllib.request.Request(remote_url, headers={"User-Agent": "PoB2-Advisor/2.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            code = resp.read().decode("utf-8").strip()
        xml_str = code if code.startswith("<") else decode_pob_code(code)
    elif len(source_stripped) < 1024 and Path(source_stripped).is_file():
        text = Path(source_stripped).read_text(encoding="utf-8").strip()
        if text.startswith("<"):
            xml_str = text
        else:
            xml_str = decode_pob_code(text)
    elif source_stripped.startswith("<"):
        xml_str = source_stripped
    else:
        xml_str = decode_pob_code(source_stripped)

    xml_out_path.parent.mkdir(parents=True, exist_ok=True)
    xml_out_path.write_text(xml_str, encoding="utf-8")
    return xml_str


def run_lua_scanner(xml_path: Path, json_path: Path, options_path: Path) -> dict[str, Any]:
    if not POB_SRC_DIR.is_dir():
        raise RuntimeError(f"PoB2 source not found at {POB_SRC_DIR}")
    if not Path(LUAJIT_BIN).exists():
        raise RuntimeError(f"luajit not found at {LUAJIT_BIN}")

    lua_path = ";".join(
        [
            str(SHIMS_DIR / "?.lua"),
            "../runtime/lua/?.lua",
            "../runtime/lua/?/init.lua",
            "./?.lua",
        ]
    )
    env = os.environ.copy()
    env["LUA_PATH"] = lua_path

    cmd = [
        LUAJIT_BIN,
        str(SCANNER_LUA),
        str(xml_path.resolve()),
        str(json_path.resolve()),
        str(options_path.resolve()),
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(POB_SRC_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"pob_scanner.lua failed (exit {proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if not json_path.is_file():
        raise RuntimeError(f"Scanner did not write output JSON: {json_path}")
    return json.loads(json_path.read_text(encoding="utf-8"))


def normalize_trade_query(query_table: dict[str, Any]) -> dict[str, Any]:
    q = copy.deepcopy(query_table)
    stats = q.get("stats") or []
    for grp in stats:
        if isinstance(grp, dict) and grp.get("type") == "weight":
            filters = grp.get("filters") or []
            weights = [
                abs(float(f.get("value", {}).get("weight", 0)))
                for f in filters
                if isinstance(f, dict)
            ]
            top_w = max(weights) if weights else 0.0
            val = grp.setdefault("value", {})
            cur_min = val.get("min")
            if cur_min is None or (isinstance(cur_min, (int, float)) and cur_min <= 0):
                if top_w > 0:
                    val["min"] = round(top_w * 8.0, 2)
                else:
                    val.pop("min", None)
            elif isinstance(cur_min, (int, float)):
                val["min"] = round(float(cur_min), 2)
    return q


def run_lua_eval(
    xml_path: Path, cand_path: Path, eval_path: Path, options_path: Path
) -> list[dict[str, Any]]:
    lua_path = ";".join(
        [
            str(SHIMS_DIR / "?.lua"),
            "../runtime/lua/?.lua",
            "../runtime/lua/?/init.lua",
            "./?.lua",
        ]
    )
    env = os.environ.copy()
    env["LUA_PATH"] = lua_path

    cmd = [
        LUAJIT_BIN,
        str(EVAL_LUA),
        str(xml_path.resolve()),
        str(cand_path.resolve()),
        str(eval_path.resolve()),
        str(options_path.resolve()),
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(POB_SRC_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"pob_eval_items.lua failed (exit {proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if not eval_path.is_file():
        raise RuntimeError(f"Evaluator did not write output JSON: {eval_path}")
    return json.loads(eval_path.read_text(encoding="utf-8"))


def evaluate_and_rank_market(
    analysis: dict[str, Any],
    candidates: list[dict[str, Any]],
    eval_rows: list[dict[str, Any]],
    rates: dict[str, Any],
    mode: str = "balanced",
) -> None:
    ex_per_div = float(rates.get("exPerDiv") or 310.0)
    eval_by_key = {(r.get("id"), r.get("slotName")): r for r in eval_rows}

    parsed_ok = 0
    parse_failures: list[dict[str, Any]] = []
    by_slot: dict[str, list[dict[str, Any]]] = {}

    for cand in candidates:
        key = (cand.get("id"), cand.get("slotName"))
        ev = eval_by_key.get(key) or {}
        merged = dict(cand)
        merged.pop("rawText", None)
        merged.update(ev)

        if not merged.get("parsedOk"):
            parse_failures.append(
                {
                    "slotName": merged.get("slotName"),
                    "displayName": merged.get("displayName"),
                    "error": merged.get("parseError") or "unknown",
                }
            )
            continue

        if merged.get("slotName") == "Weapon 1 Swap" and merged.get("cannotFireAmmo"):
            # Skip Trarthan Cannons on Set 2 when Incendiary Shot uses Set 2 ammunition
            has_set2_ammo_skill = any(
                bool(sa.get("set2"))
                and ("shot" in (sa.get("skillName") or "").lower() or "bolt" in (sa.get("skillName") or "").lower())
                for sa in (analysis.get("skillsAudit") or [])
            )
            if has_set2_ammo_skill:
                continue

        parsed_ok += 1
        p_ex = float(merged.get("priceEx") or 0.0)
        p_div = p_ex / ex_per_div if ex_per_div > 0 else 0.0
        merged["priceDiv"] = round(p_div, 3)

        d_dps = float(
            merged.get("dPrimaryMetric")
            if merged.get("dPrimaryMetric") is not None
            else (merged.get("dWithIgniteDPS") or 0.0)
        )
        d_inc = float(merged.get("dIncendiaryWithIgniteDPS") or 0.0)
        d_ehp = float(merged.get("dTotalEHP") or 0.0)
        d_phys = float(merged.get("dPhysMaxHit") or 0.0)
        d_fire = float(merged.get("dFireMaxHit") or 0.0)
        d_chaos = float(merged.get("dChaosMaxHit") or 0.0)
        eff_div = max(p_div, 0.05)

        merged["dpsPerDiv"] = round(d_dps / eff_div, 1)
        merged["ehpPerDiv"] = round(d_ehp / eff_div, 1)

        sname = merged.get("slotName") or ""
        is_def_slot = sname in ("Helmet", "Body Armour", "Belt", "Boots")
        if mode == "tank":
            combined = 1.5 * d_ehp + 0.9 * d_phys + 0.6 * d_fire + 0.5 * d_chaos + 0.4 * d_dps
        elif mode == "dps":
            combined = d_dps + 0.35 * d_inc + 0.35 * d_ehp
        else:
            if is_def_slot:
                combined = (
                    1.0 * d_ehp
                    + 0.65 * d_phys
                    + 0.45 * d_fire
                    + 0.35 * d_chaos
                    + 1.0 * d_dps
                    + 0.25 * d_inc
                )
            else:
                combined = (
                    1.0 * d_dps
                    + 0.30 * d_inc
                    + 0.85 * d_ehp
                    + 0.45 * d_phys
                    + 0.30 * d_fire
                    + 0.25 * d_chaos
                )
            if d_ehp < -4.0 or d_phys < -4.0:
                combined = combined * 0.55 if combined > 0 else combined - 3.0
        merged["combinedGain"] = round(combined, 2)

        if mode in ("balanced", "tank"):
            is_upgrade = (
                (d_dps > 0.2 and d_ehp >= -3.5)
                or (d_ehp > 2.0 and d_dps >= -1.0)
                or (d_phys > 2.0 and d_ehp > 0.5 and d_dps >= -1.0)
                or (d_chaos > 10.0 and d_ehp >= 0.0 and d_dps >= -1.0)
            )
        else:
            is_upgrade = (
                d_dps > 0.2
                or (d_ehp > 3.0 and d_dps >= -0.5)
                or (d_inc > 2.0 and d_dps >= -0.5)
            )
        merged["isUpgrade"] = is_upgrade
        merged["evalMode"] = mode
        has_hazards = bool(merged.get("hazards"))
        safe = bool(merged.get("dropInSafe")) and not has_hazards
        merged["dropInSafe"] = safe
        roi_denom = max(p_div, 0.12)
        raw_roi = combined / roi_denom
        merged["roiScore"] = round(raw_roi if safe else raw_roi * 0.45, 2)

        by_slot.setdefault(sname, []).append(merged)

    ranked_by_slot: dict[str, list[dict[str, Any]]] = {}
    all_upgrades: list[dict[str, Any]] = []

    for slot_name, items in by_slot.items():
        # Prefer actual upgrades, sorted by roiScore then combinedGain
        items.sort(
            key=lambda x: (
                1 if x.get("isUpgrade") else 0,
                1 if x.get("dropInSafe") else 0,
                float(x.get("roiScore") or 0.0),
                float(x.get("combinedGain") or 0.0),
            ),
            reverse=True,
        )
        ranked_by_slot[slot_name] = items[:6]
        for x in items:
            if x.get("isUpgrade"):
                all_upgrades.append(x)

    # Deduplicate Ring 1/Ring 2 by item id for global Top-10 ROI shopping list
    all_upgrades.sort(
        key=lambda x: (
            1 if x.get("dropInSafe") else 0,
            float(x.get("roiScore") or 0.0),
            float(x.get("combinedGain") or 0.0),
        ),
        reverse=True,
    )
    seen_ids: set[str] = set()
    top_global: list[dict[str, Any]] = []
    for item in all_upgrades:
        iid = str(item.get("id") or "")
        if iid in seen_ids:
            continue
        seen_ids.add(iid)
        top_global.append(item)
        if len(top_global) >= 12:
            break

    analysis["currencyRates"] = rates
    analysis["marketEvalStats"] = {
        "totalCandidates": len(candidates),
        "parsedOk": parsed_ok,
        "parseFailureCount": len(parse_failures),
        "parseFailures": parse_failures[:10],
    }
    analysis["marketUpgrades"] = ranked_by_slot
    analysis["topRoiShoppingList"] = top_global


def encode_trade2_slug(query_table: dict[str, Any]) -> str:
    payload = json.dumps(query_table, separators=(",", ":")).encode("utf-8")
    gz = gzip.compress(payload, mtime=0)
    return base64.urlsafe_b64encode(gz).decode("ascii").rstrip("=")


def encode_trade2_slug_url(
    realm: str, league: str, query_table: dict[str, Any]
) -> str:
    encoded_league = urllib.parse.quote(league)
    slug = encode_trade2_slug(query_table)
    return f"https://www.pathofexile.com/trade2/search/{realm}/{encoded_league}/{slug}"


def build_count_fallback_query(
    query_table: dict[str, Any], top_n: int = 5, min_count: int = 2
) -> dict[str, Any]:
    q = copy.deepcopy(query_table)
    weight_filters: list[dict[str, Any]] = []
    for grp in q.get("stats") or []:
        if isinstance(grp, dict) and grp.get("type") == "weight":
            for f in grp.get("filters") or []:
                if isinstance(f, dict) and f.get("id"):
                    w = float((f.get("value") or {}).get("weight", 0) or 0)
                    if w > 0:
                        weight_filters.append({"id": f["id"], "w": w})
    weight_filters.sort(key=lambda x: x["w"], reverse=True)
    chosen = [{"id": x["id"]} for x in weight_filters[:top_n]]
    if chosen:
        q["stats"] = [
            {
                "type": "count",
                "value": {"min": min(min_count, len(chosen))},
                "filters": chosen,
            }
        ]
    else:
        q["stats"] = []
    return q


def post_trade_search(
    realm: str, league: str, query_table: dict[str, Any]
) -> dict[str, Any]:
    encoded_league = urllib.parse.quote(league)
    api_url = f"https://www.pathofexile.com/api/trade2/search/{realm}/{encoded_league}"
    normalized_weighted = normalize_trade_query(query_table)
    weighted_url = encode_trade2_slug_url(realm, league, normalized_weighted)

    poesessid = os.environ.get("POESESSID", "").strip()

    def _send(payload_query: dict[str, Any], sort_obj: dict[str, str], cookie: str = "") -> dict[str, Any]:
        body = json.dumps({"query": payload_query, "sort": sort_obj}).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "OAuth pob2-advisor/1.0 (contact: local-cli)",
        }
        if cookie:
            headers["Cookie"] = f"POESESSID={cookie}"
        req = urllib.request.Request(api_url, data=body, headers=headers, method="POST")
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", "ignore")
                if exc.code == 429 and attempt == 0:
                    retry_after = int(exc.headers.get("Retry-After", "5") or "5")
                    time.sleep(min(max(retry_after, 2), 15))
                    continue
                raise RuntimeError(f"HTTP {exc.code}: {err_body}") from exc
        raise RuntimeError("Trade search failed after retry")

    if poesessid:
        res = _send(normalized_weighted, {"statgroup.0": "desc"}, cookie=poesessid)
        total = int(res.get("total", 0) or 0)
        if total == 0:
            q2 = copy.deepcopy(normalized_weighted)
            for grp in q2.get("stats") or []:
                if isinstance(grp, dict) and grp.get("type") == "weight":
                    val = grp.get("value") or {}
                    if isinstance(val.get("min"), (int, float)) and val["min"] > 0:
                        val["min"] = round(val["min"] * 0.55, 2)
            time.sleep(1.5)
            res = _send(q2, {"statgroup.0": "desc"}, cookie=poesessid)
            total = int(res.get("total", 0) or 0)
        search_id = res.get("id")
        auth_url = (
            f"https://www.pathofexile.com/trade2/search/{realm}/{encoded_league}/{search_id}"
            if search_id
            else weighted_url
        )
        return {
            "searchId": search_id,
            "total": total,
            "weightedUrl": auth_url,
            "countUrl": None,
            "tradeUrl": auth_url,
        }

    # Unauthenticated default: verified count-based search on top 5 weighted stats
    q_count = build_count_fallback_query(normalized_weighted, top_n=5, min_count=2)
    res = _send(q_count, {"price": "asc"})
    total = int(res.get("total", 0) or 0)
    if total == 0:
        q_count1 = build_count_fallback_query(normalized_weighted, top_n=5, min_count=1)
        time.sleep(1.5)
        res = _send(q_count1, {"price": "asc"})
        total = int(res.get("total", 0) or 0)

    search_id = res.get("id")
    count_url = (
        f"https://www.pathofexile.com/trade2/search/{realm}/{encoded_league}/{search_id}"
        if search_id
        else None
    )
    return {
        "searchId": search_id,
        "total": total,
        "weightedUrl": weighted_url,
        "countUrl": count_url,
        "tradeUrl": count_url or weighted_url,
    }


def resolve_all_trade_queries(
    analysis: dict[str, Any],
    realm: str,
    league: str,
    live_api: bool = True,
    slot_search_urls: dict[str, str] | None = None,
) -> None:
    queries = analysis.get("tradeQueries") or []
    search_map = slot_search_urls or {}
    for idx, tq in enumerate(queries):
        if tq.get("error") or not tq.get("queryTable"):
            continue
        if not live_api:
            normalized_weighted = normalize_trade_query(tq["queryTable"])
            weighted_url = encode_trade2_slug_url(realm, league, normalized_weighted)
            s_url = search_map.get(tq.get("slotName") or "")
            tq.update(
                {
                    "weightedUrl": weighted_url,
                    "countUrl": s_url,
                    "tradeUrl": s_url or weighted_url,
                }
            )
            continue
        if idx > 0:
            time.sleep(1.5)
        try:
            res = post_trade_search(realm, league, tq["queryTable"])
            tq.update(res)
        except Exception as exc:
            tq["tradeError"] = str(exc)


def fmt_num(val: Any, decimals: int = 1) -> str:
    if val is None:
        return "-"
    try:
        num = float(val)
        if abs(num) >= 1000 and decimals == 1:
            return f"{num:,.0f}"
        return f"{num:,.{decimals}f}"
    except Exception:
        return str(val)


def fmt_pct(val: Any) -> str:
    if val is None:
        return "-"
    try:
        num = float(val)
        sign = "+" if num > 0 else ""
        return f"{sign}{num:.2f}%"
    except Exception:
        return str(val)


def render_markdown_report(analysis: dict[str, Any], league: str) -> str:
    char = analysis.get("character") or {}
    target = analysis.get("targetSkill") or {}
    lines: list[str] = []
    lines.append(
        f"# PoB2 Build Upgrade Report — {char.get('ascendClassName', '?')} Lv.{char.get('level', '?')} ({league})"
    )
    lines.append("")
    lines.append("## 1. Character & Target Skill Baseline")
    pm = analysis.get("primaryMetric") or {}
    prof_m = analysis.get("profMeta") or {}
    gc = analysis.get("gemColors") or {}
    lines.append(
        f"- **Class / Ascendancy**: {char.get('className')} / {char.get('ascendClassName')} (Level {char.get('level')}, Active Spec #{char.get('activeSpec', 1)}, Allocated Passives: {char.get('allocatedNodes')} [M:{char.get('mainNodes', 0)}/WS1:{char.get('weaponSet1Nodes', 0)}/WS2:{char.get('weaponSet2Nodes', 0)}]) | Profile: `{prof_m.get('appliedProfile', 'none')}`"
    )
    lines.append(
        f"- **Primary Metric ({pm.get('name', target.get('primaryDpsStat', 'CombinedDPS'))})**: `{fmt_num(pm.get('value', target.get('primaryMetricValue', target.get('WithIgniteDPS'))))}` (`{pm.get('skillName', target.get('skillName'))}`)"
    )
    for cb in analysis.get("combos") or []:
        lines.append(
            f"- **Combo Engine ({cb.get('setupSkill')} -> {cb.get('detonatorSkill')})**: Expected `{fmt_num(cb.get('ComboIgniteDPS'))}` (NoDouble `{fmt_num(cb.get('ComboIgniteDPSNoDouble'))}` / Doubled `{fmt_num(cb.get('ComboIgniteDPSDoubled'))}`) | Duration `{cb.get('EffectiveIgniteDuration')}s` | Share `{cb.get('setupSharePct')}%/{cb.get('detonatorSharePct')}%`"
        )
    if gc:
        lines.append(
            f"- **Support Gem Colors**: `R:{gc.get('redSupports', 0)} G:{gc.get('greenSupports', 0)} B:{gc.get('blueSupports', 0)}` (Dominant: `{gc.get('dominantSupportColor')}`)"
        )
    lines.append(
        f"- **Target Skill**: Group #{target.get('groupIndex')} `{target.get('skillName')}` ({target.get('weaponSetLabel')})"
    )
    lines.append(
        f"- **Offense ({target.get('skillName')})**: Primary `{fmt_num(target.get('WithIgniteDPS'))}` | Hit DPS `{fmt_num(target.get('TotalDPS'))}` | Ignite DPS `{fmt_num(target.get('IgniteDPS'))}` | Avg Hit `{fmt_num(target.get('AverageDamage'))}` | Speed `{fmt_num(target.get('Speed'), 2)}` | Hit Chance `{fmt_num(target.get('HitChance'), 0)}%`"
    )
    ws1, ws2 = analysis.get("ws1") or {}, analysis.get("ws2") or {}
    if ws1 or ws2:
        lines.append(
            f"- **Dual Weapon Sets**: WS1 LifeRegen `{ws1.get('LifeRegenRecovery')}/s`, Spirit `{ws1.get('SpiritUnreserved')}/{ws1.get('Spirit')}` | WS2 LifeRegen `{ws2.get('LifeRegenRecovery')}/s`, Spirit `{ws2.get('SpiritUnreserved')}/{ws2.get('Spirit')}`"
        )
    for hz in analysis.get("hazards") or []:
        lines.append(f"- **HAZARD [{hz.get('code')}]**: {hz.get('message')}")
    for br in analysis.get("breaks") or []:
        lines.append(f"- **REQUIREMENT/CAP BREAK**: {br}")
    lines.append(
        f"- **Defense**: Life `{fmt_num(char.get('Life'), 0)}` | ES `{fmt_num(char.get('EnergyShield'), 0)}` | Armour `{fmt_num(char.get('Armour'), 0)}` ({fmt_num(char.get('PhysicalDamageReduction'), 0)}% PDR) | TotalEHP `{fmt_num(char.get('TotalEHP'), 0)}`"
    )
    lines.append(
        f"- **Max Hits**: Phys `{fmt_num(char.get('PhysicalMaximumHitTaken'), 0)}` | Fire `{fmt_num(char.get('FireMaximumHitTaken'), 0)}` | Cold `{fmt_num(char.get('ColdMaximumHitTaken'), 0)}` | Light `{fmt_num(char.get('LightningMaximumHitTaken'), 0)}` | Chaos `{fmt_num(char.get('ChaosMaximumHitTaken'), 0)}`"
    )
    lines.append(
        f"- **Resistances**: Fire `{char.get('FireResist')}%` (+{char.get('FireResistOverCap')}%) | Cold `{char.get('ColdResist')}%` (+{char.get('ColdResistOverCap')}%) | Light `{char.get('LightningResist')}%` (+{char.get('LightningResistOverCap')}%) | Chaos `{char.get('ChaosResist')}%`"
    )
    lines.append(
        f"- **Attributes & Spirit**: Str `{char.get('Str')}/{char.get('ReqStr')}` | Dex `{char.get('Dex')}/{char.get('ReqDex')}` | Int `{char.get('Int')}/{char.get('ReqInt')}` | Spirit `{char.get('SpiritUnreserved')}/{char.get('Spirit')}` free"
    )

    skills = analysis.get("skillsAudit") or []
    if skills:
        lines.extend(["", "## 2. All Active Skills Audit"])
        lines.append("| # | Skill | Set | Hit DPS | Ignite DPS | WithIgnite DPS | Avg Hit | Mana |")
        lines.append("|---:|---|---|---:|---:|---:|---:|---:|")
        for s in skills:
            lines.append(
                f"| {s.get('groupIndex')} | {s.get('skillName')} | {s.get('weaponSetLabel')} | {fmt_num(s.get('TotalDPS'))} | {fmt_num(s.get('IgniteDPS'))} | {fmt_num(s.get('WithIgniteDPS'))} | {fmt_num(s.get('AverageDamage'))} | {fmt_num(s.get('ManaCost'), 0)} |"
            )

    warnings = analysis.get("itemWarnings") or []
    if warnings:
        lines.extend(["", "## 3. Item Warnings (Open Affixes / Unparsed Mods)"])
        for w in warnings:
            lines.append(
                f"- **{w.get('slotName')} — {w.get('itemName')}**: {w.get('summary')}"
            )

    sens = analysis.get("statSensitivity") or []
    if sens:
        lines.extend(["", "## 4. Stat Sensitivity (What Your Build Scales Best With)"])
        lines.append("| Test Modifier | ΔWithIgniteDPS | ΔIgniteDPS | ΔTotalEHP | ΔPhysMaxHit |")
        lines.append("|---|---:|---:|---:|---:|")
        for row in sens:
            lines.append(
                f"| `{row.get('mod')}` | {fmt_pct(row.get('dWithIgniteDPS'))} | {fmt_pct(row.get('dIgniteDPS'))} | {fmt_pct(row.get('dTotalEHP'))} | {fmt_pct(row.get('dPhysMaxHit'))} |"
            )

    slots = analysis.get("slotContributions") or []
    if slots:
        lines.extend(["", "## 5. Slot Bottleneck & Dead-Mod Breakdown"])
        lines.append("| Slot | Item | If Removed: ΔDPS | ΔEHP | Breaks Caps/Reqs? | Low-Value / Dead Mods |")
        lines.append("|---|---|---:|---:|---|---|")
        for sl in slots:
            breaks = ", ".join(sl.get("breaks") or []) or "None"
            dead = "; ".join(
                f"{m.get('line')} (DPS {fmt_pct(m.get('dWithIgniteDPS'))}, EHP {fmt_pct(m.get('dTotalEHP'))})"
                for m in (sl.get("deadMods") or [])
            ) or "-"
            lines.append(
                f"| {sl.get('slotName')} | {sl.get('itemName')} | {fmt_pct(sl.get('dWithIgniteDPS'))} | {fmt_pct(sl.get('dTotalEHP'))} | {breaks} | {dead} |"
            )

    tree = analysis.get("passiveTree") or {}
    add_nodes = tree.get("bestUnallocated") or []
    rem_nodes = tree.get("weakestAllocated") or []
    if add_nodes or rem_nodes:
        lines.extend(["", "## 6. Passive Tree Optimizer"])
        if rem_nodes:
            lines.append("### Weakest Allocated Nodes (Refund Candidates)")
            lines.append("| Node | Points | DPS/pt Lost | Total ΔDPS | Total ΔEHP | ΔPhysMaxHit | Reqs OK? | Stats |")
            lines.append("|---|---:|---:|---:|---:|---:|---|---|")
            for n in rem_nodes:
                lines.append(
                    f"| {n.get('name')} | {n.get('points')} | {fmt_pct(n.get('dpsPerPoint'))} | {fmt_pct(n.get('dWithIgniteDPS'))} | {fmt_pct(n.get('dTotalEHP'))} | {fmt_pct(n.get('dPhysMaxHit'))} | {'Yes' if n.get('reqsOk') else 'NO'} | {n.get('stats', '')} |"
                )
            lines.append("")
            lines.append("_0% only means no effect on the primary metric or EHP. Cooldown, AoE, extra projectiles, movement and immunities are not scored._")
        if add_nodes:
            lines.append("")
            lines.append("### Best Reachable Unallocated Nodes (Offense)")
            lines.append("| Node | Path Pts | DPS/pt Gain | Total ΔDPS | ΔIgniteDPS | Total ΔEHP | Stats |")
            lines.append("|---|---:|---:|---:|---:|---:|---|")
            for n in add_nodes:
                lines.append(
                    f"| {n.get('name')} | {n.get('points')} | {fmt_pct(n.get('dpsPerPoint'))} | {fmt_pct(n.get('dWithIgniteDPS'))} | {fmt_pct(n.get('dIgniteDPS'))} | {fmt_pct(n.get('dTotalEHP'))} | {n.get('stats', '')} |"
                )
        ehp_nodes = tree.get("bestUnallocatedEHP") or []
        if ehp_nodes:
            lines.append("")
            lines.append("### Best Reachable Defensive / EHP Nodes")
            lines.append("| Node | Path Pts | ΔTotalEHP | ΔDPS | Stats |")
            lines.append("|---|---:|---:|---:|---|")
            for n in ehp_nodes:
                lines.append(
                    f"| {n.get('name')} | {n.get('points')} | {fmt_pct(n.get('dTotalEHP'))} | {fmt_pct(n.get('dWithIgniteDPS'))} | {n.get('stats', '')} |"
                )

    gems = analysis.get("gems") or {}
    if gems:
        lines.extend(["", "## 7. Gems, Quality & Support Optimization"])
        for g in gems.get("levelQuality") or []:
            lines.append(
                f"- **{g.get('gemName')}** (`{g.get('test')}`): ΔWithIgniteDPS `{fmt_pct(g.get('dWithIgniteDPS'))}` | ΔIgniteDPS `{fmt_pct(g.get('dIgniteDPS'))}`"
            )
        cur_sups = gems.get("currentSupports") or []
        if cur_sups:
            lines.append("")
            lines.append("### Current Support Contributions (on Main Skill)")
            for s in cur_sups:
                lines.append(f"- `{s.get('name')}`: More WithIgniteDPS `{fmt_pct(s.get('moreWithIgniteDPS'))}` | More IgniteDPS `{fmt_pct(s.get('moreIgniteDPS'))}`")
        best_swaps = gems.get("bestFifthOrSwapSupports") or []
        if best_swaps:
            lines.append("")
            lines.append("### Top Candidate Support Gems (Added as Extra Link)")
            lines.append("| Support Gem | ΔWithIgniteDPS | ΔIgniteDPS |")
            lines.append("|---|---:|---:|")
            for s in best_swaps:
                lines.append(f"| {s.get('name')} | {fmt_pct(s.get('dWithIgniteDPS'))} | {fmt_pct(s.get('dIgniteDPS'))} |")
        ws_tests = gems.get("weaponSetChecks") or []
        if ws_tests:
            lines.append("")
            lines.append("### Weapon Set Checks")
            for w in ws_tests:
                lines.append(f"- {w.get('label')}: WithIgniteDPS `{fmt_num(w.get('WithIgniteDPS'))}` (IgniteDPS `{fmt_num(w.get('IgniteDPS'))}`)")
        sec_skills = gems.get("secondarySkills") or []
        for sec in sec_skills:
            lines.append("")
            lines.append(f"### Secondary Skill: Group #{sec.get('groupIndex')} `{sec.get('skillName')}` (Base WithIgniteDPS `{fmt_num(sec.get('baseWithIgniteDPS'))}` | IgniteDPS `{fmt_num(sec.get('baseIgniteDPS'))}`)")
            for lq in sec.get("levelQuality") or []:
                lines.append(f"- `{lq.get('test')}`: ΔWithIgniteDPS `{fmt_pct(lq.get('dWithIgniteDPS'))}` | ΔIgniteDPS `{fmt_pct(lq.get('dIgniteDPS'))}`")
            for cs in sec.get("currentSupports") or []:
                lines.append(f"- Support `{cs.get('name')}`: More WithIgniteDPS `{fmt_pct(cs.get('moreWithIgniteDPS'))}` | More IgniteDPS `{fmt_pct(cs.get('moreIgniteDPS'))}`")
            if sec.get("bestExtraSupports"):
                lines.append("- Top Extra Support Candidates: " + ", ".join(f"{x.get('name')} ({fmt_pct(x.get('dWithIgniteDPS'))})" for x in sec["bestExtraSupports"][:8]))

    rates = analysis.get("currencyRates") or {}
    shopping = analysis.get("topRoiShoppingList") or []
    market_slots = analysis.get("marketUpgrades") or {}
    eval_stats = analysis.get("marketEvalStats") or {}
    if rates or shopping or market_slots:
        lines.extend(["", "## 8. Live Market ROI Upgrades (Simulated in Headless PoB2)"])
        if rates:
            lines.append(
                f"- **GGG Live Currency Rates**: `1 Divine = {fmt_num(rates.get('exPerDiv'), 1)} Ex` | `1 Chaos = {fmt_num(rates.get('exPerChaos'), 2)} Ex` (source: `{rates.get('source', '?')}`)"
            )
        if eval_stats:
            lines.append(
                f"- **Evaluated Market Items**: `{eval_stats.get('parsedOk', 0)}/{eval_stats.get('totalCandidates', 0)}` parsed & simulated cleanly in PoB2"
            )
        if shopping:
            lines.append("")
            lines.append("### Top ROI Shopping List (Across All Slots)")
            lines.append("| # | Slot | Item | Price | ΔGrenade | ΔIncendiary | ΔEHP | ΔPhysHit | ΔEleHit | ΔChaosHit | Overcap F/C/L | Sockets | Safe? | Buy Link |")
            lines.append("|---:|---|---|---|---:|---:|---:|---:|---:|---:|---|---:|---|---|")
            for idx, it in enumerate(shopping, 1):
                price_str = f"{it.get('priceAmount')} {it.get('priceCurrency')} (~{fmt_num(it.get('priceEx'), 0)} Ex)"
                hz_codes = [h.get("code") for h in (it.get("hazards") or [])]
                issue_list = (it.get("breaks") or []) + hz_codes
                safe_str = "YES" if it.get("dropInSafe") else ("Breaks: " + ", ".join(issue_list))
                overcap_str = f"{it.get('FireOvercap', 0)}/{it.get('ColdOvercap', 0)}/{it.get('LightOvercap', 0)}%"
                url = it.get("directUrl") or it.get("searchUrl") or ""
                link_md = f"[Open Seller]({url})" if url else "-"
                lines.append(
                    f"| {idx} | {it.get('slotName')} | {it.get('displayName')} | {price_str} | {fmt_pct(it.get('dWithIgniteDPS'))} | {fmt_pct(it.get('dIncendiaryWithIgniteDPS'))} | {fmt_pct(it.get('dTotalEHP'))} | {fmt_pct(it.get('dPhysMaxHit'))} | {fmt_pct(it.get('dFireMaxHit'))} | {fmt_pct(it.get('dChaosMaxHit'))} | {overcap_str} | {it.get('runeSockets', 0)} | {safe_str} | {link_md} |"
                )
        if market_slots:
            lines.append("")
            lines.append("### Best Candidates Per Slot")
            for slot_name, items in market_slots.items():
                lines.append(f"#### {slot_name}")
                for it in items[:4]:
                    price_str = f"{it.get('priceAmount')} {it.get('priceCurrency')} (~{fmt_num(it.get('priceEx'), 0)} Ex)"
                    safe_str = "Drop-in Safe" if it.get("dropInSafe") else ("Needs fix: " + ", ".join(it.get("breaks") or []))
                    tags = []
                    if it.get("copiedAnoint"):
                        tags.append("copied Anoint")
                    if it.get("copiedRunes"):
                        tags.append("copied Runes")
                    if it.get("weaponDPS"):
                        tags.append(f"WeaponDPS {fmt_num(it.get('weaponDPS'), 0)}")
                    if it.get("runeSockets") is not None:
                        tags.append(f"{it.get('runeSockets')}S")
                    tag_str = f" [{', '.join(tags)}]" if tags else ""
                    mods_str = " ; ".join((it.get("modsPreview") or [])[:6])
                    overcap_str = f"{it.get('FireOvercap', 0)}/{it.get('ColdOvercap', 0)}/{it.get('LightOvercap', 0)}%"
                    url = it.get("directUrl") or it.get("searchUrl") or ""
                    s_url = it.get("searchUrl") or ""
                    link_md = f"[Buy Link]({url})" if url else "-"
                    if s_url and url and s_url != url:
                        link_md += f" ([Search]({s_url}))"
                    lines.append(
                        f"- **{it.get('displayName')}** ({price_str}){tag_str}: Grenade `{fmt_pct(it.get('dWithIgniteDPS'))}` | Incendiary `{fmt_pct(it.get('dIncendiaryWithIgniteDPS'))}` | EHP `{fmt_pct(it.get('dTotalEHP'))}` | Phys `{fmt_pct(it.get('dPhysMaxHit'))}` | Ele `{fmt_pct(it.get('dFireMaxHit'))}` | Chaos `{fmt_pct(it.get('dChaosMaxHit'))}` | Overcap `{overcap_str}` | {safe_str} | {link_md}"
                    )
                    if mods_str:
                        lines.append(f"  - Mods: `{mods_str}`")

    tqs = analysis.get("tradeQueries") or []
    if tqs:
        lines.extend(["", "## 9. Weighted PoE2 Trade Links"])
        for tq in tqs:
            top_mods = ", ".join(
                f"{m.get('label')} ({fmt_num(m.get('weight'), 1)})"
                for m in (tq.get("topWeights") or [])[:5]
            )
            if tq.get("weightedUrl") or tq.get("countUrl"):
                parts = []
                if tq.get("weightedUrl"):
                    parts.append(f"[Weighted Search (Login)]({tq['weightedUrl']})")
                if tq.get("countUrl"):
                    tot = tq.get("total")
                    c_lbl = (
                        f"Quick Search: {tot} listings"
                        if tot is not None
                        else "Live Market Search"
                    )
                    parts.append(f"[{c_lbl}]({tq['countUrl']})")
                lines.append(
                    f"- **{tq.get('label')}** ({tq.get('budgetLabel')}): {' | '.join(parts)} — Top Weights: {top_mods}"
                )
            else:
                err = tq.get("error") or tq.get("tradeError") or "skipped"
                lines.append(f"- **{tq.get('label')}** ({tq.get('budgetLabel')}): `{err}` — Top Weights: {top_mods}")

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="Headless PoB2 Build Analyzer & Upgrade Advisor")
    parser.add_argument("source", help="pobb.in URL, raw PoB2 export code, or XML file path")
    parser.add_argument("--league", default="Conquerors of Wraeclast", help="PoE2 trade league name")
    parser.add_argument("--realm", default="poe2", help="Trade realm (default: poe2)")
    parser.add_argument("--skill-group", type=int, default=None, help="Override mainSocketGroup index")
    parser.add_argument("--profile", default="auto", choices=["auto", "raw", "gemling_oil_ignite"], help="Combat/weapon-set profile (default: auto)")
    parser.add_argument("--spec-index", type=int, default=None, help="Override Tree activeSpec index")
    parser.add_argument("--budget-div", type=float, default=2.0, help="Default Divine budget per slot (default: 2.0)")
    parser.add_argument("--slots", default=None, help="Comma-separated slot filter (e.g. 'Ring 2,Gloves,Crossbow')")
    parser.add_argument("--mode", choices=["balanced", "tank", "dps"], default="balanced", help="ROI ranking mode (default: balanced)")
    parser.add_argument("--max-per-slot", type=int, default=26, help="Max candidates fetched per slot pool (default: 26)")
    parser.add_argument("--reuse-candidates", action="store_true", help="Reuse cached output/trade_candidates.json instead of calling api/trade2/search")
    parser.add_argument("--no-fetch", action="store_true", help="Skip live api/trade2 item fetch & PoB2 ROI simulation")
    parser.add_argument("--no-trade", action="store_true", help="Skip all live api/trade2 calls")
    parser.add_argument("--out-dir", default=str(ROOT_DIR / "output"), help="Output directory")
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    xml_path = out_dir / "current_build.xml"
    json_path = out_dir / "analysis.json"
    options_path = out_dir / "scan_options.json"
    cand_path = out_dir / "trade_candidates.json"
    eval_path = out_dir / "trade_eval.json"
    report_path = out_dir / "report.md"

    print(f"[1/5] Decoding build from {args.source}...")
    load_build_xml(args.source, xml_path)

    options = {
        "mainSocketGroup": args.skill_group,
        "profile": args.profile,
        "specIndex": args.spec_index,
        "league": args.league,
        "realm": args.realm,
    }
    options_path.write_text(json.dumps(options, indent=2), encoding="utf-8")

    print("[2/5] Running headless PoB2 engine (pob_scanner.lua)...")
    analysis = run_lua_scanner(xml_path, json_path, options_path)

    candidates: list[dict[str, Any]] = []
    if args.reuse_candidates and cand_path.is_file():
        print(f"[3/5] Reusing cached market items from {cand_path}...")
        rates = trade_api.fetch_currency_rates(args.realm, args.league)
        print(f"      Live rates: 1 Divine = {rates.get('exPerDiv')} Ex | 1 Chaos = {rates.get('exPerChaos')} Ex ({rates.get('source')})")
        candidates = json.loads(cand_path.read_text(encoding="utf-8"))
        print(f"      Loaded {len(candidates)} candidate slot evaluations; simulating in PoB2 (pob_eval_items.lua)...")
        eval_rows = run_lua_eval(xml_path, cand_path, eval_path, options_path)
        evaluate_and_rank_market(analysis, candidates, eval_rows, rates, mode=args.mode)
    elif not args.no_trade and not args.no_fetch:
        print(f"[3/5] Fetching live currency rates & market items for '{args.league}' (budget ~{args.budget_div} Div)...")
        rates = trade_api.fetch_currency_rates(args.realm, args.league)
        print(f"      Live rates: 1 Divine = {rates.get('exPerDiv')} Ex | 1 Chaos = {rates.get('exPerChaos')} Ex ({rates.get('source')})")
        slot_filter = [s.strip() for s in args.slots.split(",")] if args.slots else None
        poesessid = os.environ.get("POESESSID", "").strip()
        candidates = trade_api.fetch_candidates_for_slots(
            analysis,
            args.realm,
            args.league,
            rates,
            budget_div=args.budget_div,
            slot_filter=slot_filter,
            max_per_slot=args.max_per_slot,
            cookie=poesessid,
        )
        cand_path.write_text(json.dumps(candidates, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"      Fetched {len(candidates)} candidate slot evaluations; simulating in PoB2 (pob_eval_items.lua)...")
        eval_rows = run_lua_eval(xml_path, cand_path, eval_path, options_path)
        evaluate_and_rank_market(analysis, candidates, eval_rows, rates, mode=args.mode)
    else:
        print("[3/5] Skipping live market item fetch & ROI simulation.")

    if not args.no_trade:
        slot_search_urls = {
            str(c.get("slotName")): str(c.get("searchUrl"))
            for c in candidates
            if c.get("slotName") and c.get("searchUrl")
        }
        use_live_stage4 = bool(args.no_fetch) and not args.reuse_candidates
        if use_live_stage4:
            print(f"[4/5] Querying live PoE2 trade search links for league '{args.league}'...")
        else:
            print(f"[4/5] Building offline PoE2 weighted/search links for league '{args.league}'...")
        resolve_all_trade_queries(
            analysis,
            args.realm,
            args.league,
            live_api=use_live_stage4,
            slot_search_urls=slot_search_urls,
        )
    else:
        print("[4/5] Skipping live trade search link calls (--no-trade).")

    json_path.write_text(json.dumps(analysis, indent=2, ensure_ascii=False), encoding="utf-8")
    report_md = render_markdown_report(analysis, args.league)
    report_path.write_text(report_md, encoding="utf-8")

    print(f"[5/5] Done! Report: {report_path} | JSON: {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
