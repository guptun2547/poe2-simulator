"""Shared plumbing for the PoB2 command line tools: paths, build import, engine calls, number formatting."""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent
POB_SRC_DIR = ROOT_DIR / "vendor" / "PathOfBuilding-PoE2" / "src"
SHIMS_DIR = ROOT_DIR / "shims"
CACHE_DIR = ROOT_DIR / "output" / "cache"
USER_AGENT = "pob2-advisor/2.0"
ENGINE_TIMEOUT_S = float(os.environ.get("POB_ENGINE_TIMEOUT") or 600)
BUNDLED_LUAJIT = ROOT_DIR / "vendor" / "luajit" / "luajit"  # made by setup_engine.py --luajit
MAX_XML_BYTES = 8 * 1024 * 1024  # exports are about 60 KB; a small code can unpack to gigabytes

# Share links that serve the raw PoB code (same sites and paths as PoB's own import, see Modules/BuildSiteTools.lua)
SHARE_SITES = [
    (re.compile(r"https?://(?:www\.)?pobb\.in/(?:pob/)?([\w-]+)"), "https://pobb.in/pob/{id}"),
    (re.compile(r"https?://(?:www\.)?poe\.ninja/poe2/pob/(?:raw/)?([\w-]+)"), "https://poe.ninja/poe2/pob/raw/{id}"),
    (re.compile(r"https?://(?:www\.)?poe2\.ninja/(?:poe2/)?pob/(?:raw/)?([\w-]+)"), "https://poe.ninja/poe2/pob/raw/{id}"),
    (re.compile(r"https?://(?:www\.)?maxroll\.gg/poe2/pob/([\w-]+)"), "https://maxroll.gg/poe2/api/pob/{id}"),
    (re.compile(r"https?://(?:www\.)?poe2db\.tw/(?:\w+/)?pob/([\w-]+)"), "https://poe2db.tw/pob/{id}/raw"),
]


class BuildImportError(RuntimeError):
    """The given source could not be turned into a PoB build; the message says what to do instead."""


def extract_remote_pob_url(source: str) -> str | None:
    for pattern, target in SHARE_SITES:
        m = pattern.search(source.strip())
        if m:
            return target.format(id=m.group(1))
    return None


def decode_pob_code(code: str) -> str:
    cleaned = re.sub(r"\s+", "", code).replace("-", "+").replace("_", "/")
    cleaned += "=" * ((4 - len(cleaned) % 4) % 4)
    try:
        unpacker = zlib.decompressobj()
        xml = unpacker.decompress(base64.b64decode(cleaned), MAX_XML_BYTES)
        if not unpacker.eof:
            raise ValueError("cut short or far too large")
        return xml.decode("utf-8")
    except (binascii.Error, zlib.error, ValueError) as exc:
        raise BuildImportError("This is not a valid PoB code (copy the whole export code or a share link)") from exc


