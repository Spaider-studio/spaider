#!/usr/bin/env python3
"""Check that a built server package holds what `spaider init` needs from it: the API and the Studio."""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

NEEDED = ("app/main.py", "app/studio/index.html", "app/studio/login.html", "app/studio/reviews.html")


def main() -> int:
    package = Path(sys.argv[1])
    names = set(zipfile.ZipFile(package).namelist())
    missing = [name for name in NEEDED if name not in names]
    if not any(name.startswith("app/studio/_next/static/") for name in names):
        missing.append("app/studio/_next/static/")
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
