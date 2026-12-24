"""``spaider studio``: a browser that is signed in, without the key ever leaving the config file."""
from __future__ import annotations

import webbrowser
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from spaider_cli.lib import config, native, stack
from spaider_cli.main import app

runner = CliRunner(env={"COLUMNS": "200"})
KEY = "sk-owner-key"


class Server:
    def __init__(self) -> None:
        self.up, self.serves_studio, self.beside = True, True, False
        self.started: list[str] = []
        self.opened: list[str] = []
        self.opens = True

    def get(self, url, **_):
        request = httpx.Request("GET", url)
        if not self.up:
            raise httpx.ConnectError("refused", request=request)
        if url == "http://localhost:3000/login":
            if self.beside:
                return httpx.Response(200, request=request)
            raise httpx.ConnectError("refused", request=request)
        assert url == "http://localhost:8000/health"
        return httpx.Response(200, json={"healthy": True, "studio": self.serves_studio}, request=request)

    def request(self, method, url, headers=None, **_):
        request = httpx.Request(method, url)
        if headers.get("X-Api-Key") != KEY:
            return httpx.Response(401, json={"detail": "Missing or invalid API key."}, request=request)
        body = {"code": "lc-once"} if url.endswith("/auth/login-code") else {"id": "u1", "name": "Ann"}
        return httpx.Response(200, json=body, request=request)

    def open(self, link):
        self.opened.append(link)
        return self.opens


@pytest.fixture
def server(monkeypatch):
    server = Server()
    monkeypatch.setattr(httpx, "get", server.get)
    monkeypatch.setattr(httpx, "request", server.request)
    monkeypatch.setattr(webbrowser, "open", server.open)

    def start(checkout, log):
        server.started.append("native")
        server.up = True

    def compose(directory, *arguments, **_):
        server.started.append(str(directory))
        server.up = True

    monkeypatch.setattr(native, "start", start)
    monkeypatch.setattr(stack, "compose", compose)
    config.save(api_key=KEY)
    return server


def studio(*arguments):
    return runner.invoke(app, ["studio", *arguments])


def test_it_opens_the_studio_signed_in_and_shows_no_secret(server):
    result = studio()
    assert result.exit_code == 0, result.output
    # After the "#" nothing is sent to a server, so the code is in no log either.
    assert server.opened == ["http://localhost:8000/login#code=lc-once"]
    assert KEY not in result.output + server.opened[0] and "lc-once" not in result.output


def test_a_page_can_be_named(server):
    studio("reviews")
    assert server.opened == ["http://localhost:8000/login?next=/reviews#code=lc-once"]


def test_a_studio_in_its_own_container_is_found(server):
    server.serves_studio, server.beside = False, True
    assert studio().exit_code == 0
    assert server.opened == ["http://localhost:3000/login#code=lc-once"]


def test_without_a_browser_the_address_is_printed(server):
    server.opens = False
    assert "http://localhost:8000/login#code=lc-once" in studio().output
    server.opened.clear()
    assert "http://localhost:8000/login#code=lc-once" in studio("--print").output and server.opened == []


def test_after_a_restart_of_the_machine_it_starts_what_was_set_up_here(server, monkeypatch, tmp_path):
    server.up = False
    monkeypatch.setattr(native, "installed", lambda: True)
    assert studio().exit_code == 0 and server.started == ["native"]

    server.up, server.started = False, []
    monkeypatch.setattr(native, "installed", lambda: False)
    (tmp_path / "checkout").mkdir()
    (tmp_path / "checkout/docker-compose.yml").touch()
    stack.remember(tmp_path / "checkout")
    assert studio().exit_code == 0 and server.started == [str(tmp_path / "checkout")]


def test_it_says_what_is_missing(server, monkeypatch):
    server.serves_studio = False
    assert "This server has no Studio" in studio().output

    config.save(api_key=None)
    assert "spaider init" in studio().output

    server.up = False
    assert "spaider init" in studio().output and server.started == []
    config.save(api_base="https://memory.example/api/v1")
    assert "No answer from https://memory.example" in studio().output
    assert server.opened == []


