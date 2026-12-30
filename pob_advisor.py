#!/usr/bin/env python3
"""Headless Path of Building (PoE2) Build Analyzer & Upgrade Advisor CLI: a full audit plus the pob_trade.py search."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pob_trade
import trade_api
import trade_plan
from pob_common import ROOT_DIR, BuildImportError, describe_import, fmt_num, fmt_pct, load_build_xml, run_engine_json


def render_markdown_report(analysis: dict[str, Any], league: str, trade: dict[str, Any] | None = None) -> str:
    char = analysis.get("character") or {}
    target = analysis.get("targetSkill") or {}
    lines: list[str] = []
    lines.append(
        f"# PoB2 Build Upgrade Report — {char.get('ascendClassName', '?')} Lv.{char.get('level', '?')} ({league})"
    )
    lines.append("")
    lines.append("## 1. Character & Target Skill Baseline")
    lines.extend(f"- {note}" for note in describe_import(analysis.get("initMeta") or {}))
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

    if trade:
        lines.extend(["", "## 8. Trade upgrades"])
        lines.extend(pob_trade.render(trade, analysis))

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="Share link (poe.ninja/poe2/pob, pobb.in, maxroll, poe2db), PoB code or XML file")
    pob_trade.add_trade_options(parser)
    parser.add_argument("--skill-group", type=int, default=None, help="Override mainSocketGroup index")
    parser.add_argument("--profile", default="auto", choices=["auto", "raw", "gemling_oil_ignite"], help="Combat/weapon-set profile (default: auto)")
    parser.add_argument("--spec-index", type=int, default=None, help="Override Tree activeSpec index")
    parser.add_argument("--no-trade", action="store_true", help="Audit only, without contacting the trade site")
    parser.add_argument("--out-dir", type=Path, default=ROOT_DIR / "output", help="Output directory")
    args = parser.parse_args()

    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    xml_path, json_path, report_path = out_dir / "current_build.xml", out_dir / "analysis.json", out_dir / "report.md"
    try:
        catalog = cfg = slots = None
        if not args.no_trade:
            # Read the search settings first: a typo should not cost a full scan
            catalog = trade_api.TradeCatalog.load()
            cfg, slots = pob_trade.config_from_args(args, catalog)
        load_build_xml(args.source, xml_path)
        options: dict[str, Any] = {"mainSocketGroup": args.skill_group, "profile": args.profile, "specIndex": args.spec_index}
        print("[1/2] Auditing the build in PoB2...", flush=True)
        analysis = run_engine_json(
            "pob_scanner.lua",
            {**options, "mode": (cfg or {}).get("mode") or args.mode, "tradeSlots": slots, "configuredSlots": trade_plan.configured_slots(cfg) if cfg else [], "skipTrade": args.no_trade},
            xml_path,
        )
        trade = None
        if cfg:
            print("[2/2] Searching the trade site...", flush=True)
            rates = trade_api.fetch_currency_rates(cfg["realm"], cfg["league"])
            client = trade_api.TradeClient(cfg["realm"], cfg["league"])
            trade = pob_trade.find_upgrades(xml_path, analysis, cfg, options, client, catalog, rates, reuse=args.reuse)
            analysis["trade"] = trade
    except (BuildImportError, trade_plan.ConfigError, trade_api.TradeError, ValueError, OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    json_path.write_text(json.dumps(analysis, indent=2, ensure_ascii=False), encoding="utf-8")
    report_path.write_text(render_markdown_report(analysis, (cfg or {}).get("league") or args.league or trade_plan.DEFAULTS["league"], trade), encoding="utf-8")
    failed = analysis.get("errors") or []
    for err in failed:
        print(f"WARNING: stage {err.get('stage')} failed: {err.get('error')}", file=sys.stderr)
    print(f"Done. Report: {report_path} | JSON: {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
