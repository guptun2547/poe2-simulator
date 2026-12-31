#!/usr/bin/env python3
"""Local web page for the simulator: paste a PoB code, read the stats, try changes. Listens on this computer only."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
import threading
import urllib.request
import webbrowser
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from pob_common import ROOT_DIR, BuildImportError, decode_pob_code, read_build_xml
from pob_sim import run_pob_sim

WEB_DIR = ROOT_DIR / "web"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_BODY = 4 * 1024 * 1024
ALLOWED_MUTATIONS = {"setRunes", "setGems", "replaceItems"}
ENEMIES = {"Neutral", "None", "Boss", "Pinnacle", "Uber"}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"


class RequestError(Exception):
    """The request cannot be answered; the message is shown to the user as it is."""


def web_build_xml(source: str) -> str:
    """Like read_build_xml, but never opens a local file: the text comes from a web request."""
    s = source.strip()
    if not s:
        raise RequestError("ยังไม่ได้แปะโค้ด PoB")
    if re.match(r"https?://|[\w.-]+\.[a-z]{2,}/", s):
        url = s if s.startswith("http") else f"https://{s}"
        try:
            return read_build_xml(url)
        except BuildImportError as exc:
            if "/builds/" in url or "/character/" in url:
                raise RequestError("หน้าตัวละครของ poe.ninja ดึงตรงไม่ได้ ให้เปิดหน้านั้น กดคัดลอกโค้ด Path of Building แล้วเอาโค้ดมาแปะ") from exc
            if "unsupported site" in str(exc):
                raise RequestError("ไม่รองรับเว็บนี้ ใช้ลิงก์ poe.ninja/poe2/pob, pobb.in, maxroll หรือ poe2db หรือแปะโค้ด PoB แทน") from exc
            raise RequestError(f"โหลดบิลด์จากลิงก์นี้ไม่ได้ ({exc})") from exc
    try:
        xml = s if s.startswith("<") else decode_pob_code(s)
    except BuildImportError as exc:
        raise RequestError("โค้ดนี้อ่านไม่ได้ อาจคัดลอกมาไม่ครบ ลองกดคัดลอกจาก PoB ใหม่แล้วแปะทั้งหมด") from exc
    if "<PathOfBuilding" not in xml[:400]:
        raise RequestError("ข้อความนี้ไม่ใช่บิลด์จาก Path of Building")
    return xml


def check_mutations(mutations: Any) -> dict[str, Any]:
    if not isinstance(mutations, dict) or not mutations:
        raise RequestError("ยังไม่ได้เลือกสิ่งที่จะเปลี่ยน")
    unknown = set(mutations) - ALLOWED_MUTATIONS
    if unknown:
        # The engine skips keys it does not know, which would show "no change" for a change that was never tried
        raise RequestError(f"ไม่รู้จักการเปลี่ยนแบบนี้: {', '.join(sorted(unknown))}")
    if not all(isinstance(v, list) and all(isinstance(x, dict) for x in v) for v in mutations.values()):
        raise RequestError("รูปแบบการเปลี่ยนไม่ถูกต้อง")
    return mutations


def engine_options(assume: Any) -> dict[str, Any]:
    """The fight the page assumes, as engine options. Without a chosen enemy every build meets the same neutral target."""
    options: dict[str, Any] = {"profile": "auto", "target": "neutral"}
    if assume is None:
        return options
    if not isinstance(assume, dict) or set(assume) - {"enemy", "rage", "curses", "burning", "fragments"}:
        raise RequestError("สภาพการสู้ที่เลือกไม่ถูกต้อง")

    def whole(key: str, low: int, high: int) -> int | None:
        value = assume.get(key)
        if value is not None and (type(value) is not int or not low <= value <= high):
            raise RequestError(f"ค่า {key} ต้องเป็นจำนวนเต็ม {low} ถึง {high}")
        return value

    if any(type(assume.get(key, True)) is not bool for key in ("curses", "burning")):
        raise RequestError("สภาพการสู้ที่เลือกไม่ถูกต้อง")
    config: dict[str, Any] = {}
    enemy, rage, fragments = assume.get("enemy"), whole("rage", 0, 200), whole("fragments", 1, 100)
    if enemy is not None:
        if not isinstance(enemy, str) or enemy not in ENEMIES:
            raise RequestError("ไม่รู้จักศัตรูแบบนี้")
        if enemy != "Neutral":
            options["target"] = "boss"
            config["enemyIsBoss"] = enemy
    if rage is not None:
        config["multiplierRage"] = rage
    if assume.get("burning") is False:
        config["conditionEnemyIgnited"] = False
    if config:
        options["configInputs"] = config
    if assume.get("curses") is False:
        options["noCurses"] = True
    if fragments is not None:
        options["fragmentsHitPct"] = fragments
    return options


class Simulator:
    """Runs the engine for the page and remembers recent answers."""

    def __init__(self, engine: Callable[[dict[str, Any]], dict[str, Any]] = run_pob_sim, keep: int = 48) -> None:
        self.engine, self.keep = engine, keep
        self.cache: OrderedDict[str, Any] = OrderedDict()
        self.lock = threading.Lock()
        self.slots = threading.Semaphore(2)

    def _remember(self, key: str, make: Callable[[], Any]) -> Any:
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        value = make()
        with self.lock:
            self.cache[key] = value
            while len(self.cache) > self.keep:
                self.cache.popitem(last=False)
        return value

    @staticmethod
    def _key(*parts: str) -> str:
        return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()

    def _run(self, xml: str, options: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
        with self.slots, tempfile.TemporaryDirectory(prefix="pob2web_") as tmp:
            path = Path(tmp) / "build.xml"
            path.write_text(xml, encoding="utf-8")
            return self.engine({**job, "xmlPath": str(path), "options": options})

    def _xml(self, source: str) -> str:
        return self._remember(self._key("xml", source), lambda: web_build_xml(source))

    def build(self, source: str, assume: Any = None) -> dict[str, Any]:
        options = engine_options(assume)
        xml = self._xml(source)
        key = self._key("inspect", xml, json.dumps(options, sort_keys=True))
        return self._remember(key, lambda: self._run(xml, options, {"command": "inspect"}))

    def whatif(self, source: str, mutations: Any, assume: Any = None) -> dict[str, Any]:
        mutations, options = check_mutations(mutations), engine_options(assume)
        xml = self._xml(source)

        def make() -> dict[str, Any]:
            scenario = {"name": "web", "mutations": mutations}
            out = self._run(xml, options, {"command": "whatif", "fullState": True, "scenarios": [scenario]})
            return out["scenarios"][0]

        return self._remember(self._key("whatif", xml, json.dumps([mutations, options], sort_keys=True)), make)


def make_handler(sim: Simulator) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "pob2-web"

        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: Any) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _is_local(self) -> bool:
            # Another website open in the same browser must not be able to use this server
            port = self.server.server_address[1]
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (origin is None or origin in {f"http://{h}" for h in hosts})

        def do_GET(self) -> None:
            if not self._is_local():
                return self._json(403, {"error": "forbidden"})
            page = PAGES.get(self.path.split("?", 1)[0])
            if not page:
                return self._json(404, {"error": "not found"})
            self._send(200, (WEB_DIR / page[0]).read_bytes(), page[1])

        def do_POST(self) -> None:
            if not self._is_local() or self.headers.get_content_type() != "application/json":
                self.close_connection = True
                return self._json(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    self.close_connection = True
                    raise RequestError("โค้ดยาวเกินไป")
                try:
                    body = json.loads(self.rfile.read(length))
                except ValueError as exc:
                    raise RequestError("คำขอไม่ถูกต้อง") from exc
                source = body.get("source") if isinstance(body, dict) else None
                if not isinstance(source, str):
                    raise RequestError("ยังไม่ได้แปะโค้ด PoB")
                if self.path == "/api/build":
                    self._json(200, sim.build(source, body.get("assume")))
                elif self.path == "/api/whatif":
                    self._json(200, sim.whatif(source, body.get("mutations"), body.get("assume")))
                else:
                    self._json(404, {"error": "not found"})
            except RequestError as exc:
                self._json(400, {"error": str(exc)})
            except (BrokenPipeError, ConnectionResetError):
                pass  # the page asked for something newer and dropped this request
            except Exception as exc:  # the page must get an answer whatever the engine does
                print(f"ERROR: {exc}", file=sys.stderr)
                found = re.search(r"USER_ERROR: (.+)", str(exc))
                detail = found.group(1) if found else "ดูรายละเอียดในหน้าต่างที่เปิดเว็บนี้ไว้"
                self._json(500, {"error": f"เอนจินคำนวณบิลด์นี้ไม่สำเร็จ: {detail}"})

    return Handler


def make_server(port: int, sim: Simulator | None = None) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(sim or Simulator()))


def already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as res:
            return b"<title>PoE2 Simulator</title>" in res.read()
    except (OSError, ValueError):
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Open the PoE2 build simulator as a web page on this computer")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true", help="Do not open the browser")
    args = parser.parse_args()
    url = f"http://localhost:{args.port}/"
    try:
        server = make_server(args.port)
    except OSError as exc:
        if already_running(url):
            print(f"PoE2 simulator is already running: {url}")
            if not args.no_open:
                webbrowser.open(url)
            return 0
        print(f"ERROR: port {args.port} is not available ({exc}). Try --port {args.port + 1}", file=sys.stderr)
        return 2
    print(f"PoE2 simulator: {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
