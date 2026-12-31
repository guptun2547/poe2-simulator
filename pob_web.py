#!/usr/bin/env python3
"""Web page for the simulator: paste a PoB code, read the stats, try changes.

Run as a program it serves the page to this computer only. The hosted page (api/*.py on Vercel) uses the same answers."""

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
from urllib.parse import urlsplit

from pob_common import POB_SRC_DIR, ROOT_DIR, BuildImportError, decode_pob_code, read_build_xml
from pob_sim import run_pob_sim

WEB_DIR = ROOT_DIR / "web"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_BODY = 4 * 1024 * 1024
ALLOWED_MUTATIONS = {"setRunes", "setGems", "replaceItems"}
# Every build meets the same target, so that the page compares builds and nothing else
OPTIONS = {"profile": "auto", "target": "neutral"}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"


class RequestError(Exception):
    """The request cannot be answered. The page shows the message, or its own translation of the code and detail."""

    def __init__(self, code: str, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.code, self.detail = code, detail


def check_tree_version(xml: str) -> str:
    """The hosted page carries the current passive tree only; say so instead of letting the engine fail."""
    for version in re.findall(r'<Spec\b[^>]*\btreeVersion="([^"]*)"', xml):
        if not re.fullmatch(r"\w+", version) or not (POB_SRC_DIR / "TreeData" / version).is_dir():
            shown = version[:20].replace("_", ".")
            raise RequestError("old_tree", f"This build uses passive tree {shown}, which is not available here. Builds from patch 1.0 onwards are supported.", shown)
    return xml


def web_build_xml(source: str) -> str:
    """Like read_build_xml, but never opens a local file: the text comes from a web request."""
    s = source.strip()
    if not s:
        raise RequestError("empty", "Paste a PoB code first.")
    if re.match(r"https?://|[\w.-]+\.[a-z]{2,}/", s):
        url = s if s.startswith("http") else f"https://{s}"
        try:
            return check_tree_version(read_build_xml(url))
        except BuildImportError as exc:
            if "/builds/" in url or "/character/" in url:
                raise RequestError("character_page", "A poe.ninja character page cannot be read directly. Open it, copy its Path of Building code and paste the code here.") from exc
            if "unsupported site" in str(exc):
                raise RequestError("unsupported_site", "This site is not supported. Use a link from poe.ninja/poe2/pob, pobb.in, maxroll or poe2db, or paste the PoB code.") from exc
            raise RequestError("download", f"The build could not be loaded from this link ({exc}). Try pasting the PoB code instead.", str(exc)) from exc
    try:
        xml = s if s.startswith("<") else decode_pob_code(s)
    except BuildImportError as exc:
        raise RequestError("bad_code", "This code cannot be read. Part of it may be missing: copy it from PoB again and paste all of it.") from exc
    if "<PathOfBuilding" not in xml[:400]:
        raise RequestError("not_a_build", "This text is not a Path of Building build.")
    return check_tree_version(xml)


def check_mutations(mutations: Any) -> dict[str, Any]:
    if not isinstance(mutations, dict) or not mutations:
        raise RequestError("no_change", "Choose something to change first.")
    unknown = set(mutations) - ALLOWED_MUTATIONS
    if unknown:
        # The engine skips keys it does not know, which would show "no change" for a change that was never tried
        names = ", ".join(sorted(unknown))
        raise RequestError("unknown_change", f"Unknown kind of change: {names}", names)
    if not all(isinstance(v, list) and all(isinstance(x, dict) for x in v) for v in mutations.values()):
        raise RequestError("bad_change", "The change is not in the right form.")
    return mutations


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

    def _run(self, xml: str, job: dict[str, Any]) -> dict[str, Any]:
        with self.slots, tempfile.TemporaryDirectory(prefix="pob2web_") as tmp:
            path = Path(tmp) / "build.xml"
            path.write_text(xml, encoding="utf-8")
            return self.engine({**job, "xmlPath": str(path), "options": dict(OPTIONS)})

    def _xml(self, source: str) -> str:
        return self._remember(self._key("xml", source), lambda: web_build_xml(source))

    def build(self, source: str) -> dict[str, Any]:
        xml = self._xml(source)
        return self._remember(self._key("inspect", xml), lambda: self._run(xml, {"command": "inspect"}))

    def whatif(self, source: str, mutations: Any) -> dict[str, Any]:
        mutations = check_mutations(mutations)
        xml = self._xml(source)

        def make() -> dict[str, Any]:
            scenario = {"name": "web", "mutations": mutations}
            out = self._run(xml, {"command": "whatif", "fullState": True, "scenarios": [scenario]})
            return out["scenarios"][0]

        return self._remember(self._key("whatif", xml, json.dumps(mutations, sort_keys=True)), make)


def answer(sim: Simulator, action: str, raw: bytes) -> tuple[int, dict[str, Any]]:
    """The HTTP status and JSON for one request of the page, whatever serves it."""
    try:
        try:
            body = json.loads(raw)
        except ValueError as exc:
            raise RequestError("bad_request", "The request is not valid.") from exc
        source = body.get("source") if isinstance(body, dict) else None
        if not isinstance(source, str):
            raise RequestError("empty", "Paste a PoB code first.")
        if action == "build":
            return 200, sim.build(source)
        if action == "whatif":
            return 200, sim.whatif(source, body.get("mutations"))
        return 404, {"error": "not found"}
    except RequestError as exc:
        return 400, {"error": str(exc), "code": exc.code, "detail": exc.detail}
    except Exception as exc:  # the page must get an answer whatever the engine does
        print(f"ERROR: {exc}", file=sys.stderr)
        found = re.search(r"USER_ERROR: (.+)", str(exc))
        detail = found.group(1) if found else ""
        return 500, {"error": "The engine could not calculate this build" + (f": {detail}" if detail else "."), "code": "engine", "detail": detail}


class ApiHandler(BaseHTTPRequestHandler):
    """POST with a JSON body in, JSON out. Subclasses say who may ask and which action a request means."""

    server_version = "pob2-web"
    sim: Simulator

    def allowed(self) -> bool:
        raise NotImplementedError

    def action(self) -> str:
        raise NotImplementedError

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

    def do_POST(self) -> None:
        try:
            if not self.allowed() or self.headers.get_content_type() != "application/json":
                self.close_connection = True
                return self._json(403, {"error": "forbidden"})
            size = self.headers.get("Content-Length") or "0"
            if not size.isdigit() or int(size) > MAX_BODY:
                self.close_connection = True
                return self._json(400, {"error": "The code is too long.", "code": "too_long", "detail": ""})
            self._json(*answer(self.sim, self.action(), self.rfile.read(int(size))))
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page asked for something newer and dropped this request


class HostedHandler(ApiHandler):
    """One serverless function: its file names the action. Only the page of the same site may use it from a browser."""

    def allowed(self) -> bool:
        origin = self.headers.get("Origin")
        hosts = {self.headers.get("Host"), self.headers.get("X-Forwarded-Host")} - {None}
        return origin is None or urlsplit(origin).netloc in hosts


def make_handler(sim: Simulator) -> type[BaseHTTPRequestHandler]:
    shared = sim

    class Handler(ApiHandler):
        sim = shared

        def allowed(self) -> bool:
            # Another website open in the same browser must not be able to use this server
            port = self.server.server_address[1]
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (origin is None or origin in {f"http://{h}" for h in hosts})

        def action(self) -> str:
            return self.path[len("/api/"):] if self.path.startswith("/api/") else ""

        def do_GET(self) -> None:
            if not self.allowed():
                return self._json(403, {"error": "forbidden"})
            page = PAGES.get(self.path.split("?", 1)[0])
            if not page:
                return self._json(404, {"error": "not found"})
            self._send(200, (WEB_DIR / page[0]).read_bytes(), page[1])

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