@pytest.mark.parametrize("given, used", [
    ("http://localhost:8000", "http://localhost:8000/api/v1"),
    ("localhost:8000/", "http://localhost:8000/api/v1"),
    ("https://memory.example/api/v1/", "https://memory.example/api/v1"),
    ("https://example.com/spaider/api/v1", "https://example.com/spaider/api/v1"),
])
def test_the_address_of_the_server_is_enough(monkeypatch, given, used):
    monkeypatch.setenv("SPAIDER_API_BASE", given)
    assert config.api_base() == used


@pytest.mark.parametrize("command", [["agent", "list"], ["review", "list"]])
def test_a_wrong_address_is_explained(monkeypatch, command):
    page = httpx.Response(404, text="<html>nginx</html>", request=httpx.Request("GET", "http://localhost:9/x"))
    monkeypatch.setattr(httpx, "request", lambda *a, **k: page)
    monkeypatch.setattr(httpx.Client, "send", lambda self, request, **k: page)
    config.save(api_key=KEY, api_base="http://localhost:9/other", agent_id="kb1")
    result = runner.invoke(app, command)
    output = " ".join(result.output.split())
    assert result.exit_code == 1 and "spaider login --url" in output
    assert "nginx" not in output and "mozilla" not in output.lower()


def test_init_chooses_how_to_run(server, monkeypatch, tmp_path):
    """Outside a checkout nothing but this command is needed: no Docker, no clone."""
    from spaider_cli.commands import init

    used = []
    monkeypatch.setattr(init, "_configure_providers", lambda **options: {})
    monkeypatch.setattr(init, "_log_in", lambda token, native: None)
    monkeypatch.setattr(init, "_require_docker", lambda: None)
    monkeypatch.setattr(init.ops, "start_native", lambda directory: used.append("native"))
    monkeypatch.setattr(init.docker_lib, "wait_for_backend", lambda: True)
    monkeypatch.setattr(init.api_client, "find_agent_by_name", lambda name: init.api_client.Agent(id="kb1", name=name))

    def compose_up(repo, build):
        used.append((repo, build))
        return init.docker_lib.ComposeResult(True, "", "", 0)

    monkeypatch.setattr(init.docker_lib, "compose_up", compose_up)
    monkeypatch.setattr(init.sys, "platform", "darwin")
    monkeypatch.setattr(native.platform, "machine", lambda: "x86_64")
    assert runner.invoke(app, ["init", "--skip-mcp"]).exit_code == 0
    assert used.pop() != "native"  # an older Mac
    monkeypatch.setattr(native.platform, "machine", lambda: "arm64")

    assert runner.invoke(app, ["init", "--skip-mcp"]).exit_code == 0
    assert used.pop() == "native"

    assert runner.invoke(app, ["init", "--skip-mcp", "--docker"]).exit_code == 0
    home = Path.home() / ".spaider/stack"
    assert used.pop() == (home, False)
    settings = (home / ".env").read_text()
    assert f"SPAIDER_VERSION={native.SERVER_VERSION}" in settings and "COMPOSE_PROFILES=lite" in settings

    (tmp_path / "checkout").mkdir()
    (tmp_path / "checkout/.env.example").write_text("COMPOSE_PROFILES=full\n")
    assert runner.invoke(app, ["init", "--skip-mcp", "--repo", str(tmp_path / "checkout")]).exit_code == 0
    assert used.pop() == (tmp_path / "checkout", True)
    assert "COMPOSE_PROFILES=full" in (tmp_path / "checkout/.env").read_text()

    monkeypatch.setattr(init.sys, "platform", "win32")
    assert runner.invoke(app, ["init", "--skip-mcp"]).exit_code == 0
    assert used.pop() == (home, False)
