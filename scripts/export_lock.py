#!/usr/bin/env python3
"""Write the versions in backend/uv.lock to a file that pip can install from.

    python scripts/export_lock.py            # backend/app/locked.txt, before the server package is built

The package carries this file, and `spaider init` installs exactly what is in it, with the checksums. So everyone runs
what was tested, whatever was published since. The file is not in the repository: the lock is the only source.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "backend" / "app" / "locked.txt"


def export(target: Path) -> None:
    uv = [shutil.which("uv")] if shutil.which("uv") else [sys.executable, "-m", "uv"]
    subprocess.run(
        [
            *uv, "export", "--quiet", "--frozen", "--no-dev", "--no-emit-project", "--no-annotate", "--no-header",
            # Java for Neo4j, which only the setup without Docker needs.
            "--extra", "native", "--project", str(ROOT / "backend"), "--output-file", str(target),
        ],
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-o", "--output", type=Path, default=TARGET)
    target = parser.parse_args().output
    export(target)
    print(f"{target}: {sum('==' in line for line in target.read_text().splitlines())} packages")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
