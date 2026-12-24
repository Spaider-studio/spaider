"""One machine, two SpAIders at the same address: each has its own owner and key."""
from __future__ import annotations

import json
import os
import stat

import pytest
from typer.testing import CliRunner

from spaider_cli.lib import api, client, config, native, stack
from spaider_cli.lib.api import Agent
from spaider_cli.main import app

runner = CliRunner(env={"COLUMNS": "200"})


class Server:
    """Whatever is running at the address right now."""

    def __init__(self) -> None:
        self.keys: set[str] = set()
        self.created = 0


@pytest.fixture
def server(monkeypatch, tmp_path):
    server = Server()

    def call(method, path, *, key=None, **options):
        used = key or config.api_key()
        if used not in server.keys:
            raise client.ApiError(401, "Invalid API key")
        return {"id": "u1", "name": "Ann", "org_role": "owner"}

    def bootstrap(token, org, owner, base=None):
        if server.keys:
            raise api.SpaiderApiError("already-bootstrapped")
        server.created += 1
        server.keys.add(f"sk-native-{server.created}")
        return {"api_key": f"sk-native-{server.created}"}

    def create_agent(name):
        if config.api_key() not in server.keys:
            raise api.SpaiderApiError("401 Invalid API key")
        return Agent(id=f"kb-{config.api_key()[3:]}", name=name, api_key="sk-agent")

    monkeypatch.setattr(client, "call", call)
    monkeypatch.setattr(api, "bootstrap", bootstrap)
    monkeypatch.setattr(api, "find_agent_by_name", lambda name: None)
    monkeypatch.setattr(api, "create_agent", create_agent)
    monkeypatch.setattr(native, "supported", lambda: None)
    monkeypatch.setattr(native, "start", lambda checkout, log: None)
    monkeypatch.setattr("spaider_cli.commands.init._configure_providers", lambda **options: {})
    monkeypatch.setattr(stack, "locate", lambda directory: tmp_path / "somewhere")
    monkeypatch.setattr(stack, "compose", lambda *a, **k: type("Result", (), {"returncode": 0})())
    return server


def _init():
    return runner.invoke(app, ["init", "--native", "--skip-mcp"])


def _kept():
    return sorted(config.config_path().parent.glob("config.backup-*.json"))


def test_a_first_install_needs_no_copy(server):
    result = _init()
    assert result.exit_code == 0, result.output
    assert config.api_key() == "sk-native-1" and _kept() == []


def test_the_key_of_the_docker_install_is_kept(server):
    config.save(api_key="sk-docker", agent_id="kb-docker", api_base="http://localhost:8000/api/v1")
    result = _init()
    assert result.exit_code == 0, result.output
    assert config.load()["api_key"] == "sk-native-1" and config.default_agent() == "kb-native-1"
    [kept] = _kept()
    assert json.loads(kept.read_text())["api_key"] == "sk-docker" and stat.S_IMODE(os.stat(kept).st_mode) == 0o600
    assert kept.name in result.output.replace("\n", "") and "new, empty SpAIder" in result.output
    assert "sk-docker" not in result.output and "sk-native-1" not in result.output

    # Running it again finds a working key and creates nothing.
    assert _init().exit_code == 0 and server.created == 1 and _kept() == [kept]


def test_each_start_uses_its_own_key(server):
    config.save(api_key="sk-docker", agent_id="kb-docker")
    assert _init().exit_code == 0
    mine, server.keys = server.keys, {"sk-docker"}
    result = runner.invoke(app, ["up"])
    assert result.exit_code == 0 and "spaider mcp install" in result.output
    assert config.api_key() == "sk-docker" and config.default_agent() == "kb-docker"
    server.keys = mine
    assert runner.invoke(app, ["up", "--native"]).exit_code == 0
    assert config.api_key() == "sk-native-1" and config.default_agent() == "kb-native-1" and len(_kept()) == 1
    # So does setting it up again after the other one was used.
    config.save(api_key="sk-something-else")
    server.keys = {"sk-docker"}
    assert _init().exit_code == 0 and config.api_key() == "sk-docker"


def test_an_owner_whose_key_is_unknown_is_not_replaced(server):
    config.save(api_key="sk-docker")
    server.keys = {"sk-of-someone"}
    result = _init()
    assert result.exit_code == 1 and "already has an owner" in " ".join(result.output.split())
    assert "spaider login" in result.output and config.api_key() == "sk-docker" and _kept() == []


def test_a_login_elsewhere_is_kept_and_not_used(server):
    config.save(api_key="sk-company", api_base="https://memory.example/api/v1", agent_id="kb1")
    result = _init()
    assert result.exit_code == 0 and "spaider login --url https://memory.example" in result.output
    assert config.api_base() == config.DEFAULT_API_BASE and config.api_key() == "sk-native-1"
    assert json.loads(_kept()[0].read_text())["api_base"] == "https://memory.example/api/v1"


@pytest.mark.parametrize("name, value", [
    ("SPAIDER_API_KEY", "sk-docker"), ("SPAIDER_API_BASE", "https://memory.example/api/v1"),
])
def test_a_variable_that_would_win_is_named(server, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    result = _init()
    assert result.exit_code == 1 and f"{name} is set" in result.output and server.created == 0


def test_help_says_what_happens_to_an_existing_install():
    output = " ".join(runner.invoke(app, ["init", "--help"]).output.replace("│", " ").split())
    assert "starts empty" in output and "keeps its own data" in output
