"""Every client, at every scope, against the same rules. The registry in ``lib/clients.py`` is the one place
that knows where a client reads its MCP servers from, so the rules are checked over all of it:

* a literal key lives only in a private (0600) file in the home folder, never in a repository,
* a key is never an argument of a subprocess, never printed, and not in a result,
* running setup again changes nothing, and other servers and keys survive,
* a file with comments is never rewritten, a TOML file still parses, and clients without a confirmed
  format get a snippet with a placeholder instead of a write.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spaider_cli.lib import clients
from spaider_cli.lib import mcp as mcp_lib
from spaider_cli.main import app

URL = "http://localhost:8000/api/v1/mcp"
KEY = "ss-registry-secret-0123456789"
SCOPES = ("user", "project")
CASES = [(name, scope) for name in clients.SUPPORTED for scope in SCOPES]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A home, a git repo, and a fake `claude` that records its arguments and what it got on stdin."""
    home = Path(os.environ["HOME"])
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    log = tmp_path / "claude.log"
    script = tmp_path / "bin" / "claude"
    script.parent.mkdir()
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\ncat >> "{log}.stdin"\nexit 0\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr("spaider_cli.lib.mcp._claude_binary", lambda: str(script))
    return {"home": home, "repo": repo, "log": log}


def connect(world, client: str, scope: str, **kw) -> clients.Result:
    return clients.install(client, URL, KEY, scope=scope, home=world["home"], cwd=world["repo"], **kw)


def files_with_key(root: Path) -> list[Path]:
    return [
        p for p in root.rglob("*")
        if p.is_file() and ".git" not in p.parts and KEY in p.read_text(encoding="utf-8", errors="ignore")
    ]


# ---------------------------------------------------------------------------
# Where a key may live
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("client, scope", CASES)
def test_no_file_in_the_repo_ever_holds_the_key(world, client, scope):
    connect(world, client, scope)
    assert files_with_key(world["repo"]) == []


@pytest.mark.parametrize("client, scope", CASES)
def test_every_file_that_holds_the_key_is_private_and_in_the_home_folder(world, client, scope):
    result = connect(world, client, scope)
    holders = files_with_key(world["home"])
    # Through `claude mcp add-json` the key goes straight into Claude Code's own store (here a fake).
    assert holders or result.method == "claude-cli", "the key has to be somewhere the user can get it"
    for path in holders:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600, path
        assert world["repo"] not in path.parents


@pytest.mark.parametrize("client, scope", CASES)
def test_the_result_and_the_snippets_never_hold_the_key(world, client, scope):
    result = connect(world, client, scope)
    assert KEY not in repr(result) and KEY not in (result.manual or "")


@pytest.mark.parametrize("scope", SCOPES)
def test_the_key_is_never_an_argument_of_claude(world, scope):
    connect(world, "claude-code", scope)
    assert KEY not in world["log"].read_text(encoding="utf-8")
    assert KEY in Path(f"{world['log']}.stdin").read_text(encoding="utf-8")  # it travels on stdin


def test_a_bridge_gets_the_key_through_env_not_through_its_arguments(world):
    result = connect(world, "claude-desktop", "user")
    server = json.loads(result.config_path.read_text(encoding="utf-8"))["mcpServers"]["spaider"]
    assert KEY not in " ".join(server["args"]) and "Authorization:${AUTH_HEADER}" in server["args"]
    assert server["env"]["AUTH_HEADER"] == f"Bearer {KEY}"


REFERENCES = {
    "cursor": "${env:SPAIDER_MCP_KEY}",
    "opencode": "{env:SPAIDER_MCP_KEY}",
    "vscode": "${input:spaider-api-key}",
}


@pytest.mark.parametrize("client, reference", REFERENCES.items())
def test_project_files_carry_a_reference_and_the_key_waits_in_a_private_file(world, client, reference):
    result = connect(world, client, "project")
    text = result.config_path.read_text(encoding="utf-8")
    assert reference in text and KEY not in text
    assert result.config_path.is_relative_to(world["repo"])
    assert KEY in result.env_file.read_text(encoding="utf-8")
    assert stat.S_IMODE(os.stat(result.env_file).st_mode) == 0o600