def read_build_xml(source: str) -> str:
    """Return the build XML behind a file, a share link or a PoB code."""
    s = source.strip()
    remote = extract_remote_pob_url(s)
    if remote:
        req = urllib.request.Request(remote, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                text = resp.read(MAX_XML_BYTES).decode("utf-8").strip()
        except urllib.error.HTTPError as exc:
            hint = "the build was deleted or the link is mistyped" if exc.code == 404 else "the site refused the download"
            raise BuildImportError(f"{s}: HTTP {exc.code}, {hint}") from exc
        except OSError as exc:
            raise BuildImportError(f"{s}: could not reach the site ({exc})") from exc
    elif re.match(r"https?://", s):
        if "poe.ninja" in s:
            raise BuildImportError(
                f"{s}: a poe.ninja character page cannot be downloaded by a script. Open it, use the Path of Building "
                "export on the page, and pass the poe.ninja/poe2/pob/... link or the code itself."
            )
        raise BuildImportError(f"{s}: unsupported site. Use a poe.ninja/poe2/pob, pobb.in, maxroll or poe2db link, a PoB code or a file.")
    elif len(s) < 1024 and Path(s).is_file():
        text = Path(s).read_text(encoding="utf-8").strip()
    else:
        text = s
    xml = text if text.startswith("<") else decode_pob_code(text)
    if "<PathOfBuilding" not in xml[:400]:
        raise BuildImportError("The source is not a Path of Building export")
    return xml


def load_build_xml(source: str, xml_out_path: Path) -> str:
    xml = read_build_xml(source)
    xml_out_path.parent.mkdir(parents=True, exist_ok=True)
    xml_out_path.write_text(xml, encoding="utf-8")
    return xml


def find_luajit() -> str:
    for cand in (os.environ.get("LUAJIT"), str(BUNDLED_LUAJIT), shutil.which("luajit"), "/opt/homebrew/bin/luajit", "/usr/local/bin/luajit"):
        if cand and Path(cand).exists():
            return cand
    raise RuntimeError("luajit not found: install it (brew install luajit), run setup_engine.py --luajit, or set the LUAJIT environment variable")


def run_engine(script: str, *args: Path | str, timeout: float = ENGINE_TIMEOUT_S) -> str:
    """Run one of the engine's Lua entry points inside the vendored PoB2 and return its stdout."""
    if not POB_SRC_DIR.is_dir():
        raise RuntimeError(f"PoB2 source not found at {POB_SRC_DIR}: run python3 setup_engine.py")
    env = os.environ.copy()
    env["LUA_PATH"] = ";".join([str(SHIMS_DIR / "?.lua"), "../runtime/lua/?.lua", "../runtime/lua/?/init.lua", "./?.lua"])
    cmd = [find_luajit(), str(ROOT_DIR / script), *(str(a) for a in args)]
    try:
        proc = subprocess.run(cmd, cwd=str(POB_SRC_DIR), env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{script} did not finish within {timeout:.0f}s") from exc
    if proc.returncode != 0:
        raise RuntimeError(f"{script} failed (exit {proc.returncode}):\n{proc.stdout[-2000:]}\n{proc.stderr[-4000:]}")
    return proc.stdout


def run_engine_json(script: str, payload: dict[str, Any], *inputs: Path) -> Any:
    """Call a Lua entry point that takes <inputs...> <out.json> <options.json> and return its JSON output."""
    with tempfile.TemporaryDirectory(prefix="pob2_") as tmp:
        out, opts = Path(tmp) / "out.json", Path(tmp) / "options.json"
        opts.write_text(json.dumps(payload), encoding="utf-8")
        run_engine(script, *(p.resolve() for p in inputs), out, opts)
        if not out.is_file():
            raise RuntimeError(f"{script} did not write its output")
        return json.loads(out.read_text(encoding="utf-8"))


def fmt_num(val: Any, decimals: int = 1) -> str:
    if val is None:
        return "-"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if abs(num) >= 1000 and decimals <= 1:
        return f"{num:,.0f}"
    return f"{num:,.{decimals}f}"


def fmt_pct(val: Any) -> str:
    if val is None:
        return "-"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    return f"{'+' if num > 0 else ''}{num:.2f}%"


def describe_import(init_meta: dict[str, Any]) -> list[str]:
    """Notes about how faithfully the export was loaded; empty when everything matches."""
    notes = []
    restored = init_meta.get("restoredQuests")
    if restored:
        notes.append(f"Old export format: restored {len(restored)} quest rewards ({', '.join(restored)})")
    check = init_meta.get("exportCheck") or {}
    if check.get("different"):
        rows = check.get("mismatches") or []
        shown = ", ".join(f"{m['stat']} {fmt_num(m['export'])} -> {fmt_num(m['engine'])}" for m in rows[:6])
        more = f" and {len(rows) - 6} more" if len(rows) > 6 else ""
        notes.append(
            f"WARNING: {check['different']} of {check['compared']} stats differ from the values stored in the export "
            f"(export -> engine): {shown}{more}"
        )
    return notes
