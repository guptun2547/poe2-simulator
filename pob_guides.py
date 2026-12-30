#!/usr/bin/env python3
"""Library of other players' builds: import many, see which choices they share, where they split, and what fits yours.

No single build is the standard. A choice counts by how many of the comparable builds make it, and --simulate measures
it on your own build.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from pob_common import CACHE_DIR, ROOT_DIR, BuildImportError, describe_import, fmt_num, fmt_pct, read_build_xml
from pob_sim import run_pob_sim

GUIDES_DIR = ROOT_DIR / "guides"
WORKERS = 3
KEY_STATS = [
    ("EHP", "TotalEHP"), ("Life", "Life"), ("Phys hit", "PhysicalMaximumHitTaken"), ("Chaos res", "ChaosResist"),
    ("Spirit", "Spirit"), ("Move speed", "EffectiveMovementSpeedMod"),
]


# --- Library ---------------------------------------------------------------------------------------------------------

def load_index(folder: Path) -> list[dict[str, Any]]:
    path = folder / "index.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def save_index(folder: Path, index: list[dict[str, Any]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _engine_stamp() -> str:
    files = [ROOT_DIR / n for n in ("pob_core.lua", "pob_sim.lua")]
    return ",".join(str(f.stat().st_mtime_ns) for f in files)


def profile_of(xml: str) -> dict[str, Any]:
    """What the build is made of. Cached until the build or the engine changes."""
    key = hashlib.sha256((_engine_stamp() + xml).encode("utf-8")).hexdigest()[:24]
    path = CACHE_DIR / "profiles" / f"{key}.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    path.parent.mkdir(parents=True, exist_ok=True)
    xml_path = path.with_suffix(".xml")
    xml_path.write_text(xml, encoding="utf-8")
    try:
        data = run_pob_sim({"command": "profile", "xmlPath": str(xml_path), "options": {"profile": "auto"}})
    finally:
        xml_path.unlink()
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def read_sources(args: argparse.Namespace) -> list[tuple[str, str | None]]:
    """(source, label) pairs. A list file holds one source per line, optionally followed by ' | label'; # starts a comment."""
    rows = [(s, args.label if len(args.sources) == 1 else None) for s in args.sources]
    if args.from_file:
        for line in args.from_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                src, _, label = line.partition(" | ")
                rows.append((src.strip(), label.strip() or None))
    return rows


def add_guides(folder: Path, sources: list[tuple[str, str | None]]) -> tuple[list[str], list[str]]:
    index = load_index(folder)
    known = {g["sha"]: g for g in index}
    added, failed = [], []
    for source, label in sources:
        shown = source if len(source) < 90 else source[:40] + "..."
        try:
            xml = read_build_xml(source)
            sha = hashlib.sha256(xml.encode("utf-8")).hexdigest()
            if sha in known:
                failed.append(f"{shown}: already in the library as {known[sha]['id']}")
                continue
            prof = profile_of(xml)
        except (BuildImportError, RuntimeError, OSError) as exc:
            failed.append(f"{shown}: {str(exc).splitlines()[0]}")
            continue
        char = prof["character"]
        gid = f"g{max([int(g['id'][1:]) for g in index] or [0]) + 1}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{gid}.xml").write_text(xml, encoding="utf-8")
        entry = {
            "id": gid, "label": label or f"{char.get('ascendClassName')} {prof['primaryMetric'].get('skillName')}",
            "source": source if source.startswith("http") else "file or code", "sha": sha,
        }
        index.append(entry)
        known[sha] = entry
        save_index(folder, index)
        added.append(f"{gid}: {entry['label']} ({char.get('ascendClassName')} Lv.{char.get('level')}, {prof['primaryMetric'].get('skillName')})")
        added.extend(f"    {note}" for note in describe_import(prof.get("initMeta") or {}))
    return added, failed