# Claude Code's own entry is checked in test_claude_code_install.py; Claude Desktop has no project scope.
@pytest.mark.parametrize(
    "client,scope", [case for case in CASES if case[0] != "claude-code" and case != ("claude-desktop", "project")]
)
def test_every_entry_names_its_client(world, client, scope):
    """So that what it writes says which client wrote it."""
    result = connect(world, client, scope)
    shown = result.manual or result.config_path.read_text(encoding="utf-8")
    assert re.search(rf'X-Spaider-Client"?\s*[:=]\s*"?{client}\b', shown), shown


def test_vscode_asks_for_the_key_with_a_password_prompt(world):
    result = connect(world, "vscode", "project")
    data = json.loads(result.config_path.read_text(encoding="utf-8"))
    assert data["inputs"] == [
        {"type": "promptString", "id": "spaider-api-key", "description": "SpAIder API key", "password": True}
    ]
    connect(world, "vscode", "project")
    assert len(json.loads(result.config_path.read_text(encoding="utf-8"))["inputs"]) == 1  # not added twice


def test_codex_project_uses_bearer_token_env_var_and_user_uses_a_header(world):
    project = tomllib.loads(connect(world, "codex", "project").config_path.read_text(encoding="utf-8"))
    named = {"X-Spaider-Client": "codex"}
    assert project["mcp_servers"]["spaider"] == {
        "url": URL, "bearer_token_env_var": "SPAIDER_MCP_KEY", "http_headers": named,
    }
    user = tomllib.loads(connect(world, "codex", "user").config_path.read_text(encoding="utf-8"))
    assert user["mcp_servers"]["spaider"]["http_headers"] == {"Authorization": f"Bearer {KEY}", **named}


# ---------------------------------------------------------------------------
# Re-running, and what is already there
# ---------------------------------------------------------------------------

AUTOMATED = [
    (n, s) for n, s in CASES
    if n == "claude-code" or (clients.REGISTRY[n].user if s == "user" else clients.REGISTRY[n].project)
]


@pytest.mark.parametrize("client, scope", [c for c in AUTOMATED if c[0] != "claude-code"])
def test_running_it_twice_changes_nothing(world, client, scope):
    first = connect(world, client, scope)
    before = first.config_path.read_bytes()
    second = connect(world, client, scope)
    assert second.config_path.read_bytes() == before


@pytest.mark.parametrize("client, scope", [c for c in AUTOMATED if c[0] not in ("claude-code", "codex")])
def test_other_servers_and_keys_survive(world, client, scope):
    target = _target(client, scope)
    path = target.path(world["home"], world["repo"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"keep": {"me": 1}, target.container: {"other": {"command": "x"}}}), encoding="utf-8")
    connect(world, client, scope)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["keep"] == {"me": 1} and set(data[target.container]) == {"other", "spaider"}


def test_codex_keeps_the_rest_of_the_file_and_it_still_parses(world):
    path = world["home"] / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_text('model = "x"\n\n[mcp_servers.other]\ncommand = "y"\n', encoding="utf-8")
    connect(world, "codex", "user")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["model"] == "x" and set(data["mcp_servers"]) == {"other", "spaider"}


def test_codex_migrates_the_old_bridge_block_to_native_http(world):
    path = world["home"] / ".codex" / "config.toml"
    path.parent.mkdir()
    old = (
        "# spaider:start (managed by `spaider mcp add`)\n[mcp_servers.spaider]\ncommand = \"npx\"\n"
        f'args = ["-y", "mcp-remote", "{URL}", "--header", "Authorization: Bearer {KEY}old"]\n# spaider:end\n'
    )
    path.write_text('model = "x"\n\n' + old, encoding="utf-8")
    result = connect(world, "codex", "user")
    server = tomllib.loads(path.read_text(encoding="utf-8"))["mcp_servers"]["spaider"]
    assert "command" not in server and "args" not in server and server["url"] == URL
    assert KEY + "old" not in path.read_text(encoding="utf-8")  # the key left the command line
    assert result.backup is not None and stat.S_IMODE(os.stat(result.backup).st_mode) == 0o600


