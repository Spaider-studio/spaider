#!/usr/bin/env python3
"""Check that a built server package holds what `spaider init` needs from it: the API, the Studio and the locked versions."""
from __future__ import annotations

import re
import sys
import tomllib
import zipfile
from pathlib import Path

NEEDED = ("app/main.py", "app/studio/index.html", "app/studio/login.html", "app/studio/reviews.html")


ROOT = Path(__file__).resolve().parents[1]


def differences(locked: str) -> list[str]:
    """Where the versions in the package are not those in backend/uv.lock."""
    lock: dict[str, set[str]] = {}
    for package in tomllib.loads((ROOT / "backend" / "uv.lock").read_text())["package"]:
        lock.setdefault(package["name"], set()).add(package.get("version", ""))
    found = re.findall(r"(?m)^([A-Za-z0-9._-]+)(?:\[[^]]*\])?==([^ ;\\]+)", locked)
    wrong = [f"{name} {version}, and the lock has {', '.join(lock.get(name, {'none'}))}" for name, version in found
             if version not in lock.get(name, set())]
    if len(found) < 50 or "jdk4py" not in dict(found) or locked.count("--hash=sha256:") < len(found):
        wrong.append("that is not the whole lock with its checksums")
    return wrong


def main() -> int:
    package = Path(sys.argv[1])
    names = set(zipfile.ZipFile(package).namelist())
    missing = [name for name in NEEDED if name not in names]
    if not any(name.startswith("app/studio/_next/static/") for name in names):
        missing.append("app/studio/_next/static/")
    if "app/locked.txt" not in names:
        missing.append("app/locked.txt (run scripts/export_lock.py before the build)")
    else:
        missing += differences(zipfile.ZipFile(package).read("app/locked.txt").decode())
    version = re.search(r'^SERVER_VERSION = "(.+)"$', (Path(__file__).parents[1] / "cli/src/spaider_cli/lib/native.py").read_text(), re.M)[1]
    expected = f"spaider_backend-{version}-py3-none-any.whl"
    if package.name != expected:
        missing.append(f"the name {expected}, which is where the command looks for it")
    if missing:
        print(f"{package.name} lacks: " + ", ".join(missing), file=sys.stderr)
        return 1
    print(f"{package.name}: {len(names)} files, {package.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
