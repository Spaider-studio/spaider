"""Keeps tests away from the real config file and any server on this machine."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolate_config(tmp_path, monkeypatch):
    monkeypatch.setenv("SPAIDER_CONFIG", str(tmp_path / "isolated-config.json"))
    monkeypatch.setattr(
        "spaider_cli.lib.api.bootstrap",
        lambda token, org, owner, base=None: {"api_key": "sk-bootstrapped"},
        raising=True,
    )


@pytest.fixture(autouse=True)
def no_real_claude(monkeypatch):
    """A test never runs the real `claude` binary of whoever runs the tests."""
    monkeypatch.setattr("spaider_cli.lib.mcp._claude_binary", lambda: None)
    # Nor does a test see which clients happen to be installed on this machine.
    monkeypatch.setattr("spaider_cli.lib.clients._on_path", lambda binary: False)
    # Tests may run from inside a Claude Code session; each test decides that itself.
    monkeypatch.delenv("CLAUDECODE", raising=False)


@pytest.fixture(autouse=True)
def no_real_home(tmp_path, monkeypatch):
    """Path.home() is a temp folder, so no test can touch the real ~/.claude.json or ~/.claude."""
    home = tmp_path / "isolated-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture(autouse=True)
def no_real_cwd(tmp_path, monkeypatch):
    """A test runs in a temp folder, so a command that writes into the current repo cannot touch this checkout."""
    folder = tmp_path / "isolated-cwd"
    folder.mkdir()
    monkeypatch.chdir(folder)
