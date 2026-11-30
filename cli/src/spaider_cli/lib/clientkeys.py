"""One service-account key per client, kept privately so that running setup again reuses it.

``spaider mcp install`` used to rotate the agent's own key, so connecting a second client silently broke
the first, and ``spaider mcp add`` created a new service account on every run. Now each client has its own
account (``mcp-<client>``), created once. Its key is kept in ``client-keys.json`` next to the CLI's config
(mode 0600, never in a repository) and reused. A key that no longer works is replaced by a new account.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

from spaider_cli.lib import client as http_client
from spaider_cli.lib import config


def _path() -> Path:
    return config.config_path().with_name("client-keys.json")


def _load() -> dict[str, dict[str, str]]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, dict[str, str]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # private before the first byte
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.chmod(path, 0o600)


def _works(key: str) -> bool:
    try:
        response = httpx.request(
            "GET", config.api_base() + "/auth/whoami", headers=http_client.headers(key), timeout=10
        )
    except httpx.HTTPError:
        return False
    return response.status_code == 200


def key_for(kb: str, client: str, *, rotate: bool = False) -> tuple[str, str]:
    """``(key, how)`` for ``client`` on knowledge base ``kb``; ``how`` is ``created``, ``reused`` or ``rotated``.

    A stored key that still works is reused, not rotated: rotating would break every other place that
    holds the same key (an env file, a hook). ``rotate=True`` replaces it, through the account's own key.
    """
    slot = f"{config.api_base()}|{kb}"
    data = _load()
    stored = (data.get(slot) or {}).get(client)
    if stored and _works(stored):
        if not rotate:
            return stored, "reused"
        fresh = http_client.request("POST", "/auth/rotate", key=stored)["api_key"]
        data[slot][client] = fresh
        _save(data)
        return fresh, "rotated"
    account = http_client.request(
        "POST", f"/agents/{kb}/service-accounts", json={"name": f"mcp-{client}", "role": "contributor"}
    )
    data.setdefault(slot, {})[client] = account["api_key"]
    _save(data)
    return account["api_key"], "created"
