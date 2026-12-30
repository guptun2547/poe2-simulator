#!/usr/bin/env python3
"""Universal PoE2 1.0.1 Headless Simulator, Diff & Optimizer CLI."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import zlib
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent
POB_SRC_DIR = ROOT_DIR / "vendor" / "PathOfBuilding-PoE2" / "src"
SHIMS_DIR = ROOT_DIR / "shims"
SIM_LUA = ROOT_DIR / "pob_sim.lua"
LUAJIT_BIN = "/opt/homebrew/bin/luajit"


def decode_pob_code(code: str) -> str:
    cleaned = code.strip().replace("-", "+").replace("_", "/")
    cleaned += "=" * ((4 - len(cleaned) % 4) % 4)
    raw_bytes = base64.b64decode(cleaned)
    return zlib.decompress(raw_bytes).decode("utf-8")


def extract_remote_pob_url(source: str) -> str | None:
    s = source.strip()
    m_pobb = re.search(r"https?://(?:www\.)?pobb\.in/([A-Za-z0-9_-]+)", s)
    if m_pobb:
        return f"https://pobb.in/{m_pobb.group(1)}/raw"
    m_ninja = re.search(r"https?://(?:www\.)?poe\.ninja/poe2/pob/(?:raw/)?([A-Za-z0-9_-]+)", s)
    if m_ninja:
        return f"https://poe.ninja/poe2/pob/raw/{m_ninja.group(1)}"
    return None


def load_build_xml(source: str, xml_out_path: Path) -> str:
    s = source.strip()
    remote_url = extract_remote_pob_url(s)
    if remote_url:
        req = urllib.request.Request(remote_url, headers={"User-Agent": "PoB2-Sim/2.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = resp.read().decode("utf-8").strip()
        xml_str = payload if payload.startswith("<") else decode_pob_code(payload)
    elif len(s) < 1024 and Path(s).is_file():
        text = Path(s).read_text(encoding="utf-8").strip()
        xml_str = text if text.startswith("<") else decode_pob_code(text)
    elif s.startswith("<"):
        xml_str = s
    else:
        xml_str = decode_pob_code(s)

    xml_out_path.parent.mkdir(parents=True, exist_ok=True)
    xml_out_path.write_text(xml_str, encoding="utf-8")
    return xml_str


def run_pob_sim(job: dict[str, Any]) -> dict[str, Any]:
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

    with tempfile.TemporaryDirectory(prefix="pob2sim_") as tmp:
        tmp_dir = Path(tmp)
        job_path = tmp_dir / "job.json"
        out_path = tmp_dir / "out.json"
        job_path.write_text(json.dumps(job, indent=2), encoding="utf-8")

        cmd = [LUAJIT_BIN, str(SIM_LUA), str(job_path), str(out_path)]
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
                f"pob_sim.lua failed (exit {proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        if not out_path.is_file():
            raise RuntimeError(f"pob_sim.lua did not write {out_path}")
        return json.loads(out_path.read_text(encoding="utf-8"))


def fmt_num(val: Any, decimals: int = 1) -> str:
    if val is None:
        return "-"
    try:
        num = float(val)
        if abs(num) >= 1000 and decimals <= 1:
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


def parse_kv_pairs(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for part in text.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip().lower()
        v = v.strip()
        if v.lower() in ("true", "false"):
            out[k] = v.lower() == "true"
        else:
            try:
                out[k] = int(v)
            except ValueError:
                out[k] = v
    return out


def build_mutations_from_args(args: argparse.Namespace) -> dict[str, Any]:
    mut: dict[str, Any] = {}

    # --swap-support "Skill:From->To"
    for item in getattr(args, "swap_support", None) or []:
        skill, rest = item.split(":", 1)
        src, dst = rest.split("->", 1)
        mut.setdefault("setGems", []).append(
            {
                "skillName": skill.strip(),
                "swapSupport": {"from": src.strip(), "to": dst.strip()},
            }
        )

    # --add-support "Skill:Support"
    for item in getattr(args, "add_support", None) or []:
        skill, sup = item.split(":", 1)
        mut.setdefault("setGems", []).append(
            {
                "skillName": skill.strip(),
                "addSupport": {"name": sup.strip()},
            }
        )

    # --rem-support "Skill:Support"
    for item in getattr(args, "rem_support", None) or []:
        skill, sup = item.split(":", 1)
        mut.setdefault("setGems", []).append(
            {
                "skillName": skill.strip(),
                "removeSupport": sup.strip(),
            }
        )

    # --set-gem "Skill[:Gem]:level=20,corrupt=1,quality=20"
    for item in getattr(args, "set_gem", None) or []:
        parts = item.split(":")
        if len(parts) == 2:
            skill, kv_str = parts
            gem_name = None
        elif len(parts) == 3:
            skill, gem_name, kv_str = parts
        else:
            raise ValueError(f"Invalid --set-gem format: {item}")
        kv = parse_kv_pairs(kv_str)
        entry: dict[str, Any] = {"skillName": skill.strip()}
        if gem_name:
            entry["gemName"] = gem_name.strip()
        if "level" in kv:
            entry["level"] = kv["level"]
        if "corrupt" in kv or "corruptlevel" in kv:
            entry["corruptLevel"] = kv.get("corruptlevel", kv.get("corrupt"))
        if "quality" in kv:
            entry["quality"] = kv["quality"]
        if "enabled" in kv:
            entry["gemEnabled"] = kv["enabled"]
        if "set1" in kv:
            entry["set1"] = kv["set1"]
        if "set2" in kv:
            entry["set2"] = kv["set2"]
        mut.setdefault("setGems", []).append(entry)

    # --set-catalyst "Slot:Catalyst:20"
    for item in getattr(args, "set_catalyst", None) or []:
        parts = item.split(":")
        slot = parts[0].strip()
        cat = parts[1].strip() if len(parts) > 1 else "Xoph's"
        qual = int(parts[2].strip()) if len(parts) > 2 else 20
        mut.setdefault("setCatalyst", []).append(
            {"slotName": slot, "catalyst": cat, "quality": qual}
        )

    # --set-runes "Slot:Rune 1,Rune 2"
    for item in getattr(args, "set_runes", None) or []:
        slot, r_str = item.split(":", 1)
        runes = [r.strip() for r in r_str.split(",") if r.strip()]
        mut.setdefault("setRunes", []).append({"slotName": slot.strip(), "runes": runes})

    # --set-anoint "Amulet:Notable Name"
    for item in getattr(args, "set_anoint", None) or []:
        slot, notable = item.split(":", 1)
        mut.setdefault("setAnoint", []).append({"slotName": slot.strip(), "notable": notable.strip()})

    # --replace-item "Slot:@path" or raw text
    for item in getattr(args, "replace_item", None) or []:
        slot, spec = item.split(":", 1)
        spec_s = spec.strip()
        if spec_s.startswith("@"):
            raw_text = Path(spec_s[1:]).read_text(encoding="utf-8")
        elif Path(spec_s).is_file():
            raw_text = Path(spec_s).read_text(encoding="utf-8")
        else:
            raw_text = spec_s
        mut.setdefault("replaceItems", []).append({"slotName": slot.strip(), "rawText": raw_text})

    # --unequip "Slot"
    for slot in getattr(args, "unequip", None) or []:
        mut.setdefault("unequipSlots", []).append(slot.strip())

    # --tree-add "12345:ws1,67890:main"
    mode_map = {"main": 0, "0": 0, "ws1": 1, "1": 1, "ws2": 2, "2": 2}
    for item in getattr(args, "tree_add", None) or []:
        for tok in item.split(","):
            tok = tok.strip()
            if not tok:
                continue
            if ":" in tok:
                nid_s, m_s = tok.split(":", 1)
                mode = mode_map.get(m_s.strip().lower(), 0)
            else:
                nid_s = tok
                mode = 0
            mut.setdefault("setTree", {}).setdefault("add", []).append(
                {"id": int(nid_s), "allocMode": mode}
            )

    # --tree-rem "11111,22222"
    for item in getattr(args, "tree_rem", None) or []:
        for tok in item.split(","):
            tok = tok.strip()
            if tok:
                mut.setdefault("setTree", {}).setdefault("remove", []).append(int(tok))

    return mut


def print_summary(data: dict[str, Any]) -> None:
    st = data.get("state") or {}
    ch = st.get("character") or {}
    pm = st.get("primaryMetric") or {}
    init_m = data.get("initMeta") or {}
    prof_m = data.get("profMeta") or {}
    gc = st.get("gemColors") or {}

    print(
        f"## {ch.get('ascendClassName')} ({ch.get('className')}) Lv.{ch.get('level')} | "
        f"Spec {init_m.get('activeSpec')}/{init_m.get('specCount')} | Profile: {prof_m.get('appliedProfile')}"
    )
    print(
        f"- **Passives**: `{ch.get('allocatedNodes')}` (Main `{ch.get('mainNodes')}`, WS1 `{ch.get('weaponSet1Nodes')}`, WS2 `{ch.get('weaponSet2Nodes')}`) | "
        f"**Support Colors**: `R:{gc.get('redSupports', 0)} G:{gc.get('greenSupports', 0)} B:{gc.get('blueSupports', 0)}` (Dom: `{gc.get('dominantSupportColor')}`)"
    )
    print(f"- **Primary Metric ({pm.get('name')})**: `{fmt_num(pm.get('value'))}` (`{pm.get('skillName')}`)")

    for cb in st.get("combos") or []:
        print(
            f"- **Combo ({cb.get('setupSkill')} -> {cb.get('detonatorSkill')})**: "
            f"Expected `{fmt_num(cb.get('ComboIgniteDPS'))}` | NoDouble `{fmt_num(cb.get('ComboIgniteDPSNoDouble'))}` | "
            f"Doubled `{fmt_num(cb.get('ComboIgniteDPSDoubled'))}` | Dur `{cb.get('EffectiveIgniteDuration')}s` | "
            f"TotalIgnite `{fmt_num(cb.get('TotalDamagePerIgnite'), 0)}` | Share `{cb.get('setupSharePct')}%/{cb.get('detonatorSharePct')}%` "
            f"(Mag `{cb.get('IgniteMagnitudeEffect')}x`, Rate `{cb.get('rateMod')}x`, EffMult `{cb.get('effMult')}x`)"
        )

    print("")
    print("| Stat | WS1 | WS2 |")
    print("|---|---:|---:|")
    w1, w2 = st.get("ws1") or {}, st.get("ws2") or {}
    rows = [
        ("Life / ES", f"{fmt_num(w1.get('Life'), 0)} / {fmt_num(w1.get('EnergyShield'), 0)}", f"{fmt_num(w2.get('Life'), 0)} / {fmt_num(w2.get('EnergyShield'), 0)}"),
        ("Armour / Evasion", f"{fmt_num(w1.get('Armour'), 0)} ({w1.get('PhysicalDamageReduction')}% PDR) / {fmt_num(w1.get('Evasion'), 0)}", f"{fmt_num(w2.get('Armour'), 0)} ({w2.get('PhysicalDamageReduction')}% PDR) / {fmt_num(w2.get('Evasion'), 0)}"),
        ("TotalEHP", fmt_num(w1.get("TotalEHP"), 0), fmt_num(w2.get("TotalEHP"), 0)),
        ("MaxHit (P / F / Ch)", f"{fmt_num(w1.get('PhysicalMaximumHitTaken'), 0)} / {fmt_num(w1.get('FireMaximumHitTaken'), 0)} / {fmt_num(w1.get('ChaosMaximumHitTaken'), 0)}", f"{fmt_num(w2.get('PhysicalMaximumHitTaken'), 0)} / {fmt_num(w2.get('FireMaximumHitTaken'), 0)} / {fmt_num(w2.get('ChaosMaximumHitTaken'), 0)}"),
        ("Res F/C/L/Ch (+over)", f"{w1.get('FireResist')}(+{w1.get('FireResistOverCap')})/{w1.get('ColdResist')}(+{w1.get('ColdResistOverCap')})/{w1.get('LightningResist')}(+{w1.get('LightningResistOverCap')})/{w1.get('ChaosResist')}(+{w1.get('ChaosResistOverCap')})", f"{w2.get('FireResist')}(+{w2.get('FireResistOverCap')})/{w2.get('ColdResist')}(+{w2.get('ColdResistOverCap')})/{w2.get('LightningResist')}(+{w2.get('LightningResistOverCap')})/{w2.get('ChaosResist')}(+{w2.get('ChaosResistOverCap')})"),
        ("Attr (Str/Dex/Int slack)", f"{w1.get('Str')}/{w1.get('ReqStr')}({w1.get('StrSlack'):+d}) {w1.get('Dex')}/{w1.get('ReqDex')}({w1.get('DexSlack'):+d}) {w1.get('Int')}/{w1.get('ReqInt')}({w1.get('IntSlack'):+d})", f"{w2.get('Str')}/{w2.get('ReqStr')}({w2.get('StrSlack'):+d}) {w2.get('Dex')}/{w2.get('ReqDex')}({w2.get('DexSlack'):+d}) {w2.get('Int')}/{w2.get('ReqInt')}({w2.get('IntSlack'):+d})"),
        ("Spirit (free/tot) / Regen", f"{w1.get('SpiritUnreserved')}/{w1.get('Spirit')} ; {w1.get('LifeRegenRecovery')}/s", f"{w2.get('SpiritUnreserved')}/{w2.get('Spirit')} ; {w2.get('LifeRegenRecovery')}/s"),
    ]
    for lbl, v1, v2 in rows:
        print(f"| {lbl} | {v1} | {v2} |")

    print("")
    print("| # | Skill (EffLv/Q) | WS | StatSet | AvgHit | Hit/MergDPS | Ignite/DoT/MinDPS | AoE / CD / Dur |")
    print("|---:|---|---|---|---:|---:|---:|---|")
    for s in st.get("skills") or []:
        if s.get("isDefault") and len(s.get("gems") or []) <= 1:
            continue
        for ss in s.get("statSets") or []:
            avg_hit = ss.get("MergedAverageHit") or ss.get("AverageHit") or ss.get("AverageDamage") or 0
            hit_dps = ss.get("MergedTotalDPS") or ss.get("TotalDPS") or 0
            ail_dps = (ss.get("Minion") or {}).get("CombinedDPS") or ss.get("IgniteDPS") or ss.get("TotalDotDPS") or 0
            dur_val = ss.get("EffectiveIgniteDuration") or ss.get("IgniteDuration") or 0
            extra = f"{ss.get('AreaOfEffectRadiusMetres', 0)}m / {ss.get('Cooldown', 0)}s / {dur_val}s"
            print(
                f"| {s.get('groupIndex')} | {s.get('skillName')} (L{s.get('effectiveLevel')} Q{s.get('quality')}) | "
                f"{s.get('weaponSetLabel')} | {ss.get('label')} | {fmt_num(avg_hit)} | "
                f"{fmt_num(hit_dps)} | {fmt_num(ail_dps)} | {extra} |"
            )

    if st.get("breaks") or st.get("hazards") or st.get("itemWarnings"):
        print("")
        if st.get("breaks"):
            print(f"- **Breaks**: {', '.join(st['breaks'])}")
        for h in st.get("hazards") or []:
            print(f"- **Hazard [{h.get('code')}]**: {h.get('message')}")
        for iw in st.get("itemWarnings") or []:
            print(f"- **Item Note ({iw.get('slotName')})**: {iw.get('summary')}")


def print_diff(data: dict[str, Any]) -> None:
    os_s = data.get("oldSummary") or {}
    ns_s = data.get("newSummary") or {}
    opm = (os_s.get("primaryMetric") or {})
    npm = (ns_s.get("primaryMetric") or {})
    print(f"## Build Diff: `{opm.get('name')}` {fmt_num(opm.get('value'))} -> {fmt_num(npm.get('value'))} ({fmt_pct(ns_s.get('dPrimaryMetric'))})")
    print(
        f"- **WS2 EHP**: `{fmt_num(os_s.get('ws2EHP'), 0)}` -> `{fmt_num(ns_s.get('ws2EHP'), 0)}` ({fmt_pct(ns_s.get('dWs2EHP'))}) | "
        f"**Life**: `{fmt_num(os_s.get('ws2Life'), 0)}` -> `{fmt_num(ns_s.get('ws2Life'), 0)}` ({ns_s.get('dLife'):+.0f}) | "
        f"**MinEleOvercap**: `{os_s.get('minEleOvercap')}%` -> `{ns_s.get('minEleOvercap')}%` | "
        f"**ChaosRes**: `{os_s.get('chaosRes')}%` -> `{ns_s.get('chaosRes')}%`"
    )
    mm = data.get("metricMismatch")
    if mm:
        print(f"- **Metric mismatch**: old build uses `{mm.get('old')}`, new build only has `{mm.get('new')}`; the headline Δ% is not comparable")
    if ns_s.get("breaks") or ns_s.get("hazards"):
        print(f"- **New Warnings**: Breaks={ns_s.get('breaks') or []} | Hazards={[h.get('code') for h in (ns_s.get('hazards') or [])]}")

    attrs = data.get("attributions") or []
    if attrs:
        print("")
        print("### Causal Attribution (Isolated Effect on Baseline)")
        print("| Change | Primary Metric Δ% | WS1 EHP Δ% | WS2 EHP Δ% | Life Δ | Breaks / Hazards |")
        print("|---|---:|---:|---:|---:|---|")
        for a in attrs:
            hz = [h.get("code") for h in (a.get("hazards") or [])]
            warn = ", ".join((a.get("breaks") or []) + hz) or "OK"
            print(
                f"| {a.get('label')} | {fmt_pct(a.get('dPrimaryMetric'))} | "
                f"{fmt_pct(a.get('dWs1EHP'))} | {fmt_pct(a.get('dWs2EHP'))} | "
                f"{fmt_num(a.get('dLife'), 0)} | {warn} |"
            )

    td = data.get("treeDiffs") or {}
    added = td.get("added") or []
    removed = td.get("removed") or []
    if added or removed:
        add_s = ", ".join(f"{n.get('name')}(ws{n.get('allocMode')})" for n in added)
        rem_s = ", ".join(f"{n.get('name')}(ws{n.get('allocMode')})" for n in removed)
        print("")
        if added:
            print(f"- **Tree Added**: {add_s}")
        if removed:
            print(f"- **Tree Removed**: {rem_s}")


def format_skill_brief(key_skills: dict[str, Any] | None) -> str:
    if not key_skills:
        return "-"
    parts = []
    for sname, vals in key_skills.items():
        bits = []
        if vals.get("aoe"):
            bits.append(f"{vals['aoe']}m")
        if vals.get("cooldown"):
            bits.append(f"CD:{vals['cooldown']}s")
        if vals.get("igniteDur"):
            bits.append(f"Dur:{vals['igniteDur']}s")
        parts.append(f"{sname}({','.join(bits)})" if bits else sname)
    return " | ".join(parts)


def print_whatif(data: dict[str, Any]) -> None:
    base = data.get("baseline") or {}
    bpm = base.get("primaryMetric") or {}
    print(f"## What-If Simulation Baseline ({bpm.get('name')} = `{fmt_num(bpm.get('value'))}` | WS2 EHP `{fmt_num(base.get('ws2EHP'), 0)}` | Life `{fmt_num(base.get('ws2Life'), 0)}`)")
    print("")
    print("| Scenario | Metric Value | ΔMetric% | WS2 EHP Δ% | Life Δ | Key Skills (AoE/CD/Dur) | Status |")
    print("|---|---:|---:|---:|---:|---|---|")
    for sc in data.get("scenarios") or []:
        pm = sc.get("primaryMetric") or {}
        hz = [h.get("code") for h in (sc.get("hazards") or [])]
        stat_str = "SAFE" if sc.get("dropInSafe") else (", ".join((sc.get("breaks") or []) + hz) or "WARN")
        print(
            f"| {sc.get('name')} | {fmt_num(pm.get('value'))} | {fmt_pct(sc.get('dPrimaryMetric'))} | "
            f"{fmt_pct(sc.get('dWs2EHP'))} | {fmt_num(sc.get('dLife'), 0)} | "
            f"{format_skill_brief(sc.get('keySkills'))} | {stat_str} |"
        )


def print_supports(data: dict[str, Any]) -> None:
    base = data.get("baseline") or {}
    bpm = base.get("primaryMetric") or {}
    print(f"## Support Gem Optimizer — `{data.get('skillName')}` (Group #{data.get('groupIndex')} | {bpm.get('name')} = `{fmt_num(bpm.get('value'))}`)")
    print("")
    print("### Current Supports (Marginal Value)")
    for cs in data.get("currentSupports") or []:
        print(f"- `{cs.get('name')}`: More `{fmt_pct(cs.get('morePrimaryMetricPct'))}` (if disabled: `{fmt_pct(cs.get('withoutPrimaryMetricPct'))}`)")
    print("")
    print("### Top 1-for-1 Support Replacements & Tier Swaps")
    print("| From -> To | ΔMetric% | New Value | WS2 EHP Δ% | AoE / CD / Mana | Status |")
    print("|---|---:|---:|---:|---|---|")
    for sw in data.get("bestSwaps") or []:
        pm = sw.get("primaryMetric") or {}
        ss = sw.get("skillStats") or {}
        meta = f"{ss.get('aoe', 0)}m / {ss.get('cooldown', 0)}s / {fmt_num(ss.get('manaCost'), 0)}m"
        hz = [h.get("code") for h in (sw.get("hazards") or [])]
        stat_str = "SAFE" if sw.get("dropInSafe") else (", ".join((sw.get("breaks") or []) + hz) or "WARN")
        print(
            f"| {sw.get('fromSupport')} -> {sw.get('toSupport')} | {fmt_pct(sw.get('dPrimaryMetric'))} | "
            f"{fmt_num(pm.get('value'))} | {fmt_pct(sw.get('dWs2EHP'))} | {meta} | {stat_str} |"
        )


def print_tree(data: dict[str, Any]) -> None:
    base = data.get("baseline") or {}
    bpm = base.get("primaryMetric") or {}
    print(f"## Passive Tree Optimizer ({bpm.get('name')} = `{fmt_num(bpm.get('value'))}` | Min EHP `{fmt_num(min(base.get('ws1EHP') or 0, base.get('ws2EHP') or 0), 0)}`)")
    mode_lbl = {0: "Main", 1: "WS1", 2: "WS2"}

    for title, key in [("Best Unallocated (Offense)", "bestOffense"), ("Best Unallocated (Min EHP)", "bestEHP")]:
        rows = data.get(key) or []
        if rows:
            print("")
            print(f"### {title}")
            print("| Node | Mode | Pts | ΔDPS/pt | Total ΔDPS% | ΔMinEHP% | Notes | Stats |")
            print("|---|---|---:|---:|---:|---:|---|---|")
            for n in rows:
                notes = []
                if n.get("radiusLeap"):
                    notes.append("FromNothing")
                for h in n.get("hazards") or []:
                    notes.append(h.get("code"))
                note = ", ".join(notes) or "-"
                print(
                    f"| {n.get('name')} ({n.get('nodeId')}) | {mode_lbl.get(n.get('allocMode'), '?')} | "
                    f"{n.get('points')} | {fmt_pct(n.get('dpsPerPoint'))} | {fmt_pct(n.get('dPrimaryMetric'))} | "
                    f"{fmt_pct(n.get('dMinEHP'))} | {note} | {n.get('stats')} |"
                )

    weak = data.get("weakestAllocated") or []
    if weak:
        print("")
        print("### Weakest Allocated (Refund Candidates)")
        print("| Node | Mode | Pts | ΔDPS/pt | ΔMinEHP% | DualReqOK | Stats |")
        print("|---|---|---:|---:|---:|---|---|")
        for n in weak:
            req_s = "YES" if n.get("dualReqOk") else (", ".join(n.get("breaks") or []) or "NO")
            print(
                f"| {n.get('name')} ({n.get('nodeId')}) | {mode_lbl.get(n.get('allocMode'), '?')} | "
                f"{n.get('points')} | {fmt_pct(n.get('dpsPerPoint'))} | {fmt_pct(n.get('dMinEHP'))} | "
                f"{req_s} | {n.get('stats')} |"
            )

        print("")
        print(f"_0% only means no effect on `{bpm.get('name')}` or EHP. Cooldown, AoE, extra projectiles, movement and immunities are not scored._")

    promos = data.get("wsToMainPromotions") or []
    if promos:
        print("")
        print("### WS -> Main Travel Promotion Candidates (Frees 1 WS pt using 1 Main pt)")
        print(", ".join(f"{p.get('name')}({p.get('nodeId')},ws{p.get('currentMode')})" for p in promos[:15]))


def add_common_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--profile", default="auto", choices=["auto", "raw", "gemling_oil_ignite"], help="Profile preset (default: auto)")
    p.add_argument("--spec-index", type=int, default=None, help="Override Tree activeSpec index")
    p.add_argument("--metric", default=None, help="Override primary metric (e.g. ComboIgniteDPS, CombinedDPS, TotalDPS)")
    p.add_argument("--json", action="store_true", help="Output raw JSON instead of compact summary")


def main() -> int:
    parser = argparse.ArgumentParser(description="Universal PoE2 1.0.1 Headless Simulator CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_sum = sub.add_parser("summary", help="Summarize build stats, WS1/WS2, skills/statSets, combos, and hazards")
    p_sum.add_argument("build", help="XML file, raw code file, base64 code, pobb.in URL, or poe.ninja/poe2/pob URL")
    add_common_options(p_sum)

    p_diff = sub.add_parser("diff", help="Diff two builds with isolated per-change causal attribution")
    p_diff.add_argument("old_build", help="Baseline build")
    p_diff.add_argument("new_build", help="Modified build")
    p_diff.add_argument("--no-attribution", action="store_true", help="Skip one-by-one causal attribution")
    add_common_options(p_diff)

    p_whatif = sub.add_parser("whatif", help="Run clean object-mutation what-if scenarios against a build")
    p_whatif.add_argument("build", help="Baseline build")
    p_whatif.add_argument("--spec", default=None, help="JSON file with list of {name, mutations} scenarios")
    p_whatif.add_argument("--name", default="Inline What-If", help="Scenario name for inline flags")
    p_whatif.add_argument("--swap-support", action="append", help="SkillName:OldSupport->NewSupport")
    p_whatif.add_argument("--add-support", action="append", help="SkillName:SupportName")
    p_whatif.add_argument("--rem-support", action="append", help="SkillName:SupportName")
    p_whatif.add_argument("--set-gem", action="append", help="SkillName[:GemName]:level=20,corrupt=1,quality=20")
    p_whatif.add_argument("--set-catalyst", action="append", help="SlotName:Catalyst:20")
    p_whatif.add_argument("--set-runes", action="append", help="SlotName:Rune1,Rune2")
    p_whatif.add_argument("--set-anoint", action="append", help="SlotName:NotableName")
    p_whatif.add_argument("--replace-item", action="append", help="SlotName:@item_file.txt")
    p_whatif.add_argument("--unequip", action="append", help="SlotName")
    p_whatif.add_argument("--tree-add", action="append", help="nodeId[:main|ws1|ws2],...")
    p_whatif.add_argument("--tree-rem", action="append", help="nodeId,...")
    add_common_options(p_whatif)

    p_sup = sub.add_parser("supports", help="Evaluate current supports & 1-for-1 swaps + tier swaps")
    p_sup.add_argument("build", help="Build source")
    p_sup.add_argument("--skill", default=None, help="Target skill name (defaults to best primary skill)")
    p_sup.add_argument("--top", type=int, default=15, help="Top N swaps to output")
    add_common_options(p_sup)

    p_tree = sub.add_parser("tree", help="Optimize passive tree nodes respecting Main/WS1/WS2 & From Nothing")
    p_tree.add_argument("build", help="Build source")
    p_tree.add_argument("--mode", default="all", choices=["all", "main", "ws1", "ws2"], help="Allocation mode filter")
    p_tree.add_argument("--max-dist", type=int, default=5, help="Max path points for unallocated candidates")
    p_tree.add_argument("--top", type=int, default=15, help="Top N nodes per table")
    add_common_options(p_tree)

    args = parser.parse_args()
    options: dict[str, Any] = {
        "profile": args.profile,
        "specIndex": args.spec_index,
        "metric": args.metric,
    }

    with tempfile.TemporaryDirectory(prefix="pob2xml_") as tmp:
        tmp_dir = Path(tmp)
        job: dict[str, Any] = {"command": args.command, "options": options}

        if args.command == "summary":
            xml_p = tmp_dir / "build.xml"
            load_build_xml(args.build, xml_p)
            job["xmlPath"] = str(xml_p)
        elif args.command == "diff":
            old_p = tmp_dir / "old.xml"
            new_p = tmp_dir / "new.xml"
            load_build_xml(args.old_build, old_p)
            load_build_xml(args.new_build, new_p)
            job["oldXmlPath"] = str(old_p)
            job["newXmlPath"] = str(new_p)
            job["attribution"] = not args.no_attribution
        elif args.command == "whatif":
            xml_p = tmp_dir / "build.xml"
            load_build_xml(args.build, xml_p)
            job["xmlPath"] = str(xml_p)
            scenarios: list[dict[str, Any]] = []
            if args.spec:
                spec_data = json.loads(Path(args.spec).read_text(encoding="utf-8"))
                if isinstance(spec_data, list):
                    scenarios.extend(spec_data)
                elif isinstance(spec_data, dict):
                    scenarios.extend(spec_data.get("scenarios") or [spec_data])
            inline_mut = build_mutations_from_args(args)
            if inline_mut:
                scenarios.append({"name": args.name, "mutations": inline_mut})
            if not scenarios:
                raise SystemExit("No scenarios specified. Pass --spec or inline mutation flags.")
            job["scenarios"] = scenarios
        elif args.command == "supports":
            xml_p = tmp_dir / "build.xml"
            load_build_xml(args.build, xml_p)
            job["xmlPath"] = str(xml_p)
            job["skillName"] = args.skill
            job["top"] = args.top
        elif args.command == "tree":
            xml_p = tmp_dir / "build.xml"
            load_build_xml(args.build, xml_p)
            job["xmlPath"] = str(xml_p)
            job["mode"] = args.mode
            job["maxDist"] = args.max_dist
            job["top"] = args.top

        out = run_pob_sim(job)

    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.command == "summary":
        print_summary(out)
    elif args.command == "diff":
        print_diff(out)
    elif args.command == "whatif":
        print_whatif(out)
    elif args.command == "supports":
        print_supports(out)
    elif args.command == "tree":
        print_tree(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
