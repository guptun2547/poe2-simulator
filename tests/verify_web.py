#!/usr/bin/env python3
"""Checks of the web page's server, local and hosted. Runs the real engine; never contacts another site."""

from __future__ import annotations

import base64
import http.client
import importlib.util
import json
import re
import sys
import threading
import time
import traceback
import zlib
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "tests"))

import pob_web
from pob_sim import run_pob_sim
from verify_engine import make_synthetic_xml

BUILD9 = ROOT_DIR / "tests" / "fixtures" / "build9.xml"


def check(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)


def pob_code(xml: str) -> str:
    return base64.urlsafe_b64encode(zlib.compress(xml.encode("utf-8"), 9)).decode("ascii")


class Page:
    """What the browser does: plain HTTP to the local server."""

    def __init__(self, sim: pob_web.Simulator | None = None, server: Any = None) -> None:
        self.server = server or pob_web.make_server(0, sim)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def call(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
        try:
            data = json.dumps(body) if body is not None else None
            conn.request(method, path, data, {"Content-Type": "application/json", **(headers or {})})
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def post(self, path: str, body: Any, want: int = 200) -> dict[str, Any]:
        status, raw = self.call("POST", path, body)
        check(status == want, f"{path}: HTTP {status}, expected {want}: {raw[:300]!r}")
        return json.loads(raw)


def test_1_same_numbers_as_cli() -> None:
    page, xml = Page(), BUILD9.read_text(encoding="utf-8")
    source = pob_code(xml)
    got = page.post("/api/build", {"source": source})
    want = run_pob_sim({"command": "summary", "xmlPath": str(BUILD9), "options": {"profile": "auto", "target": "neutral"}})
    for part in ("ws1", "ws2", "primaryMetric", "hazards", "breaks"):
        check(got["state"][part] == want["state"][part], f"{part} differs from the summary command")

    helmet = next(i for i in got["items"] if i["slotName"] == "Helmet")
    check(helmet["sockets"] == len(helmet["runes"]) > 0, f"helmet sockets: {helmet['runes']}")
    for item in got["items"]:
        valid = {r["name"] for r in item["validRunes"]}
        check(all(r == "None" or r in valid for r in item["runes"]), f"{item['slotName']}: a worn rune is not offered")
    options = {o["groupIndex"]: o["names"] for o in got["supportOptions"]}
    for skill in got["state"]["skills"]:
        check(all(n in got["supportInfo"] for n in options[skill["groupIndex"]]), "a support is offered without its text")

    runes = [*helmet["runes"][:-1], "Greater Rebirth Rune"]
    mutations = {"setRunes": [{"slotName": "Helmet", "runes": runes}]}
    web = page.post("/api/whatif", {"source": source, "mutations": mutations})
    job = {"command": "whatif", "xmlPath": str(BUILD9), "options": {"profile": "auto", "target": "neutral"}, "scenarios": [{"name": "x", "mutations": mutations}]}
    cli = run_pob_sim(job)["scenarios"][0]
    for key in ("ws1Regen", "ws2Regen", "ws2EHP", "ws2Life", "primaryMetric"):
        check(web[key] == cli[key], f"{key}: page {web[key]}, command {cli[key]}")
    check(web["state"]["ws2"]["Life"] == cli["ws2Life"], "the full stats are not those of the changed build")
    check(web["ws2Regen"] > got["state"]["ws2"]["LifeRegenRecovery"], "a regen rune did not raise regen")


def test_2_changes_that_cannot_be_made() -> None:
    page, source = Page(), BUILD9.read_text(encoding="utf-8")
    ask = lambda mutations, want=200: page.post("/api/whatif", {"source": source, "mutations": mutations}, want)
    check("Unknown rune" in ask({"setRunes": [{"slotName": "Helmet", "runes": ["No Such Rune"]}]})["errors"][0], "unknown rune accepted")
    core = "Tzamoto's Soul Core of Ferocity"
    twice = ask({"setRunes": [{"slotName": "Helmet", "runes": [core, core]}]})
    check(any("More runes than the game allows" in w for w in twice["warnings"]), f"no warning for a rune over its limit: {twice['warnings']}")
    once = ask({"setRunes": [{"slotName": "Helmet", "runes": [core, "None"]}]})
    check(not once["warnings"], f"warning for an allowed rune: {once['warnings']}")
    check(ask({"replaceItems": [{"slotName": "Ring 1", "rawText": "hello"}]})["errors"], "nonsense item accepted")
    ask({"setTypo": []}, 400)
    ask({}, 400)
    ask({"setRunes": "Helmet"}, 400)


def test_3_other_archetypes() -> None:
    page, base = Page(), BUILD9.read_text(encoding="utf-8")
    drain = {"nameSpec": "Essence Drain", "gemId": "Metadata/Items/Gems/SkillGemEssenceDrain", "skillId": "EssenceDrainPlayer", "variantId": "EssenceDrain"}
    xml = make_synthetic_xml(base, skill_groups=[[drain]], clear_slots=["Weapon 1", "Weapon 1 Swap", "Weapon 2 Swap"])
    got = page.post("/api/build", {"source": xml})
    check(got["profMeta"]["appliedProfile"] == "none", "the Gemling profile leaked into another build")
    check(not any(i["slotName"].endswith("Swap") for i in got["items"]), "a second weapon set appeared")
    skill = next(s for s in got["state"]["skills"] if s["skillName"] == "Essence Drain")
    names = next(o["names"] for o in got["supportOptions"] if o["groupIndex"] == skill["groupIndex"])
    check(bool(names) and "Short Fuse II" not in names, "grenade supports offered to a spell")
    res = page.post("/api/whatif", {"source": xml, "mutations": {"setGems": [{"groupIndex": skill["groupIndex"], "level": 10}]}})
    check(res["dPrimaryMetric"] < 0, f"ten gem levels less did not cost damage: {res['dPrimaryMetric']}")


def test_4_bad_input_and_other_sites() -> None:
    calls: list[Any] = []
    page = Page(pob_web.Simulator(engine=lambda job: calls.append(job) or {}))
    code = pob_code(BUILD9.read_text(encoding="utf-8"))
    for bad in ("", "   ", "hello", code[:900], str(BUILD9), "/etc/passwd", "file:///etc/passwd", "http://localhost:1/x",
                "https://example.com/pob/x", "https://poe.ninja/poe2/builds/a/character/b/c", "<html></html>"):
        answer = page.post("/api/build", {"source": bad}, 400)
        check(bool(answer["error"]), f"no message for {bad[:40]!r}")
    for body in ([1], {"source": 5}, {}):
        page.post("/api/build", body, 400)
    check(not calls, "the engine ran for input that is not a build")

    good = {"source": code}
    for headers in ({"Origin": "https://evil.example"}, {"Host": "evil.example"}, {"Content-Type": "text/plain"}):
        status, _ = page.call("POST", "/api/build", good, headers)
        check(status == 403, f"accepted a request with {headers}")
    check(page.call("GET", "/../pob_web.py")[0] == 404 and page.call("GET", "/tests/fixtures/build9.xml")[0] == 404, "served a file it should not")
    check(page.call("GET", "/")[0] == 200 and page.call("GET", "/app.js")[0] == 200, "the page itself is missing")
    check(page.server.server_address[0] == "127.0.0.1", "reachable from other computers")

    page.post("/api/build", good)
    page.post("/api/build", good)
    check(len(calls) == 1, f"the same build was calculated {len(calls)} times")

    def broken(job: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("engine stopped")

    failure = Page(pob_web.Simulator(engine=broken)).post("/api/build", good, 500)
    check("engine" in failure["error"] and failure["code"] == "engine", "an engine failure has no message")

    bomb = base64.b64encode(zlib.compress(b"<PathOfBuilding2>" + b" " * (64 * 1024 * 1024), 9)).decode("ascii")
    check(page.post("/api/build", {"source": bomb}, 400)["code"] == "bad_code", "a small code that unpacks to 64 MB was accepted")
    xml = BUILD9.read_text(encoding="utf-8")
    for version in ("0_0", "../1_0", "9_9"):
        old = re.sub(r'treeVersion="[^"]*"', f'treeVersion="{version}"', xml)
        check(page.post("/api/build", {"source": old}, 400)["code"] == "old_tree", f"accepted passive tree {version}")
    check(len(calls) == 1, "the engine ran for a build it has no data for")


def test_5_same_target_for_every_build() -> None:
    page, source = Page(), BUILD9.read_text(encoding="utf-8")

    def combo(**options: Any) -> dict[str, Any]:
        return run_pob_sim({"command": "summary", "xmlPath": str(BUILD9), "options": {"profile": "auto", **options}})["state"]["combos"][0]

    # The same build must score the same whatever enemy its owner had set in PoB
    owner = '<Input name="enemyIsBoss" string="Uber"/><Input name="enemyFireResist" number="75"/><Input name="multiplierRage" number="3"/>'
    config = re.search(r"<ConfigSet [^>]*?/?>", source)
    check(config is not None, "the fixture has no ConfigSet")
    tag = config.group(0)
    edited = source.replace(tag, tag[:-2] + f">{owner}</ConfigSet>" if tag.endswith("/>") else tag + owner, 1)

    neutral = {"target": "neutral"}
    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(page.post, "/api/build", {"source": text}) for text in (source, edited)]
        jobs += [pool.submit(combo, **o) for o in ({}, {"configInputs": {"enemyIsBoss": "Uber"}}, {**neutral, "configInputs": {"multiplierRage": 0}},
                                                   {**neutral, "noCurses": True}, {**neutral, "fragmentsHitPct": 50})]
        plain, other, pinnacle, uber, calm, bare, half = [job.result() for job in jobs]
    usual = plain["state"]["combos"][0]
    check(other["state"]["primaryMetric"] == plain["state"]["primaryMetric"], f"exported enemy settings leaked: {other['state']['primaryMetric']}")
    check(abs(usual["effMult"] - pinnacle["effMult"] - 0.5) < 0.001, "the neutral target still resists")
    check(usual["setupFireAvg"] == pinnacle["setupFireAvg"], "the neutral target changes the build's own damage")
    check(abs(uber["ComboIgniteDPS"] / pinnacle["ComboIgniteDPS"] - 0.3) < 0.001, "an Uber boss takes 70% less damage")
    check(calm["ComboIgniteDPS"] < usual["ComboIgniteDPS"] and bare["effMult"] < usual["effMult"], "Rage or the curse makes no difference")

    check(abs(half["detonatorMergedFireAvg"] / usual["detonatorMergedFireAvg"] - 0.5) < 0.001, "half the fragments are not half the shot")
    check(half["oilUnscalableFire"] == usual["oilUnscalableFire"], "the oil depends on the fragments")
    check(half["EffectiveIgniteDuration"] < usual["EffectiveIgniteDuration"], "fewer fragments burn as long")
    check(usual["ComboIgniteDPSOilUnscaled"] < usual["ComboIgniteDPS"], "the careful reading of the oil is not the lower one")

    shot = next(s for s in plain["state"]["skills"] if s["skillName"] == "Incendiary Shot")["statSets"][0]
    low, high, mean = (shot["Hideout"][k] for k in ("MinHit", "MaxHit", "AverageHit"))
    check(low < mean < high and mean > (low + high) / 2, f"the hideout hit is lowered by hit chance: {shot['Hideout']}")
    check(mean < shot["AverageHit"], "the hideout hit counts Rage or an enemy")


def test_6_reload_bonus_and_uncounted_list() -> None:
    page, source = Page(), BUILD9.read_text(encoding="utf-8")
    gem = re.search(r'<Gem [^>]*nameSpec="Emergency Reload"[^>]*/>', source)
    check(gem is not None, "the fixture has no Emergency Reload")
    without = source.replace(gem.group(0), gem.group(0).replace('enabled="true"', 'enabled="false"'), 1)
    rapid = gem.group(0).replace("SkillGemEmergencyReload", "SkillGemRapidShot").replace("EmergencyReloadPlayer", "RapidShotAmmoPlayer")
    rapid = rapid.replace('variantId="EmergencyReload"', 'variantId="RapidShot"').replace("Emergency Reload", "Rapid Shot")
    hot = source.replace(gem.group(0), rapid, 1)
    unused = source.replace(gem.group(0), rapid.replace('enabled="true"', 'enabled="false"'), 1)
    with ThreadPoolExecutor(4) as pool:
        plain, off, heated, cold = pool.map(lambda text: page.post("/api/build", {"source": text}), (source, without, hot, unused))

    combo, bare = plain["state"]["combos"][0], off["state"]["combos"][0]
    bonus = combo["emergencyReloadPct"]
    check(20 <= bonus <= 31, f"Emergency Reload level 15 gives {bonus}%")
    check(bare["emergencyReloadPct"] == 0 and bare["ComboIgniteDPS"] == bare["ComboIgniteDPSNoReload"], "a disabled gem still gives its bonus")
    check(abs(combo["ComboIgniteDPSNoReload"] / bare["ComboIgniteDPS"] - 1) < 1e-6, "the figure without the reload is not the build without the gem")
    check(abs(combo["detonatorMergedFireAvg"] / bare["detonatorMergedFireAvg"] - 1 - bonus / 100) < 1e-4, "the bonus is not on the bolts")
    check(combo["oilUnscalableFire"] == bare["oilUnscalableFire"], "the bonus reached the oil, which is a grenade")
    check(plain["state"]["primaryMetric"]["value"] == combo["ComboIgniteDPS"], "the main figure leaves the bonus out")

    def lines(build: dict[str, Any], group: str) -> list[str]:
        return [row["text"] for row in build["uncounted"][group]]

    unread = lines(plain, "unread")
    check(any("Explosive Fervour" in t for t in unread) and any("Rage when your Hit Ignites" in t for t in unread), f"item or passive missing: {unread}")
    for counted in ("Empowers bolts", "unscalable Damage", "more Ignite duration for each Fragment", "double Projectiles of Merging", "Not supported"):
        check(not any(counted in t for t in unread), f"listed although it counts: {counted}")
    keys = [tuple(row.values()) for group in plain["uncounted"].values() for row in group]
    check(len(keys) == len(set(keys)), "a line is listed twice")
    heat = "100% more Ignite Magnitude"
    check(any(heat in t for t in lines(plain, "conditional")) and not any(heat in t for t in unread), "Heat without a source of Heat")
    burn = heated["state"]["combos"][0]
    check(plain["state"]["combos"][0]["heatIgnitePct"] == 0, "Heat without a skill that builds it")
    check(burn["heatIgnitePct"] == 100 and not any("Heat" in t for t in lines(heated, "unread") + lines(heated, "conditional")), "Rapid Shot gives no Heat")
    check(abs(burn["ComboIgniteDPS"] / bare["ComboIgniteDPS"] - 2) < 1e-4, "100% more Ignite magnitude does not double the Ignite")
    check(abs(burn["ComboIgniteDPSNoHeat"] / bare["ComboIgniteDPS"] - 1) < 1e-4, "the figure without Heat is not the build without it")
    check(cold["state"]["combos"][0]["heatIgnitePct"] == 0, "a disabled Rapid Shot still gives Heat")
    shots = [next(x for x in b["state"]["skills"] if x["skillName"] == "Incendiary Shot")["statSets"][0]["Hideout"] for b in (off, heated)]
    check(shots[0] == shots[1], "Heat changed the figures meant for the game's skill window")


def test_7_hosted_functions() -> None:
    """The files Vercel runs give the same answers as the local page."""
    def hosted(name: str) -> Page:
        spec = importlib.util.spec_from_file_location(f"api_{name}", ROOT_DIR / "api" / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return Page(server=ThreadingHTTPServer(("127.0.0.1", 0), module.handler))

    source = {"source": pob_code(BUILD9.read_text(encoding="utf-8"))}
    change = {**source, "mutations": {"setRunes": [{"slotName": "Helmet", "runes": ["None", "None"]}]}}
    local, build, whatif = Page(), hosted("build"), hosted("whatif")
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(p.post, path, body) for p, path, body in
                ((local, "/api/build", source), (build, "/api/build", source), (local, "/api/whatif", change), (whatif, "/api/whatif", change))]
        a, b, c, d = [job.result() for job in jobs]
    check(a["state"]["primaryMetric"] == b["state"]["primaryMetric"] and a["items"] == b["items"], "the hosted build differs from the local one")
    check(c["primaryMetric"] == d["primaryMetric"] and c["ws2Life"] == d["ws2Life"], "the hosted change differs from the local one")

    own = f"127.0.0.1:{build.port}"
    status, _ = build.call("POST", "/api/build", {"source": ""}, {"Origin": f"https://{own}"})
    check(status == 400, f"the page of the same site was refused: {status}")
    for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Content-Type": "text/plain"}):
        check(build.call("POST", "/api/build", {"source": ""}, headers)[0] == 403, f"accepted a request with {headers}")
    config = json.loads((ROOT_DIR / "vercel.json").read_text(encoding="utf-8"))
    hosted_csp = next(h["value"] for h in config["headers"][0]["headers"] if h["key"] == "Content-Security-Policy")
    check(hosted_csp == pob_web.CSP, "the hosted page has other security rules than the local one")


def test_8_both_languages() -> None:
    """Every text of the page exists in English and Thai; the default is English."""
    thai = re.compile(r"[\u0e00-\u0e7f]")
    page = (ROOT_DIR / "web" / "index.html").read_text(encoding="utf-8")
    left = re.sub(r'data-th(-[a-z-]+)?="[^"]*"|<button [^>]*data-lang="th".*?</button>|aria-label="Language / ภาษา"', "", page)
    check(not thai.search(left), f"Thai text without an English one: {[l for l in left.splitlines() if thai.search(l)]}")
    for tag, text in re.findall(r"<(?:button|label|p)\b([^>]*)>([^<]+)<", page):
        check("data-th=" in tag or "data-lang=" in tag, f"no Thai version of {text.strip()!r}")

    script = (ROOT_DIR / "web" / "app.js").read_text(encoding="utf-8")
    server = (ROOT_DIR / "pob_web.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'RequestError\(\s*"(\w+)"', server)) | set(re.findall(r'"code": "(\w+)"', server))
    table = script[script.index("const SERVER_ERRORS_TH"):script.index("async function ask")]
    known = set(re.findall(r"^  (\w+): \(", table, re.M))
    check(codes == known, f"server messages without a Thai version: {codes - known}; never sent: {known - codes}")
    check(not thai.search(server), "the server answers in Thai")


def test_9_every_main_figure_has_a_name() -> None:
    engine = (ROOT_DIR / "pob_core.lua").read_text(encoding="utf-8")
    script = (ROOT_DIR / "web" / "app.js").read_text(encoding="utf-8")
    used = {n for line in re.findall(r"primary\.name = (.*)", engine) for n in re.findall(r'"(\w+)"', line)}
    named = set(re.findall(r"^  (\w+): \[both\(", script[script.index("const METRICS"):script.index("const comboOf")], re.M))
    check(len(used) > 5 and used <= named, f"the page shows the raw name of {used - named}")
    got = Page().post("/api/build", {"source": BUILD9.read_text(encoding="utf-8")})
    rows = [part for skill in got["state"]["skills"] for part in skill["statSets"]]
    check(rows and all("EstimatedDPS" in r for r in rows if "error" not in r), "a skill without an estimate")
    check(all(r["EstimatedDPS"] == 0 for r in rows if r.get("noHit")) and any(r.get("noHit") for r in rows), "the oil on the ground is shown as a hit")


def main() -> int:
    wanted = sys.argv[1:]
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and (not wanted or any(n.startswith(w) for w in wanted))]
    failed = 0
    for name, fn in tests:
        start = time.time()
        try:
            fn()
            print(f"PASS {name} ({time.time() - start:.1f}s)")
        except Exception:
            failed += 1
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed or not tests else 0


if __name__ == "__main__":
    sys.exit(main())