def load_guides(folder: Path) -> list[dict[str, Any]]:
    index = load_index(folder)

    def one(g: dict[str, Any]) -> dict[str, Any]:
        return {**g, "profile": profile_of((folder / f"{g['id']}.xml").read_text(encoding="utf-8"))}

    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(one, index))


# --- Comparison ------------------------------------------------------------------------------------------------------

def main_skills(p: dict[str, Any]) -> set[str]:
    return {s for s in str(p["primaryMetric"].get("skillName") or "").split(" + ") if s}


def item_title(item: dict[str, Any]) -> str:
    return str(item["name"]).split(",")[0].strip()


def choices_of(p: dict[str, Any]) -> dict[str, set[str]]:
    """Everything a player picked, by kind, in names that can be counted across builds."""
    out: dict[str, set[str]] = {k: set() for k in ("skill", "support", "unique", "keystone", "ascendancy", "notable", "anoint", "weapon")}
    for sk in p["skills"]:
        out["skill"].add(sk["name"])
        out["support"] |= {f"{sk['name']}: {s}" for s in sk["supports"]}
    for it in p["items"]:
        slot = re.sub(r" \d+$", "", it["slotName"])
        if it["rarity"] == "UNIQUE":
            out["unique"].add(f"{slot}: {item_title(it)}")
        if it.get("anoint"):
            out["anoint"].add(it["anoint"])
        if it["slotName"].startswith("Weapon"):
            hand = "set 2" if "Swap" in it["slotName"] else "set 1"
            out["weapon"].add(f"{hand}: {it.get('itemType') or it['baseName']}")
    for n in p["notables"]:
        out[n["kind"].lower()].add(n["name"])
    return out


