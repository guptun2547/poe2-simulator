#!/usr/bin/env python3
"""Fetch the Path of Building (PoE2) version this project is tested with and prepare it for plain LuaJIT.

The engine goes to vendor/, which git ignores. Run once after cloning; Vercel runs it for every deployment."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from pob_common import BUNDLED_LUAJIT, POB_SRC_DIR, ROOT_DIR

POB_DIR = POB_SRC_DIR.parent
POB_REPO = "https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2.git"
POB_COMMIT = "cce19dded62c037ef570ebbcb7080dc18adb83cb"
LUAJIT_REPO = "https://github.com/LuaJIT/LuaJIT.git"
LUAJIT_COMMIT = "871db2c84ecefd70a850e03a6c340214a81739f0"
# Everything the engine reads. The images and the trees of old patches would be ten times as much
POB_FILES = ["/LICENSE.md", "/runtime/lua/", "/src/*.lua", "/src/Classes/", "/src/Modules/", "/src/Data/", "/src/Export/",
             "/src/TreeData/1_0/*.lua", "/src/TreeData/1_0/*.json", "/src/TreeData/legion/"]


def git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def fetch(folder: Path, repo: str, commit: str, files: list[str] | None = None) -> None:
    folder.mkdir(parents=True)
    git(folder, "init", "-q")
    git(folder, "remote", "add", "origin", repo)
    if files:
        git(folder, "sparse-checkout", "set", "--no-cone", *files)
    git(folder, "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", commit)
    git(folder, "-c", "advice.detachedHead=false", "checkout", "-q", commit)


def setup_pob() -> None:
    if not POB_DIR.exists():
        print(f"Fetching Path of Building PoE2 {POB_COMMIT[:10]} ...", flush=True)
        fetch(POB_DIR, POB_REPO, POB_COMMIT, POB_FILES)
        return
    # The folder may hold someone's own work, so it is never replaced here
    have = git(POB_DIR, "rev-parse", "HEAD") if (POB_DIR / ".git").exists() else "unknown"
    if have != POB_COMMIT:
        raise SystemExit(f"{POB_DIR} holds version {have[:10]}, not {POB_COMMIT[:10]}. Move that folder away and run this again.")


def build_luajit() -> None:
    if BUNDLED_LUAJIT.is_file():
        return
    source = ROOT_DIR / "vendor" / "luajit-src"
    if not source.exists():
        print(f"Fetching LuaJIT {LUAJIT_COMMIT[:10]} ...", flush=True)
        fetch(source, LUAJIT_REPO, LUAJIT_COMMIT)
    subprocess.run(["make", "-C", str(source), "-j4", "BUILDMODE=static"], check=True, stdout=subprocess.DEVNULL)
    BUNDLED_LUAJIT.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "src" / "luajit", BUNDLED_LUAJIT)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--luajit", action="store_true", help="Also build LuaJIT into vendor/luajit (needs git, make and a C compiler)")
    args = parser.parse_args()
    setup_pob()
    if args.luajit:
        build_luajit()
    return subprocess.run([sys.executable, str(ROOT_DIR / "shims" / "patch_pob_luajit.py")]).returncode


if __name__ == "__main__":
    sys.exit(main())
