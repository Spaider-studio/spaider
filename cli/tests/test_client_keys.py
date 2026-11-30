"""One service-account key per client: created once, reused on later runs, rotated only when asked."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from spaider_cli.lib import clientkeys, config
from spaider_cli.main import app

runner = CliRunner()


class Backend:
    """A stand-in for the API that records calls and hands out numbered keys."""

    def __init__(self, monkeypatch):
        self.calls: list[dict] = []
        self.valid: set[str] = set()
        self.issued = 0
        monkeypatch.setattr(httpx, "request", self.handle)

    def handle(self, method, url, json=None, params=None, headers=None, timeout=None):
        path = url.split("/api/v1", 1)[1]
        key = (headers or {}).get("X-Api-Key")
        self.calls.append({"method": method, "path": path, "key": key, "json": json})
        if (method, path) == ("GET", "/auth/whoami"):
            return httpx.Response(200 if key in self.valid else 401, json={})
        if method == "POST" and path.endswith("/service-accounts"):
            return httpx.Response(201, json={"api_key": self._new()})
        if (method, path) == ("POST", "/auth/rotate"):
            self.valid.discard(key)
            return httpx.Response(200, json={"api_key": self._new()})
        return httpx.Response(200, json={})

    def _new(self) -> str:
        self.issued += 1
        key = f"ss-issued-{self.issued}"
        self.valid.add(key)
        return key

    def posts(self, suffix: str) -> int:
        return sum(1 for c in self.calls if c["method"] == "POST" and c["path"].endswith(suffix))


@pytest.fixture
def backend(monkeypatch):
    config.save(api_key="sk-login", agent_id="kb1")
    return Backend(monkeypatch)


def test_the_first_run_creates_an_account_named_after_the_client(backend):
    key, how = clientkeys.key_for("kb1", "cursor")
    assert (key, how) == ("ss-issued-1", "created")
    create = [c for c in backend.calls if c["path"] == "/agents/kb1/service-accounts"][0]
    assert create["json"] == {"name": "mcp-cursor", "role": "contributor"} and create["key"] == "sk-login"


def test_the_second_run_reuses_the_key_and_creates_no_second_account(backend):
    first, _ = clientkeys.key_for("kb1", "cursor")
    second, how = clientkeys.key_for("kb1", "cursor")
    assert second == first and how == "reused"
    assert backend.posts("/service-accounts") == 1 and backend.posts("/auth/rotate") == 0


def test_each_client_has_its_own_account_and_key(backend):
    cursor, _ = clientkeys.key_for("kb1", "cursor")
    codex, _ = clientkeys.key_for("kb1", "codex")
    assert cursor != codex and backend.posts("/service-accounts") == 2


def test_a_revoked_key_is_replaced_by_a_new_account(backend):
    first, _ = clientkeys.key_for("kb1", "cursor")
    backend.valid.discard(first)
    second, how = clientkeys.key_for("kb1", "cursor")
    assert second != first and how == "created"


def test_rotating_goes_through_the_accounts_own_key_and_nothing_else(backend):
    first, _ = clientkeys.key_for("kb1", "cursor")
    fresh, how = clientkeys.key_for("kb1", "cursor", rotate=True)
    rotate = [c for c in backend.calls if c["path"] == "/auth/rotate"][0]
    assert how == "rotated" and fresh != first and rotate["key"] == first  # the account rotates itself
    assert clientkeys.key_for("kb1", "cursor") == (fresh, "reused")  # and the new key is the one kept


def test_the_stored_keys_are_in_a_private_file_next_to_the_config(backend):
    clientkeys.key_for("kb1", "cursor")
    path = config.config_path().with_name("client-keys.json")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert "ss-issued-1" in json.loads(path.read_text(encoding="utf-8")).popitem()[1]["cursor"]


def test_adding_a_client_twice_through_the_command_makes_one_account_and_prints_no_key(backend):
    for _ in range(2):
        result = runner.invoke(app, ["mcp", "add", "cursor"], catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert "ss-issued" not in result.output
    assert backend.posts("/service-accounts") == 1
    cursor = json.loads((Path.home() / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
    assert cursor["mcpServers"]["spaider"]["headers"]["Authorization"] == "Bearer ss-issued-1"


def test_add_with_rotate_key_replaces_the_key_in_the_config(backend):
    runner.invoke(app, ["mcp", "add", "cursor"], catch_exceptions=False)
    result = runner.invoke(app, ["mcp", "add", "cursor", "--rotate-key"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    cursor = json.loads((Path.home() / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
    assert cursor["mcpServers"]["spaider"]["headers"]["Authorization"] == "Bearer ss-issued-2"
