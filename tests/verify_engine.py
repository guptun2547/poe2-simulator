#!/usr/bin/env python3
"""Automated PoE2 1.0.1 Engine Verification Suite."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

FIXTURES = ROOT_DIR / "tests" / "fixtures"
BUILD8 = FIXTURES / "build8.xml"
BUILD9 = FIXTURES / "build9.xml"
REF_2FB89 = FIXTURES / "ref_2fb89.xml"


def run_sim_json(argv: list[str]) -> dict[str, Any]:
    cmd = [sys.executable, str(ROOT_DIR / "pob_sim.py"), *argv, "--json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(
            f"pob_sim.py {' '.join(argv)} failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        )
    return json.loads(proc.stdout)


def assert_true(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def make_synthetic_xml(
    base_xml_text: str,
    skill_groups: list[list[dict[str, str]]],
    extra_items: dict[str, str] | None = None,
    clear_slots: list[str] | None = None,
) -> str:
    root = ET.fromstring(base_xml_text)

    # Set activeSpec=1 or keep class-valid neutral minimal nodes if needed (preserve ClassStart + base stats)
    tree = root.find("./Tree")
    if tree is not None:
        tree.attrib["activeSpec"] = "1"
        specs = tree.findall("./Spec")
        if specs:
            spec = specs[0]
            # Keep only first 10 nodes to eliminate Gemling/Attack/Ignite tree bias cleanly
            raw_nodes = [x for x in (spec.attrib.get("nodes") or "").split(",") if x]
            spec.attrib["nodes"] = ",".join(raw_nodes[:1])
            spec.attrib["ascendClassId"] = "0"
            for el in list(spec):
                if el.tag in ("Sockets", "WeaponSet1", "WeaponSet2"):
                    for c in list(el):
                        el.remove(c)

    # Clear custom mods
    cfg = root.find("./Config")
    if cfg is not None:
        for cs in cfg.findall("./ConfigSet"):
            for el in list(cs):
                cs.remove(el)

    # Replace Skills cleanly
    skills = root.find("./Skills")
    if skills is not None:
        skills.attrib["activeSkillSet"] = "1"
        for ss in list(skills.findall("./SkillSet")):
            skills.remove(ss)
        ss1 = ET.SubElement(skills, "SkillSet", {"id": "1"})
        for g_cfg in skill_groups:
            g_attrib = {
                "enabled": "true",
                "includeInFullDPS": g_cfg[0].get("includeInFullDPS", "false"),
                "mainActiveSkill": "1",
                "mainActiveSkillCalcs": "1",
                "set1": "true",
                "set2": "true",
            }
            sk = ET.SubElement(ss1, "Skill", g_attrib)
            for g in g_cfg:
                attrib = {
                    "enabled": "true",
                    "enableGlobal1": "true",
                    "enableGlobal2": "true",
                    "level": g.get("level", "20"),
                    "quality": g.get("quality", "0"),
                    "corruptLevel": g.get("corruptLevel", "0"),
                    "count": "1",
                    "nameSpec": g["nameSpec"],
                    "gemId": g["gemId"],
                    "skillId": g["skillId"],
                }
                if g.get("variantId"):
                    attrib["variantId"] = g["variantId"]
                ET.SubElement(sk, "Gem", attrib)

    # Clear / replace items
    items_el = root.find("./Items")
    if items_el is not None:
        iset = items_el.find("./ItemSet")
        next_id = 500
        for item_node in items_el.findall("./Item"):
            try:
                next_id = max(next_id, int(item_node.attrib.get("id", "0")) + 1)
            except ValueError:
                pass
        if iset is not None:
            for slot_name in (clear_slots or []):
                for sl in iset.findall("./Slot"):
                    if sl.attrib.get("name") == slot_name:
                        sl.attrib["itemId"] = "0"
            for slot_name, raw_text in (extra_items or {}).items():
                iid = str(next_id)
                next_id += 1
                new_item = ET.SubElement(items_el, "Item", {"id": iid})
                new_item.text = "\n" + raw_text.strip() + "\n"
                found = False
                for sl in iset.findall("./Slot"):
                    if sl.attrib.get("name") == slot_name:
                        sl.attrib["itemId"] = iid
                        found = True
                if not found:
                    ET.SubElement(iset, "Slot", {"name": slot_name, "itemId": iid})

    return ET.tostring(root, encoding="unicode")


def test_1_build8_vs_build9(tmp_path: Path) -> None:
    print("[Test 1] build-8 vs build-9 Summary & Causal Attribution...")
    b8 = BUILD8
    b9 = BUILD9

    sum9 = run_sim_json(["summary", str(b9)])
    assert_true(sum9["initMeta"]["activeSpec"] == 2, f"Expected activeSpec=2, got {sum9['initMeta']}")
    st = sum9["state"]
    w1, w2 = st["ws1"], st["ws2"]
    assert_true(w2["Life"] == 3115, f"Expected Life=3115, got {w2['Life']}")
    assert_true(w2["FireResist"] == 75 and w2["FireResistOverCap"] == 9, f"Unexpected FireRes: {w2}")
    assert_true(w2["ColdResistOverCap"] == 25, f"Unexpected ColdOvercap: {w2}")
    assert_true(w2["LightningResistOverCap"] == 7, f"Unexpected LightOvercap: {w2}")
    assert_true(w2["ChaosResist"] == 75 and w2["ChaosResistOverCap"] == 9, f"Unexpected ChaosRes: {w2}")
    assert_true(w2["Str"] == 134 and w2["ReqStr"] == 131, f"Unexpected Str: {w2}")
    assert_true(w2["Dex"] == 93 and w2["ReqDex"] == 85, f"Unexpected Dex: {w2}")
    assert_true(w2["Int"] == 126 and w2["ReqInt"] == 120, f"Unexpected Int: {w2}")
    assert_true(w1["LifeRegenRecovery"] < 0 and w2["LifeRegenRecovery"] > 0, f"Berserk WS isolation failed: ws1={w1['LifeRegenRecovery']}, ws2={w2['LifeRegenRecovery']}")
    assert_true(st["gemColors"]["dominantSupportColor"] == "Red", f"Expected Red dominant supports: {st['gemColors']}")
    assert_true(len(st["breaks"]) == 0, f"Expected no breaks, got {st['breaks']}")
    assert_true(len(st["hazards"]) == 0, f"Expected no hazards on b9, got {st['hazards']}")
    cb = st["combos"][0]
    assert_true(cb["rateMod"] > 6.0, f"Expected active_skill_faster_burn_%_final 3x patch (rateMod>6), got {cb['rateMod']}")
    assert_true(cb["ComboIgniteDPSDoubled"] > cb["ComboIgniteDPS"] > cb["ComboIgniteDPSNoDouble"], f"Expected 39% double merging ordering, got {cb}")

    diff = run_sim_json(["diff", str(b8), str(b9)])
    ns = diff["newSummary"]
    assert_true(ns["dPrimaryMetric"] < -10.0, f"Expected negative build-8->9 delta, got {ns['dPrimaryMetric']}")
    assert_true(ns["dWs2EHP"] > 8.0 and ns["dLife"] == 237, f"Expected EHP>8% & +237 Life, got {ns}")

    attr_map = {a["label"]: a for a in diff["attributions"]}
    oil_swap = next((v for k, v in attr_map.items() if "Skill:Oil Grenade" in k), None)
    assert_true(oil_swap is not None and oil_swap["dPrimaryMetric"] < -10.0, f"Missing Oil Grenade attribution: {oil_swap}")
    assert_true(any(h["code"] == "BABY_IGNITE_HAZARD" for h in oil_swap.get("hazards") or []), f"Expected BABY_IGNITE_HAZARD when dropping Elemental Focus onto b8 rings: {oil_swap}")
    ring1 = next((v for k, v in attr_map.items() if "[Ring 1]" in k), None)
    ring2 = next((v for k, v in attr_map.items() if "[Ring 2]" in k), None)
    helm = next((v for k, v in attr_map.items() if "[Helmet]" in k), None)
    jewels_all = next((v for k, v in attr_map.items() if "All 2 Changed Jewels" in k), None)
    assert_true(ring1 and ring1["dPrimaryMetric"] < 0 and ring1["dLife"] > 0, f"Unexpected Ring 1 attribution: {ring1}")
    assert_true(ring2 and ring2["dPrimaryMetric"] < 0 and ring2["dLife"] > 0, f"Unexpected Ring 2 attribution: {ring2}")
    assert_true(helm and helm["dPrimaryMetric"] > 2.0, f"Unexpected Helmet attribution: {helm}")
    assert_true(jewels_all and jewels_all["dPrimaryMetric"] > 2.0, f"Unexpected Jewels attribution: {jewels_all}")
    print(f"  PASS: Combo {diff['oldSummary']['primaryMetric']['value']:.0f} -> {ns['primaryMetric']['value']:.0f} ({ns['dPrimaryMetric']:+.2f}%), EHP {ns['dWs2EHP']:+.2f}%")


def test_2_supports_whatif_tree(tmp_path: Path) -> None:
    print("[Test 2] supports, whatif (Catalysts/Runes/Baby-Ignite), and tree optimizer...")
    b9 = BUILD9

    sup = run_sim_json(["supports", str(b9), "--skill", "Oil Grenade", "--top", "25"])
    swaps = sup["bestSwaps"]
    has_elem_focus = any(s["toSupport"] == "Elemental Focus" and s["dPrimaryMetric"] > 10.0 for s in swaps)
    has_short_fuse_tier = any(s["fromSupport"] == "Short Fuse II" and s["toSupport"] == "Short Fuse I" and s["dPrimaryMetric"] > 10.0 for s in swaps)
    assert_true(has_elem_focus, f"Expected Elemental Focus swap in top swaps: {[s['fromSupport']+'->'+s['toSupport'] for s in swaps[:8]]}")
    assert_true(has_short_fuse_tier, f"Expected Short Fuse II -> Short Fuse I tier swap: {[s['fromSupport']+'->'+s['toSupport'] for s in swaps]}")

    flat_ring_raw = "\n".join([
        "Rarity: RARE",
        "Test Pyre Band",
        "Ruby Ring",
        "Adds 25 to 41 Fire Damage to Attacks",
        "+120 to maximum Life",
        "+35% to Fire Resistance",
        "+35% to Cold Resistance",
        "+35% to Lightning Resistance",
        "+25% to Chaos Resistance",
    ])
    spec = [
        {
            "name": "Flat Fire Ring + Encroaching Ground",
            "mutations": {"replaceItems": [{"slotName": "Ring 1", "rawText": flat_ring_raw}]},
        },
        {
            "name": "Flat Fire Ring + Elemental Focus",
            "mutations": {
                "replaceItems": [{"slotName": "Ring 1", "rawText": flat_ring_raw}],
                "setGems": [{"skillName": "Oil Grenade", "swapSupport": {"from": "Encroaching Ground", "to": "Elemental Focus"}}],
            },
        },
        {
            "name": "Catalyst Strip (Ring 1 Q0)",
            "mutations": {"setCatalyst": [{"slotName": "Ring 1", "catalyst": "None", "quality": 0}]},
        },
        {
            "name": "Helmet Runes Swap (2x Greater Iron)",
            "mutations": {"setRunes": [{"slotName": "Helmet", "runes": ["Greater Iron Rune", "Greater Iron Rune"]}]},
        },
    ]
    spec_path = tmp_path / "whatif_spec.json"
    spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    wi = run_sim_json(["whatif", str(b9), "--spec", str(spec_path)])
    sc_map = {s["name"]: s for s in wi["scenarios"]}

    s_a = sc_map["Flat Fire Ring + Encroaching Ground"]
    s_b = sc_map["Flat Fire Ring + Elemental Focus"]
    s_c = sc_map["Catalyst Strip (Ring 1 Q0)"]
    s_d = sc_map["Helmet Runes Swap (2x Greater Iron)"]

    assert_true(any(h["code"] == "BABY_IGNITE_HAZARD" for h in s_a["hazards"]) and not s_a["dropInSafe"], f"Expected BABY_IGNITE_HAZARD on flat fire + Encroaching Ground: {s_a}")
    assert_true(len(s_b["hazards"]) == 0 and s_b["dPrimaryMetric"] > 15.0, f"Expected Elemental Focus to clear hazard & boost DPS >15%: {s_b}")
    assert_true(s_c["minEleOvercap"] < wi["baseline"]["minEleOvercap"], f"Expected Xoph's catalyst removal to lower Fire/minEleOvercap: {s_c['minEleOvercap']} vs {wi['baseline']['minEleOvercap']}")
    assert_true(s_d["dPrimaryMetric"] != 0 or s_d["dWs2EHP"] != 0, f"Expected Helmet rune mutation to change stats: {s_d}")

    tr = run_sim_json(["tree", str(b9), "--mode", "all", "--max-dist", "3", "--top", "8"])
    assert_true(len(tr["bestOffense"]) > 0 and len(tr["bestEHP"]) > 0 and len(tr["weakestAllocated"]) > 0, "Expected non-empty tree results")
    for list_key in ("bestOffense", "bestEHP", "weakestAllocated"):
        for n in tr[list_key]:
            assert_true("Venom Draught" not in n["name"] and "Gemrot" not in n["name"], f"Excluded node leaked: {n}")
    full_tree = run_sim_json(["tree", str(b9), "--max-dist", "1", "--top", "60"])
    refundable = full_tree["weakestAllocated"]
    faster = [n for n in refundable if n["allocMode"] == 2 and "faster" in n["stats"]]
    assert_true(len(faster) >= 3 and all(n["dPrimaryMetric"] < -1.0 for n in faster), f"'Faster' ignite passives must cost DPS when refunded: {faster}")
    probe = next(n for n in faster if n["name"] == "Faster Ignites")
    exact = run_sim_json(["whatif", str(b9), "--tree-rem", ",".join(str(i) for i in probe["dependentIds"])])["scenarios"][0]
    assert_true(abs(exact["dPrimaryMetric"] - probe["dPrimaryMetric"]) < 0.05, f"tree and whatif disagree: {probe} vs {exact['dPrimaryMetric']}")
    refund_names = {n["name"] for n in refundable}
    assert_true(not refund_names & {"Kaom's Lesson", "Cold Tattoo of Tasalio", "Venom Draught of Stone"}, f"Quest bonuses are not refundable: {refund_names}")
    print(f"  PASS: Supports TierSwap OK, Baby-Ignite triggered & cleared, Catalyst/Rune muts OK, Tree nodes OK")


def test_3_reference_2fb89(tmp_path: Path) -> None:
    ref_p = REF_2FB89
    print("[Test 3] Reference Redviles 2fb89 check...")
    res = run_sim_json(["summary", str(ref_p)])
    assert_true(res["initMeta"]["activeSpec"] == 1, f"Expected activeSpec=1 on 2fb89: {res['initMeta']}")
    st = res["state"]
    assert_true(st["primaryMetric"]["name"] == "ComboIgniteDPS" and st["primaryMetric"]["value"] > 0, f"Unexpected 2fb89 primaryMetric: {st['primaryMetric']}")
    oil = next((s for s in st["skills"] if s["skillName"] == "Oil Grenade"), None)
    assert_true(oil and oil["effectiveLevel"] == 21, f"Expected Oil Grenade gem effectiveLevel 21 (20+1 corrupt), got {oil}")
    print(f"  PASS: 2fb89 ComboIgniteDPS = {st['primaryMetric']['value']:,.0f}, Oil Grenade gem EffLv={oil['effectiveLevel']}")


def test_4_multi_archetypes(tmp_path: Path) -> None:
    print("[Test 4] Universal multi-archetype generality (4 non-Gemling PoE2 1.0.1 builds)...")
    b9 = BUILD9
    base_xml = b9.read_text(encoding="utf-8")

    xbow_raw = "\n".join([
        "Rarity: RARE",
        "Test Crit Crossbow",
        "Bombard Crossbow",
        "Quality: +20% (augmented)",
        "100% increased Physical Damage",
        "Adds 40 to 90 Physical Damage",
        "+2.5% to Critical Hit Chance",
        "18% increased Attack Speed",
        "20% chance to double Projectiles of Merging Skills",
    ])
    sceptre_raw = "\n".join([
        "Rarity: RARE",
        "Test Minion Sceptre",
        "Rattling Sceptre",
        "Quality: +20% (augmented)",
        "Allies in your Presence deal 60% increased Damage",
        "+3 to Level of all Minion Skills",
        "40% increased Spirit",
    ])
    es_body_raw = "\n".join([
        "Rarity: RARE",
        "Test ES Robe",
        "Vile Robe",
        "Quality: +20% (augmented)",
        "+150 to maximum Energy Shield",
        "100% increased Energy Shield",
        "+40% to Fire Resistance",
        "+40% to Cold Resistance",
    ])
    wand_raw = "\n".join([
        "Rarity: RARE",
        "Test Chaos Staff",
        "Vile Robe",  # actually use Rattling Sceptre/blank or keep clear
    ])

    # Archetype A: Pure Hit/Crit Merging Crossbow (Shockburst Shards / Fragmentation Rounds)
    xml_a = make_synthetic_xml(
        base_xml,
        skill_groups=[[
            {"nameSpec": "Fragmentation Rounds", "gemId": "Metadata/Items/Gems/SkillGemFragmentationRounds", "skillId": "FragmentationRoundsAmmoPlayer", "variantId": "FragmentationRounds"}
        ]],
        extra_items={"Weapon 1": xbow_raw},
        clear_slots=["Weapon 1 Swap", "Weapon 2 Swap", "Jewel 36044", "Jewel 60735", "Jewel 2491"],
    )
    p_a = tmp_path / "arch_merging.xml"
    p_a.write_text(xml_a, encoding="utf-8")
    res_a = run_sim_json(["summary", str(p_a)])
    st_a = res_a["state"]
    assert_true(res_a["profMeta"]["appliedProfile"] == "none", f"Should not auto-apply Gemling profile: {res_a['profMeta']}")
    assert_true(len(st_a["combos"]) == 0, f"Unexpected combos in Archetype A: {st_a['combos']}")
    assert_true(st_a["primaryMetric"]["name"] in ("MergedTotalDPS", "CombinedDPS", "TotalDPS"), f"Wrong metric A: {st_a['primaryMetric']}")
    assert_true(st_a["primaryMetric"]["value"] > 0, f"Expected >0 DPS in Archetype A: {st_a['primaryMetric']}")

    # Archetype B: Multi-StatSet Grenade (Cluster Grenade)
    xml_b = make_synthetic_xml(
        base_xml,
        skill_groups=[[
            {"nameSpec": "Cluster Grenade", "gemId": "Metadata/Items/Gems/SkillGemClusterGrenade", "skillId": "ClusterGrenadePlayer", "variantId": "ClusterGrenade"}
        ]],
        extra_items={"Weapon 1": xbow_raw},
        clear_slots=["Weapon 1 Swap", "Weapon 2 Swap", "Jewel 36044", "Jewel 60735", "Jewel 2491"],
    )
    p_b = tmp_path / "arch_cluster.xml"
    p_b.write_text(xml_b, encoding="utf-8")
    res_b = run_sim_json(["summary", str(p_b)])
    cg = next((s for s in res_b["state"]["skills"] if s["skillName"] == "Cluster Grenade"), None)
    assert_true(cg and len(cg["statSets"]) >= 2, f"Expected >=2 statSets for Cluster Grenade: {cg}")
    assert_true(all((ss.get("TotalDPS") or 0) > 0 for ss in cg["statSets"]), f"Expected positive DPS across statSets: {cg['statSets']}")

    # Archetype C: Chaos Spell DoT + ES (Essence Drain + Contagion FullDPS)
    xml_c = make_synthetic_xml(
        base_xml,
        skill_groups=[
            [{"nameSpec": "Essence Drain", "gemId": "Metadata/Items/Gems/SkillGemEssenceDrain", "skillId": "EssenceDrainPlayer", "variantId": "EssenceDrain", "includeInFullDPS": "true"}],
            [{"nameSpec": "Contagion", "gemId": "Metadata/Items/Gems/SkillGemContagion", "skillId": "ContagionPlayer", "variantId": "Contagion", "includeInFullDPS": "true"}],
        ],
        extra_items={"Body Armour": es_body_raw},
        clear_slots=["Weapon 1", "Weapon 1 Swap", "Jewel 36044", "Jewel 60735", "Jewel 2491"],
    )
    p_c = tmp_path / "arch_chaos.xml"
    p_c.write_text(xml_c, encoding="utf-8")
    res_c = run_sim_json(["summary", str(p_c)])
    st_c = res_c["state"]
    assert_true(res_c["profMeta"]["appliedProfile"] == "none", f"Should not apply Gemling profile to Chaos DoT: {res_c['profMeta']}")
    assert_true(st_c["ws1"]["EnergyShield"] > 400, f"Expected ES > 400 with Vile Robe: {st_c['ws1']['EnergyShield']}")
    assert_true(st_c["primaryMetric"]["name"] in ("FullDPS", "TotalDotDPS", "CombinedDPS") and st_c["primaryMetric"]["value"] > 0, f"Unexpected Archetype C metric: {st_c['primaryMetric']}")

    # Archetype D: Minion Build (Skeletal Arsonist)
    xml_d = make_synthetic_xml(
        base_xml,
        skill_groups=[[
            {"nameSpec": "Skeletal Arsonist", "gemId": "Metadata/Items/Gems/SkillGemSkeletalArsonist", "skillId": "SummonSkeletalArsonistsPlayer", "variantId": "SkeletalArsonist"}
        ]],
        extra_items={"Weapon 1": sceptre_raw},
        clear_slots=["Weapon 1 Swap", "Weapon 2 Swap", "Jewel 36044", "Jewel 60735", "Jewel 2491"],
    )
    p_d = tmp_path / "arch_minion.xml"
    p_d.write_text(xml_d, encoding="utf-8")
    res_d = run_sim_json(["summary", str(p_d)])
    st_d = res_d["state"]
    assert_true(st_d["primaryMetric"]["name"] == "MinionCombinedDPS" and st_d["primaryMetric"]["value"] > 0, f"Expected MinionCombinedDPS > 0: {st_d['primaryMetric']}")
    sa = next((s for s in st_d["skills"] if s["skillName"] == "Skeletal Arsonist"), None)
    assert_true(sa and sa["statSets"][0].get("Minion") and sa["statSets"][0]["Minion"]["ActiveLimit"] >= 1, f"Missing Minion stats: {sa}")

    print(
        f"  PASS: A={st_a['primaryMetric']['name']}({st_a['primaryMetric']['value']:.0f}), "
        f"B={len(cg['statSets'])} statSets, C={st_c['primaryMetric']['name']}({st_c['primaryMetric']['value']:.0f}), "
        f"D={st_d['primaryMetric']['name']}({st_d['primaryMetric']['value']:.0f})"
    )


def test_5_advisor_and_eval(tmp_path: Path) -> None:
    print("[Test 5] pob_advisor.py --no-trade & pob_eval_items.lua hazard check...")
    b9 = BUILD9
    out_dir = tmp_path / "advisor_out"
    cmd = [sys.executable, str(ROOT_DIR / "pob_advisor.py"), str(b9), "--no-trade", "--out-dir", str(out_dir)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert_true(proc.returncode == 0, f"pob_advisor.py failed: {proc.stdout}\n{proc.stderr}")
    analysis = json.loads((out_dir / "analysis.json").read_text(encoding="utf-8"))
    assert_true(analysis["errors"] == [], f"Unexpected scanner errors: {analysis['errors']}")
    assert_true(analysis["primaryMetric"]["name"] == "ComboIgniteDPS", f"Unexpected analysis primaryMetric: {analysis['primaryMetric']}")
    assert_true((out_dir / "report.md").is_file() and len((out_dir / "report.md").read_text(encoding="utf-8")) > 500, "report.md missing/empty")

    # Test pob_eval_items.lua with Clean ring vs Flat-Fire ring on build-9 (has Encroaching Ground)
    cands = [
        {
            "id": "clean_ring",
            "slotName": "Ring 1",
            "rawText": "Rarity: RARE\nClean Pearl\nPearl Ring\n+120 to maximum Life\n+40% to Fire Resistance\n+40% to Cold Resistance\n+25% to Chaos Resistance",
        },
        {
            "id": "fire_ring",
            "slotName": "Ring 1",
            "rawText": "Rarity: RARE\nDanger Pearl\nPearl Ring\nAdds 25 to 41 Fire Damage to Attacks\n+120 to maximum Life\n+40% to Fire Resistance\n+40% to Cold Resistance\n+25% to Chaos Resistance",
        },
    ]
    cand_path = tmp_path / "cands.json"
    eval_path = tmp_path / "eval.json"
    opts_path = tmp_path / "opts.json"
    cand_path.write_text(json.dumps(cands), encoding="utf-8")
    opts_path.write_text(json.dumps({"profile": "auto"}), encoding="utf-8")

    lua_path = ";".join([str(ROOT_DIR / "shims" / "?.lua"), "../runtime/lua/?.lua", "../runtime/lua/?/init.lua", "./?.lua"])
    env = os.environ.copy()
    env["LUA_PATH"] = lua_path
    ep = subprocess.run(
        ["/opt/homebrew/bin/luajit", str(ROOT_DIR / "pob_eval_items.lua"), str(b9), str(cand_path), str(eval_path), str(opts_path)],
        cwd=str(ROOT_DIR / "vendor" / "PathOfBuilding-PoE2" / "src"),
        env=env, capture_output=True, text=True, check=False,
    )
    assert_true(ep.returncode == 0, f"pob_eval_items.lua failed: {ep.stdout}\n{ep.stderr}")
    eval_rows = {r["id"]: r for r in json.loads(eval_path.read_text(encoding="utf-8"))}
    assert_true(eval_rows["clean_ring"]["parsedOk"] and len(eval_rows["clean_ring"].get("hazards") or []) == 0, f"Clean ring unexpected hazards: {eval_rows['clean_ring']}")
    assert_true(eval_rows["fire_ring"]["parsedOk"] and any(h["code"] == "BABY_IGNITE_HAZARD" for h in eval_rows["fire_ring"].get("hazards") or []), f"Flat-fire ring missing BABY_IGNITE_HAZARD: {eval_rows['fire_ring']}")
    assert_true(not eval_rows["fire_ring"]["dropInSafe"], "Flat-fire ring must not be dropInSafe on Encroaching Ground!")
    assert_true(abs(eval_rows["clean_ring"]["dTotalEHP"]) < 60 and eval_rows["clean_ring"]["TotalEHP"] > 1000, f"EHP was not calculated: {eval_rows['clean_ring']['TotalEHP']}")
    assert_true(any(abs(r["dTotalEHP"]) < 60 and r["dTotalEHP"] != 0 for r in analysis["statSensitivity"]), "Stat sensitivity must see EHP")
    print("  PASS: pob_advisor.py clean & pob_eval_items.lua caught BABY_IGNITE_HAZARD cleanly")


def test_6_metric_consistency(tmp_path: Path) -> None:
    print("[Test 6] Metric consistency for DoT, FullDPS and minion builds...")
    base_xml = BUILD9.read_text(encoding="utf-8")
    clear = ["Weapon 1", "Weapon 1 Swap", "Weapon 2 Swap", "Jewel 36044", "Jewel 60735", "Jewel 2491"]
    ed = {"nameSpec": "Essence Drain", "gemId": "Metadata/Items/Gems/SkillGemEssenceDrain", "skillId": "EssenceDrainPlayer", "variantId": "EssenceDrain"}
    contagion = {"nameSpec": "Contagion", "gemId": "Metadata/Items/Gems/SkillGemContagion", "skillId": "ContagionPlayer", "variantId": "Contagion"}
    arsonist = {"nameSpec": "Skeletal Arsonist", "gemId": "Metadata/Items/Gems/SkillGemSkeletalArsonist", "skillId": "SummonSkeletalArsonistsPlayer", "variantId": "SkeletalArsonist"}

    def write(name: str, groups: list[list[dict[str, str]]]) -> Path:
        p = tmp_path / name
        p.write_text(make_synthetic_xml(base_xml, groups, clear_slots=clear), encoding="utf-8")
        return p

    # The DoT lives in statSet 2: support and passive sweeps must score it, not the 0-DoT projectile
    dot = write("dot.xml", [[ed], [contagion]])
    sup = run_sim_json(["supports", str(dot), "--top", "10"])
    base = sup["baseline"]["primaryMetric"]
    assert_true(base["name"] == "TotalDotDPS" and base["statSetIndex"] == 2, f"Unexpected DoT metric: {base}")
    assert_true(sup["bestSwaps"][0]["dPrimaryMetric"] > 5.0, f"Expected a useful DoT support: {sup['bestSwaps'][:3]}")
    deltas = [x["dPrimaryMetric"] for x in sup["bestSwaps"]]
    assert_true(deltas == sorted(deltas, reverse=True), f"Swaps not sorted: {deltas}")

    # A secondary skill is measured against its own damage
    sec = run_sim_json(["supports", str(dot), "--skill", "Contagion", "--top", "5"])
    sec_pm = sec["baseline"]["primaryMetric"]
    assert_true(sec_pm["skillName"] == "Contagion" and sec["bestSwaps"][0]["dPrimaryMetric"] > 0, f"Contagion judged by another skill: {sec_pm}, {sec['bestSwaps'][:2]}")

    # FullDPS counts DoT once
    full = write("full.xml", [[dict(ed, includeInFullDPS="true")], [dict(contagion, includeInFullDPS="true")]])
    st = run_sim_json(["summary", str(full)])["state"]
    rows = {s["skillName"]: s["statSets"] for s in st["skills"]}
    expected = rows["Essence Drain"][0]["CombinedDPS"] + rows["Contagion"][0]["CombinedDPS"]
    assert_true(abs(st["fullDPS"] - expected) < 1.0, f"FullDPS {st['fullDPS']} != {expected}")

    # Persistent minions scale with gem Count and keep their metric in item evaluation
    one = write("m1.xml", [[arsonist]])
    three = tmp_path / "m3.xml"
    three.write_text(one.read_text(encoding="utf-8").replace('count="1"', 'count="3"'), encoding="utf-8")
    v1 = run_sim_json(["summary", str(one)])["state"]["primaryMetric"]["value"]
    v3 = run_sim_json(["summary", str(three)])["state"]["primaryMetric"]["value"]
    assert_true(v1 > 0 and abs(v3 / v1 - 3) < 0.01, f"Minion count not applied: {v1} -> {v3}")
    ring = "Rarity: RARE\nPlain Band\nRuby Ring\n+50 to maximum Life"
    spec = tmp_path / "ring.json"
    spec.write_text(json.dumps([{"name": "ring", "mutations": {"replaceItems": [{"slotName": "Ring 1", "rawText": ring}]}}]), encoding="utf-8")
    wi = run_sim_json(["whatif", str(one), "--spec", str(spec)])["scenarios"][0]
    assert_true(wi["primaryMetric"]["name"] == "MinionCombinedDPS" and abs(wi["dPrimaryMetric"]) < 5, f"Life ring must not zero minion DPS: {wi['primaryMetric']}")
    print(f"  PASS: DoT best swap {deltas[0]:+.1f}%, FullDPS {st['fullDPS']:.1f}, minions x3 = {v3:.0f}")


def test_7_right_weapon_set_and_missing_skills(tmp_path: Path) -> None:
    print("[Test 7] Weapon set of a skill, gems switched off, Merging with Ignite, skills PoB cannot calculate...")
    base_xml = BUILD9.read_text(encoding="utf-8")
    ice = {"nameSpec": "Ice Shot", "gemId": "Metadata/Items/Gems/SkillGemIceShot", "skillId": "IceShotPlayer", "variantId": "IceShot"}
    squire = {"nameSpec": "Summon Squire", "gemId": "Metadata/Items/Gems/SkillGemAscendancySquireCompanion", "skillId": "SquireCompanionPlayer", "variantId": "SquireCompanion"}
    weapons = ["Weapon 1", "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap"]
    weak, strong = ("Rarity: RARE\n%s\nGuardian Bow\nAdds %s Damage" % x for x in (("Weak Bow", "100 to 101 Fire"), ("Strong Bow", "400 to 401 Cold")))

    def summary(name: str, xml: str) -> dict[str, Any]:
        path = tmp_path / f"{name}.xml"
        path.write_text(xml, encoding="utf-8")
        return run_sim_json(["summary", str(path)])["state"]

    def bows(one: str, two: str) -> str:
        return make_synthetic_xml(base_xml, [[ice]], extra_items={"Weapon 1": one, "Weapon 1 Swap": two}, clear_slots=weapons)

    # A skill enabled in both sets is measured with the better weapon, wherever it is
    second, first = summary("second", bows(weak, strong)), summary("first", bows(strong, weak))
    pm2, pm1 = second["primaryMetric"], first["primaryMetric"]
    assert_true((pm1["weaponSet"], pm2["weaponSet"]) == (1, 2), f"Wrong weapon set: {pm1}, {pm2}")
    assert_true(pm1["value"] > 0 and abs(pm2["value"] / pm1["value"] - 1) < 0.001, f"The set changes the damage of the same bow: {pm1}, {pm2}")
    sup = run_sim_json(["supports", str(tmp_path / "second.xml"), "--top", "3"])
    assert_true(sup["baseline"]["primaryMetric"]["weaponSet"] == 2 and sup["bestSwaps"][0]["dPrimaryMetric"] > 5, f"Supports judged with the other bow: {sup['bestSwaps'][:2]}")

    # PoB ignores a gem that is switched off
    oil = re.search(r'<Gem [^>]*nameSpec="Oil Grenade"[^>]*/>', base_xml)
    assert_true(oil is not None, "The fixture has no Oil Grenade")
    shot = summary("no_oil", base_xml.replace(oil.group(0), oil.group(0).replace('enabled="true"', 'enabled="false"'), 1))
    names = [s["skillName"] for s in shot["skills"]]
    assert_true(not shot["combos"] and "Oil Grenade" not in names, f"A disabled gem is still used: {names}")

    # The Ignite of a Merging skill counts on top of all its merged projectiles
    pm = shot["primaryMetric"]
    row = next(s for s in shot["skills"] if s["groupIndex"] == pm["groupIndex"])["statSets"][pm["statSetIndex"] - 1]
    assert_true(pm["name"] == "MergedWithIgniteDPS" and pm["skillName"] == "Incendiary Shot", f"Unexpected metric: {pm}")
    merged = row["mergedProjectilesExpected"]
    assert_true(abs(pm["value"] / (row["MergedTotalDPS"] + row["IgniteDPS"] * merged) - 1) < 0.01, f"Merged hits or their Ignite are missing: {pm}, {row}")

    # PoB has no figure for the Squire: name it rather than pass off another number as the build's damage
    lone = summary("squire", make_synthetic_xml(base_xml, [[squire]], clear_slots=weapons))
    problem = next(s for s in lone["skills"] if s["skillName"] == "Summon Squire")["problem"]
    assert_true(problem["code"] == "minion" and "Summon Squire" in lone["primaryMetric"]["missing"], f"The Squire is not reported: {lone['primaryMetric']}")
    assert_true("missing" not in pm and "missing" not in pm1, "A build with real damage is reported as unknown")
    print(f"  PASS: set 2 bow {pm2['value']:.0f}, Merging with Ignite {pm['value']:.0f}")


TESTS = [
    test_1_build8_vs_build9,
    test_2_supports_whatif_tree,
    test_3_reference_2fb89,
    test_4_multi_archetypes,
    test_5_advisor_and_eval,
    test_6_metric_consistency,
    test_7_right_weapon_set_and_missing_skills,
]


def run_one(test: Any) -> str | None:
    start = time.time()
    try:
        with tempfile.TemporaryDirectory(prefix="pob2verify_") as tmp:
            test(Path(tmp))
    except Exception:
        return f"{test.__name__} FAILED ({time.time() - start:.0f}s)\n{traceback.format_exc()}"
    print(f"  {test.__name__} finished in {time.time() - start:.0f}s")
    return None


def main() -> int:
    """Run every test (each is independent) and report all failures. Pass name fragments to filter."""
    wanted = sys.argv[1:]
    tests = [t for t in TESTS if not wanted or any(w in t.__name__ for w in wanted)]
    if not tests:
        print(f"No test matches {wanted}")
        return 2
    workers = max(1, min(len(tests), (os.cpu_count() or 2) // 2))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        failures = [f for f in pool.map(run_one, tests) if f]
    for failure in failures:
        print("\n" + failure)
    print(f"\n{len(tests) - len(failures)}/{len(tests)} tests passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