def adoption(guides: list[dict[str, Any]], mine: dict[str, set[str]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    picks = [(g["id"], choices_of(g["profile"])) for g in guides]
    for kind in mine:
        counts: Counter[str] = Counter()
        users: dict[str, list[str]] = {}
        for gid, ch in picks:
            for name in ch[kind]:
                counts[name] += 1
                users.setdefault(name, []).append(gid)
        out[kind] = [
            {"name": n, "count": c, "share": round(100 * c / len(guides)), "guides": users[n], "mine": n in mine[kind]}
            for n, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
    return out


def direction(p: dict[str, Any], dps_mid: float, ehp_mid: float) -> str:
    """Damage or defence, relative to the middle of the group."""
    if not dps_mid or not ehp_mid:
        return "-"
    dps, ehp = p["primaryMetric"]["value"] / dps_mid, min_ehp(p) / ehp_mid
    if dps >= 1.1 and ehp >= 1.1:
        return "strong at both"
    if dps >= 1.1 or (dps > ehp * 1.2):
        return "damage"
    if ehp >= 1.1 or (ehp > dps * 1.2):
        return "defence"
    return "balanced"


def min_ehp(p: dict[str, Any]) -> float:
    vals = [float((p.get(w) or {}).get("TotalEHP") or 0) for w in ("ws1", "ws2")]
    return min([v for v in vals if v] or [0])


def pick_comparable(mine: dict[str, Any], guides: list[dict[str, Any]], use_all: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if use_all:
        return guides, []
    same = [g for g in guides if main_skills(mine) & main_skills(g["profile"])]
    return same, [g for g in guides if g not in same]


def build_scenarios(mine: dict[str, Any], guides: list[dict[str, Any]], rows: dict[str, list[dict[str, Any]]], min_count: int) -> list[dict[str, Any]]:
    """Popular choices this build lacks, as changes to this build."""
    scenarios = []
    for r in rows["support"]:
        skill, sup = r["name"].split(": ", 1)
        have = next((s["supports"] for s in mine["skills"] if s["name"] == skill), None)
        if r["mine"] or r["count"] < min_count or have is None or skill not in main_skills(mine):
            continue
        family = re.sub(r" [IV]+$", "", sup)
        same_family = [h for h in have if re.sub(r" [IV]+$", "", h) == family]
        base = {"kind": "support", "choice": r["name"], "count": r["count"]}
        if len(have) < 5 and not same_family:
            scenarios.append({**base, "name": f"{skill}: + {sup}", "mutations": {"setGems": [{"skillName": skill, "addSupport": {"name": sup}}]}})
            continue
        # Only drop a support that the builds using this one do without, otherwise the trade is not what they do
        others = [set(s["supports"]) for g in guides if g["id"] in r["guides"] for s in g["profile"]["skills"] if s["name"] == skill]
        droppable = same_family or [h for h in have if any(h not in o for o in others)] or have
        for old in droppable:
            scenarios.append({**base, "name": f"{skill}: {old} -> {sup}", "mutations": {"setGems": [{"skillName": skill, "swapSupport": {"from": old, "to": sup}}]}})
    for r in rows["unique"]:
        slot, name = r["name"].split(": ", 1)
        if r["mine"] or r["count"] < min_count or slot == "Jewel":
            continue
        donor = next(it for g in guides for it in g["profile"]["items"] if it["rarity"] == "UNIQUE" and item_title(it) == name and re.sub(r" \d+$", "", it["slotName"]) == slot)
        targets = [it["slotName"] for it in mine["items"] if re.sub(r" \d+$", "", it["slotName"]) == slot] or [donor["slotName"]]
        for target in targets[:3]:
            scenarios.append({"kind": "unique", "choice": r["name"], "count": r["count"], "name": f"{target}: {name}", "mutations": {"replaceItems": [{"slotName": target, "rawText": donor["raw"]}]}})
    for r in rows["anoint"]:
        if not r["mine"] and r["count"] >= min_count and any(it["slotName"] == "Amulet" for it in mine["items"]):
            scenarios.append({"kind": "anoint", "choice": r["name"], "count": r["count"], "name": f"Anoint: {r['name']}", "mutations": {"setAnoint": [{"slotName": "Amulet", "notable": r["name"]}]}})
    return scenarios


def simulate(xml_path: Path, scenarios: list[dict[str, Any]]) -> list[dict[str, Any]]:
    chunks = [scenarios[i::WORKERS] for i in range(WORKERS) if scenarios[i::WORKERS]]

    def run(chunk: list[dict[str, Any]]) -> list[dict[str, Any]]:
        job = {"command": "whatif", "xmlPath": str(xml_path), "options": {"profile": "auto"}, "scenarios": [{"name": s["name"], "mutations": s["mutations"]} for s in chunk]}
        return [{**s, "result": r} for s, r in zip(chunk, run_pob_sim(job)["scenarios"])]

    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        rows = [r for part in pool.map(run, chunks) for r in part]
    # Several swaps can bring the same choice in; keep the one that suits this build best
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        key = (r["kind"], r["choice"])
        value = -1e9 if r["result"].get("errors") else float(r["result"].get("dPrimaryMetric") or 0)
        if key not in best or value > best[key]["value"]:
            best[key] = {**r, "value": value}
    return sorted(best.values(), key=lambda r: -r["value"])


def compare(mine: dict[str, Any], xml_path: Path, guides: list[dict[str, Any]], args: argparse.Namespace) -> tuple[dict[str, Any], str]:
    group, other = pick_comparable(mine, guides, args.all)
    lines = [f"# Build directions: {mine['character'].get('ascendClassName')} {mine['primaryMetric'].get('skillName')}", ""]
    if not group:
        found = ", ".join(sorted({str(g["profile"]["primaryMetric"].get("skillName")) for g in guides})) or "none"
        raise BuildImportError(f"No build in the library shares your main skill. The library has: {found}. Add more with 'add', or compare with --all.")
    mine_choices = choices_of(mine)
    rows = adoption(group, mine_choices)
    n = len(group)
    lines.append(f"Compared with {n} build(s)." + (f" Left out {len(other)} with another main skill: {', '.join(g['id'] for g in other)}." if other else ""))
    if n < 3:
        lines.append(f"**Only {n} comparable build(s): this shows what those players chose, not a trend. Add more before following it.**")

    metric = mine["primaryMetric"].get("name")
    same_metric = [g["profile"] for g in group if g["profile"]["primaryMetric"].get("name") == metric]
    dps_mid = statistics.median([p["primaryMetric"]["value"] for p in same_metric] or [0])
    ehp_mid = statistics.median([min_ehp(g["profile"]) for g in group])
    lines += ["", "## The builds", "| Id | Build | Class | Lv | " + str(metric) + " | " + " | ".join(k for k, _ in KEY_STATS) + " | Leans to |", "|---|---|---|---:|---:|" + "---:|" * len(KEY_STATS) + "---|"]
    for gid, label, p in [("you", "**Your build**", mine), *((g["id"], g["label"], g["profile"]) for g in group)]:
        pm = p["primaryMetric"]
        val = fmt_num(pm["value"]) if pm.get("name") == metric else f"({pm.get('name')})"
        stats = [min_ehp(p) if s == "TotalEHP" else (p.get("ws2") or p.get("ws1") or {}).get(s) for _, s in KEY_STATS]
        lean = direction(p, dps_mid, ehp_mid) if pm.get("name") == metric and n >= 3 else "-"
        lines.append(f"| {gid} | {label} | {p['character'].get('ascendClassName')} | {p['character'].get('level')} | {val} | " + " | ".join(fmt_num(v, 2 if k == "Move speed" else 0) for (k, _), v in zip(KEY_STATS, stats)) + f" | {lean} |")
    lines.append("\n_Each build is calculated with the enemy and buff settings its author saved, so read the numbers as a rough guide._")

    need = n // 2 + 1
    titles = [("ascendancy", "Ascendancy"), ("keystone", "Keystones"), ("weapon", "Weapons"), ("skill", "Skills"), ("support", "Supports"), ("unique", "Uniques"), ("anoint", "Anoint"), ("notable", "Notables")]
    if n >= 2:
        lines += ["", "## Shared by most of them"]
        for kind, title in titles:
            common = [r for r in rows[kind] if r["count"] >= need]
            miss = [f"{r['name']} ({r['count']}/{n})" for r in common if not r["mine"]]
            if common:
                lines.append(f"- **{title}**: you have {len(common) - len(miss)} of {len(common)}." + (f" Missing: {', '.join(miss)}" if miss else ""))
        lines += ["", "## Where they split"]
        for kind, title in titles:
            split = [f"{r['name']} ({r['count']}/{n}{', you too' if r['mine'] else ''})" for r in rows[kind] if r["count"] < need]
            if split:
                lines.append(f"- **{title}**: {', '.join(split[:15])}" + (f" and {len(split) - 15} more" if len(split) > 15 else ""))
    else:
        lines += ["", "## Different from yours"]
        for kind, title in titles:
            miss = [r["name"] for r in rows[kind] if not r["mine"]]
            if miss:
                lines.append(f"- **{title}**: {', '.join(miss)}")
    lines += ["", "## Only in your build"]
    only = False
    for kind, title in titles:
        mine_only = sorted(mine_choices[kind] - {r["name"] for r in rows[kind]})
        if mine_only:
            only = True
            lines.append(f"- **{title}**: {', '.join(mine_only)}")
    if not only:
        lines.append("- Nothing: every choice you made also appears in the library.")

    sims: list[dict[str, Any]] = []
    if args.simulate:
        scenarios = build_scenarios(mine, group, rows, args.min_count)
        dropped = max(0, len(scenarios) - args.max_scenarios)
        sims = simulate(xml_path, scenarios[: args.max_scenarios]) if scenarios else []
        lines += ["", "## Their choices, simulated on your build", f"| Change | Used by | Δ{metric} | ΔEHP | Status |", "|---|---:|---:|---:|---|"]
        for s in sims:
            r = s["result"]
            if r.get("errors"):
                lines.append(f"| {s['name']} | {s['count']}/{n} | - | - | not simulated: {'; '.join(r['errors'])} |")
                continue
            issues = [*(r.get("breaks") or []), *(h.get("code") for h in r.get("hazards") or []), *(r.get("warnings") or [])]
            lines.append(f"| {s['name']} | {s['count']}/{n} | {fmt_pct(r.get('dPrimaryMetric'))} | {fmt_pct(r.get('dWs2EHP'))} | {', '.join(issues) or 'OK'} |")
        if not sims:
            lines.append("| nothing to test | | | | |")
        if dropped:
            lines.append(f"\n_{dropped} more changes were not tested; raise --max-scenarios to include them._")
        lines.append("\n_Each change alone. Jewels and passives are not swapped here: use `pob_sim.py tree` for passives._")
    drop = {"profile"}
    data = {"builds": [{k: v for k, v in g.items() if k not in drop} for g in group], "excluded": [g["id"] for g in other], "adoption": rows, "simulated": sims}
    return data, "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, default=GUIDES_DIR, help="Library folder (default: guides/)")
    sub = parser.add_subparsers(dest="command", required=True)
    p_add = sub.add_parser("add", help="Import builds")
    p_add.add_argument("sources", nargs="*", help="poe.ninja/poe2/pob, pobb.in, maxroll or poe2db links, PoB codes or files")
    p_add.add_argument("--label", default=None, help="Name for the build (one source only)")
    p_add.add_argument("--from-file", type=Path, default=None, help="Text file with one source per line, optionally '<source> | <label>'")
    sub.add_parser("list", help="Show the library")
    p_rem = sub.add_parser("remove", help="Remove builds by id")
    p_rem.add_argument("ids", nargs="+")
    p_cmp = sub.add_parser("compare", help="Compare your build with the library")
    p_cmp.add_argument("build", help="Your build: link, code or file")
    p_cmp.add_argument("--all", action="store_true", help="Also use builds with a different main skill")
    p_cmp.add_argument("--simulate", action="store_true", help="Test the choices you lack on your own build")
    p_cmp.add_argument("--min-count", type=int, default=1, help="Only simulate choices used by at least this many builds")
    p_cmp.add_argument("--max-scenarios", type=int, default=60)
    p_cmp.add_argument("--json", action="store_true")
    p_cmp.add_argument("--out", type=Path, default=ROOT_DIR / "output" / "guides_report.md")
    args = parser.parse_args()

    try:
        if args.command == "add":
            sources = read_sources(args)
            if not sources:
                parser.error("give at least one source, or --from-file")
            added, failed = add_guides(args.dir, sources)
            for line in added:
                print(f"Added {line}" if not line.startswith(" ") else line)
            for line in failed:
                print(f"NOT ADDED {line}", file=sys.stderr)
            return 1 if failed else 0
        if args.command == "remove":
            index = load_index(args.dir)
            unknown = set(args.ids) - {g["id"] for g in index}
            if unknown:
                raise BuildImportError(f"No such build: {', '.join(sorted(unknown))}")
            for gid in args.ids:
                (args.dir / f"{gid}.xml").unlink(missing_ok=True)
            save_index(args.dir, [g for g in index if g["id"] not in args.ids])
            return 0
        guides = load_guides(args.dir)
        if args.command == "list":
            for g in guides:
                p = g["profile"]
                print(f"{g['id']:4} {g['label']} | {p['character'].get('ascendClassName')} Lv.{p['character'].get('level')} | {p['primaryMetric'].get('skillName')} | {g['source']}")
            if not guides:
                print("The library is empty. Add builds with: pob_guides.py add <link> <link> ...")
            return 0
        xml = read_build_xml(args.build)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        xml_path = args.out.with_name("guides_build.xml")
        xml_path.write_text(xml, encoding="utf-8")
        data, text = compare(profile_of(xml), xml_path, guides, args)
        args.out.write_text(text, encoding="utf-8")
        print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else text + f"\nSaved: {args.out}")
        return 0
    except (BuildImportError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
