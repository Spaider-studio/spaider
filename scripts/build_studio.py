#!/usr/bin/env python3
"""Build the Studio as plain files into backend/app/studio, where the API serves them on its own address.

Needs Node and npm. Does nothing if the files are newer than their sources, unless --force is given.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE, TARGET = ROOT / "frontend", ROOT / "backend" / "app" / "studio"
_INPUTS = ("src", "public", "package-lock.json", "next.config.mjs", "tailwind.config.ts")


def current() -> bool:
    built = TARGET / "index.html"
    if not built.exists():
        return False
    files = [file for name in _INPUTS for file in ((SOURCE / name).rglob("*") if (SOURCE / name).is_dir() else [SOURCE / name])]
    return all(file.stat().st_mtime <= built.stat().st_mtime for file in files if file.is_file())


def main() -> int:
    if current() and "--force" not in sys.argv:
        print("The Studio is up to date.")
        return 0
    npm = shutil.which("npm")
    if npm is None:
        print("npm was not found. Install Node 20 or later: https://nodejs.org", file=sys.stderr)
        return 1
    if not (SOURCE / "node_modules").exists():
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=SOURCE, check=True)
    subprocess.run([npm, "run", "build:static"], cwd=SOURCE, check=True)
    # Beside the old files first, so that an interrupted copy never leaves half a Studio.
    fresh = TARGET.with_name("studio.new")
    shutil.rmtree(fresh, ignore_errors=True)
    shutil.copytree(SOURCE / "out", fresh)
    shutil.rmtree(TARGET, ignore_errors=True)
    fresh.rename(TARGET)
    print(f"The Studio is in {TARGET.relative_to(ROOT)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