def test_a_table_the_user_wrote_by_hand_is_never_overwritten(world):
    path = world["home"] / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_text(f'[mcp_servers.spaider]\nurl = "{URL}"\n', encoding="utf-8")
    result = connect(world, "codex", "user")
    assert result.method == "manual" and path.read_text(encoding="utf-8") == f'[mcp_servers.spaider]\nurl = "{URL}"\n'


def _target(client: str, scope: str):
    spec = clients.REGISTRY[client]
    return spec.user if scope == "user" else spec.project


COMMENTED = [(n, s) for n, s in AUTOMATED if n != "claude-code" and _target(n, s).fmt == "json"]


@pytest.mark.parametrize("client, scope", COMMENTED)
def test_a_file_with_comments_is_never_rewritten(world, client, scope):
    target = _target(client, scope)
    path = target.path(world["home"], world["repo"])
    path.parent.mkdir(parents=True, exist_ok=True)
    original = '{\n  // my notes\n  "' + target.container + '": { "other": { "command": "x" }, },\n}\n'
    path.write_text(original, encoding="utf-8")
    result = connect(world, client, scope)
    assert path.read_text(encoding="utf-8") == original
    assert result.method == "manual" and "Add by hand" in result.manual and KEY not in result.manual


@pytest.mark.parametrize("client, scope", [(n, s) for n, s in CASES if (n, s) not in AUTOMATED])
def test_a_client_without_a_confirmed_format_gets_a_snippet_and_nothing_is_written(world, client, scope):
    result = connect(world, client, scope)
    assert result.method == "manual" and result.config_path is None and result.manual
    assert files_with_key(world["repo"]) == []
    if clients.REGISTRY[client].manual:
        assert "your SpAIder API key" in result.manual or "inputs" in result.manual or "ask" in result.manual.lower()


def test_a_project_file_with_a_literal_key_from_an_older_version_is_replaced_and_backed_up_outside_the_repo(world):
    path = world["repo"] / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps({"mcpServers": {"spaider": {"url": URL, "headers": {"Authorization": f"Bearer {KEY}"}}}}),
        encoding="utf-8",
    )
    result = connect(world, "cursor", "project")
    assert KEY not in path.read_text(encoding="utf-8")
    assert result.backup is not None and world["repo"] not in result.backup.parents
    assert KEY in result.backup.read_text(encoding="utf-8") and stat.S_IMODE(os.stat(result.backup).st_mode) == 0o600


def test_malformed_json_is_refused_and_left_alone(world):
    path = world["home"] / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text("{nope", encoding="utf-8")
    with pytest.raises(mcp_lib.MalformedConfigError):
        connect(world, "cursor", "user")
    assert path.read_text(encoding="utf-8") == "{nope"


def test_project_files_go_to_the_repo_root_from_a_subdirectory(world):
    sub = world["repo"] / "sub" / "dir"
    sub.mkdir(parents=True)
    result = clients.install("cursor", URL, KEY, scope="project", home=world["home"], cwd=sub)
    assert result.config_path == world["repo"].resolve() / ".cursor" / "mcp.json"


# ---------------------------------------------------------------------------
# Commands: nothing is printed that holds a key
# ---------------------------------------------------------------------------


def test_the_commands_never_print_the_key(world, monkeypatch):
    monkeypatch.chdir(world["repo"])  # `--scope project` writes into the repo it is run in
    runner = CliRunner()
    for args in (
        ["mcp", "install", "--api-key", KEY, "--for", "cursor", "--for", "codex", "--for", "zed"],
        ["mcp", "install", "--api-key", KEY, "--for", "opencode", "--for", "vscode", "--scope", "project"],
    ):
        result = runner.invoke(app, args, catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert KEY not in result.output
