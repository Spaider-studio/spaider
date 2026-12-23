"""The saved login on a machine with more than one SpAIder.

One started with Docker and one started without answer at the same address, but
each has its own data, owner and key. ``config.json`` holds the login in use.
The others wait next to it in ``config.backup-<n>.json``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterator, Optional

from spaider_cli.lib import client, config


def _write(path: Path, values: dict[str, Any]) -> None:
    # Created unreadable to others before any secret is written.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(values, handle, indent=2)


def set_aside() -> Optional[Path]:
    """Keep a copy of the login in use, so that another one can take its place."""
    values = config.load()
    if not values.get("api_key"):
        return None
    number = 1
    while (path := config.config_path().with_name(f"config.backup-{number}.json")).exists():
        number += 1
    _write(path, values)
    return path


def _others() -> Iterator[tuple[Path, dict[str, Any]]]:
    for path in sorted(config.config_path().parent.glob("config.backup-*.json")):
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(values, dict) and values.get("api_key"):
            yield path, values


def switch(base: str) -> bool:
    """Use an earlier login if it is the one the server at ``base`` knows. The current one is set aside."""
    if os.environ.get("SPAIDER_API_KEY"):
        return False  # it wins over anything saved
    for path, values in _others():
        if (values.get("api_base") or config.DEFAULT_API_BASE).rstrip("/") != base:
            continue
        if client.accepts(values["api_key"], base):
            set_aside()
            config.save(**{**dict.fromkeys(config.load()), **values})
            path.unlink()
            return True
    return False
