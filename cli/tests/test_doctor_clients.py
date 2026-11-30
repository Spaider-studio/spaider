"""``spaider doctor`` looks at every client that has a SpAIder entry: where it points, how it holds the key,
whether its skill is there and current. A literal key in a repo file is a warning, and is never printed."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from spaider_cli.commands import doctor
from spaider_cli.lib import clients
from spaider_cli.lib import mcp as mcp_lib

URL = "http://localhost:8000/api/v1/mcp"
KEY = "ss-doctor-secret-0123456789"


@pytest.fixture
def world(tmp_path):
    home = Path(os.environ["HOME"])
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return home, repo


def row(rows, label):
    return next(r for r in rows if r.name == label)


def test_a_connected_client_shows_where_it_points_and_how_it_holds_the_key(world):
    home, repo = world
    clients.install("cursor", URL, KEY, scope="user", home=home, cwd=repo)
    mcp_lib.atomic_write_text(home / ".agents/skills/spaider/SKILL.md", mcp_lib.read_packaged_skill())
    result = row(doctor.check_clients(home, repo), "Cursor")
    assert result.status == "ok"
    assert URL in result.detail and "literal key" in result.detail and "skill: current" in result.detail
    assert KEY not in result.detail


def test_a_project_file_with_a_reference_is_fine(world):
    home, repo = world
    clients.install("cursor", URL, KEY, scope="project", home=home, cwd=repo)
    result = row(doctor.check_clients(home, repo), "Cursor")
    assert "env reference" in result.detail and "literal key" not in result.detail


def test_a_literal_key_in_a_repo_file_is_a_warning_and_is_never_printed(world):
    home, repo = world
    path = repo / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps({"mcpServers": {"spaider": {"url": URL, "headers": {"Authorization": f"Bearer {KEY}"}}}}),
        encoding="utf-8",
    )
    result = row(doctor.check_clients(home, repo), "Cursor")
    assert result.status == "warn" and "literal key in a repo file" in result.detail and KEY not in result.detail


def test_a_missing_or_stale_skill_is_a_warning_for_a_connected_client(world):
    home, repo = world
    clients.install("codex", URL, KEY, scope="user", home=home, cwd=repo)
    assert "skill: missing" in row(doctor.check_clients(home, repo), "Codex").detail
    mcp_lib.atomic_write_text(home / ".agents/skills/spaider/SKILL.md", "OLD")
    result = row(doctor.check_clients(home, repo), "Codex")
    assert result.status == "warn" and "out of date" in result.detail


def test_a_skill_in_a_shared_folder_does_not_make_an_unconnected_client_appear(world, monkeypatch):
    home, repo = world
    mcp_lib.atomic_write_text(home / ".claude/skills/spaider/SKILL.md", mcp_lib.read_packaged_skill())
    assert doctor.check_clients(home, repo) == []  # Cursor and opencode read that folder but are not connected


def test_an_installed_but_unconnected_client_gets_an_informational_row(world, monkeypatch):
    home, repo = world
    (home / ".gemini").mkdir()
    result = row(doctor.check_clients(home, repo), "Gemini CLI")
    assert result.status == "ok" and "not connected" in result.detail


def test_codex_and_the_bridge_are_read_too(world):
    home, repo = world
    clients.install("codex", URL, KEY, scope="user", home=home, cwd=repo)
    clients.install("claude-desktop", URL, KEY, scope="user", home=home, cwd=repo)
    rows = doctor.check_clients(home, repo)
    assert "literal key" in row(rows, "Codex").detail and URL in row(rows, "Codex").detail
    assert URL in row(rows, "Claude Desktop").detail and "literal key" in row(rows, "Claude Desktop").detail


def test_a_file_with_comments_is_still_read(world):
    home, repo = world
    path = home / ".cursor" / "mcp.json"
    path.parent.mkdir()
    entry = json.dumps({"url": URL, "headers": {"Authorization": "Bearer ${env:SPAIDER_MCP_KEY}"}})
    path.write_text('{\n  // mine\n  "mcpServers": {"spaider": ' + entry + "},\n}\n", encoding="utf-8")
    assert "env reference" in row(doctor.check_clients(home, repo), "Cursor").detail


def test_the_repo_scan_finds_a_key_in_any_client_file_and_names_the_file_only(world):
    home, repo = world
    (repo / ".cursorrules").write_text(f"# Bearer token: Bearer {KEY}\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("fine\n", encoding="utf-8")
    result = doctor.check_repo_keys(repo)
    assert result.status == "warn" and ".cursorrules" in result.detail and "AGENTS.md" not in result.detail
    assert KEY not in result.detail


def test_the_repo_scan_is_quiet_when_there_is_nothing(world):
    _, repo = world
    assert doctor.check_repo_keys(repo).status == "ok"
