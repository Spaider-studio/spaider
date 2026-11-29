"""Claude Code reads MCP servers from ``~/.claude.json`` (user scope) and ``<repo>/.mcp.json`` (project scope),
and skills only from ``skills/<name>/SKILL.md``. Earlier versions wrote ``~/.claude/.mcp.json`` and a flat
``skills/spaider.md``, which Claude Code never loaded. These tests run against a temporary HOME and a fake
``claude`` binary; nothing touches the real ``~/.claude``."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spaider_cli.commands import doctor
from spaider_cli.lib import mcp as mcp_lib
from spaider_cli.main import app

runner = CliRunner()
URL = "http://localhost:8000/api/v1/mcp"
KEY = "sk-secret-do-not-print"


def entry(key: str = KEY) -> dict:
    return {"type": "http", "url": URL, "headers": {"Authorization": f"Bearer {key}"}}


def fake_claude(tmp_path: Path, monkeypatch, *, exit_code: int = 0) -> Path:
    """A `claude` that only records how it was called. Returns the log file."""
    log = tmp_path / "claude-calls.log"
    script = tmp_path / "bin" / "claude"
    script.parent.mkdir()
    script.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\nprintf "HOME=%s\\n" "$HOME" >> "{log}"\nexit {exit_code}\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr("spaider_cli.lib.mcp._claude_binary", lambda: str(script))
    return log


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    return path


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def backups(directory: Path, prefix: str) -> list[Path]:
    return sorted(directory.glob(f"{prefix}.*.bak"))


# ---------------------------------------------------------------------------
# User scope
# ---------------------------------------------------------------------------


class TestUserScopeWithoutClaudeBinary:
    def test_merges_into_claude_json_and_keeps_everything_else(self, home):
        original = {
            "numStartups": 12,
            "projects": {"/x": {"allowedTools": []}},
            "mcpServers": {"other": {"command": "x"}},
        }
        write_json(home / ".claude.json", original)

        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)

        data = load(home / ".claude.json")
        assert report.config_path == home / ".claude.json" and report.config_method == "file"
        assert data["mcpServers"]["spaider"] == entry()
        assert data["mcpServers"]["other"] == {"command": "x"}
        assert data["numStartups"] == 12 and data["projects"] == original["projects"]
        assert list(data)[:2] == ["numStartups", "projects"]  # key order is kept
        assert load(backups(home, ".claude.json")[0]) == original
        assert stat.S_IMODE(os.stat(home / ".claude.json").st_mode) == 0o600  # it holds a bearer token

    def test_creates_the_file_when_missing(self, home):
        mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)
        assert load(home / ".claude.json") == {"mcpServers": {"spaider": entry()}}
        assert not (home / ".claude" / ".mcp.json").exists()  # the file Claude Code never read

    def test_leaves_no_temp_files_behind(self, home):
        mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)
        assert not list(home.glob(".claude.json.*.tmp"))

    def test_malformed_claude_json_is_refused_and_left_alone(self, home):
        (home / ".claude.json").write_text("{not json", encoding="utf-8")
        with pytest.raises(mcp_lib.MalformedConfigError):
            mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)
        assert (home / ".claude.json").read_text(encoding="utf-8") == "{not json"

    def test_another_server_name_is_added_next_to_the_first(self, home):
        mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)
        mcp_lib.install_for_claude_code(url=URL, api_key="sk-uni", home=home, server_name="spaider-uni")
        servers = load(home / ".claude.json")["mcpServers"]
        assert set(servers) == {"spaider", "spaider-uni"}
        assert servers["spaider-uni"]["headers"]["Authorization"] == "Bearer sk-uni"


class TestUserScopeWithClaudeBinary:
    def test_uses_claude_mcp_add_with_user_scope(self, home, tmp_path, monkeypatch):
        log = fake_claude(tmp_path, monkeypatch)
        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)
        calls = log.read_text(encoding="utf-8").splitlines()
        assert report.config_method == "claude-cli"
        # An existing name is removed first, otherwise `claude mcp add` refuses it.
        assert calls[0] == "mcp remove --scope user spaider"
        assert calls[2] == f"mcp add --scope user --transport http spaider {URL} --header Authorization: Bearer {KEY}"
        assert calls[3] == f"HOME={home}"  # it edits this home, not the real one
        assert not (home / ".claude.json").exists()  # claude did the writing, we did not

    def test_falls_back_to_the_file_when_claude_fails(self, home, tmp_path, monkeypatch):
        fake_claude(tmp_path, monkeypatch, exit_code=1)
        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)
        assert report.config_method == "file"
        assert load(home / ".claude.json")["mcpServers"]["spaider"] == entry()

    def test_no_claude_cli_never_runs_the_binary(self, home, tmp_path, monkeypatch):
        log = fake_claude(tmp_path, monkeypatch)
        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home, use_claude_cli=False)
        assert report.config_method == "file" and not log.exists()


# ---------------------------------------------------------------------------
# Project scope
# ---------------------------------------------------------------------------


class TestProjectScope:
    def test_writes_mcp_json_and_a_nested_skill_and_leaves_the_home_alone(self, home, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        write_json(repo / ".mcp.json", {"mcpServers": {"other": {"command": "x"}}})

        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, scope="project", project_root=repo, home=home)

        assert load(repo / ".mcp.json")["mcpServers"] == {"other": {"command": "x"}, "spaider": entry()}
        assert report.skill_path == repo / ".claude" / "skills" / "spaider" / "SKILL.md"
        assert report.skill_path.read_text(encoding="utf-8").startswith("---\nname: spaider\n")
        assert report.config_method is None
        assert list(home.iterdir()) == []  # nothing in the user's home

    def test_a_flat_project_skill_moves_to_the_loadable_path(self, tmp_path):
        old = tmp_path / ".claude" / "skills" / "spaider.md"
        old.parent.mkdir(parents=True)
        old.write_text("OLD", encoding="utf-8")
        report = mcp_lib.migrate_claude_code(scope="project", project_root=tmp_path)
        assert report.skill_moved and not old.exists()
        assert (tmp_path / ".claude" / "skills" / "spaider" / "SKILL.md").read_text(encoding="utf-8") == "OLD"
        assert backups(old.parent, "spaider.md")[0].read_text(encoding="utf-8") == "OLD"


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------

THREE = {name: entry(f"sk-{name}") for name in ("spaider", "spaider-uni", "spaider-business")}


def prime_legacy(home: Path, servers: dict | None = None, **extra) -> Path:
    legacy = home / ".claude" / ".mcp.json"
    write_json(legacy, {"mcpServers": servers if servers is not None else THREE, **extra})
    skill = home / ".claude" / "skills" / "spaider.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("OLD SKILL", encoding="utf-8")
    return legacy


class TestMigration:
    def test_moves_every_server_and_the_skill_and_removes_the_stale_files(self, home):
        legacy = prime_legacy(home)
        write_json(home / ".claude.json", {"numStartups": 3})

        report = mcp_lib.migrate_claude_code(home=home)

        assert report.moved_servers == ["spaider", "spaider-uni", "spaider-business"] and report.skill_moved
        data = load(home / ".claude.json")
        assert data["mcpServers"] == THREE  # verbatim, the keys are not rotated
        assert data["numStartups"] == 3
        assert not legacy.exists() and not (home / ".claude" / "skills" / "spaider.md").exists()
        assert (home / ".claude" / "skills" / "spaider" / "SKILL.md").read_text(encoding="utf-8") == "OLD SKILL"

    def test_everything_that_changes_is_backed_up_first(self, home):
        prime_legacy(home)
        write_json(home / ".claude.json", {"numStartups": 3})
        mcp_lib.migrate_claude_code(home=home)
        assert load(backups(home / ".claude", ".mcp.json")[0])["mcpServers"] == THREE
        assert load(backups(home, ".claude.json")[0]) == {"numStartups": 3}
        assert backups(home / ".claude" / "skills", "spaider.md")[0].read_text(encoding="utf-8") == "OLD SKILL"

    def test_the_report_names_things_and_never_holds_a_key(self, home):
        prime_legacy(home)
        report = mcp_lib.migrate_claude_code(home=home)
        assert "sk-" not in repr(report)

    def test_a_different_entry_of_the_same_name_is_never_overwritten(self, home):
        legacy = prime_legacy(home)
        write_json(home / ".claude.json", {"mcpServers": {"spaider": entry("sk-newer")}})
        report = mcp_lib.migrate_claude_code(home=home)
        assert report.conflicts == ["spaider"] and report.moved_servers == ["spaider-uni", "spaider-business"]
        assert load(home / ".claude.json")["mcpServers"]["spaider"] == entry("sk-newer")
        assert load(legacy) == {"mcpServers": {"spaider": THREE["spaider"]}}  # the conflicting one stays

    def test_an_identical_entry_is_dropped_from_the_stale_file_and_not_duplicated(self, home):
        legacy = prime_legacy(home, {"spaider": entry()})
        write_json(home / ".claude.json", {"mcpServers": {"spaider": entry()}})
        report = mcp_lib.migrate_claude_code(home=home)
        assert report.moved_servers == ["spaider"] and report.conflicts == []
        assert load(home / ".claude.json")["mcpServers"] == {"spaider": entry()} and not legacy.exists()

    def test_other_keys_of_the_stale_file_are_kept(self, home):
        legacy = prime_legacy(home, {"spaider": entry()}, somethingElse=True)
        mcp_lib.migrate_claude_code(home=home)
        assert load(legacy) == {"somethingElse": True}

    def test_an_existing_new_skill_wins_over_the_flat_one(self, home):
        prime_legacy(home, {})
        new = home / ".claude" / "skills" / "spaider" / "SKILL.md"
        new.parent.mkdir(parents=True)
        new.write_text("NEWER", encoding="utf-8")
        mcp_lib.migrate_claude_code(home=home)
        assert new.read_text(encoding="utf-8") == "NEWER" and not (new.parent.parent / "spaider.md").exists()

    def test_running_it_twice_changes_nothing_the_second_time(self, home):
        prime_legacy(home)
        mcp_lib.migrate_claude_code(home=home)
        assert mcp_lib.migrate_claude_code(home=home).changed is False

    def test_dry_run_reports_and_changes_nothing(self, home):
        legacy = prime_legacy(home)
        report = mcp_lib.migrate_claude_code(home=home, dry_run=True)
        assert report.moved_servers and report.skill_moved
        assert legacy.exists() and not (home / ".claude.json").exists() and not backups(home / ".claude", ".mcp.json")

    def test_a_malformed_stale_file_is_refused_and_kept(self, home):
        legacy = home / ".claude" / ".mcp.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("{broken", encoding="utf-8")
        with pytest.raises(mcp_lib.MalformedConfigError):
            mcp_lib.migrate_claude_code(home=home)
        assert legacy.read_text(encoding="utf-8") == "{broken"

    def test_install_migrates_first_and_the_original_survives_in_a_backup(self, home):
        prime_legacy(home)
        report = mcp_lib.install_for_claude_code(url=URL, api_key="sk-fresh", home=home)
        servers = load(home / ".claude.json")["mcpServers"]
        assert set(servers) == set(THREE) and servers["spaider"]["headers"]["Authorization"] == "Bearer sk-fresh"
        assert servers["spaider-uni"] == THREE["spaider-uni"]
        assert report.migration.moved_servers == list(THREE)
        assert any(load(b).get("mcpServers") == THREE for b in backups(home / ".claude", ".mcp.json"))

    def test_two_backups_in_the_same_second_do_not_overwrite_each_other(self, tmp_path, monkeypatch):
        monkeypatch.setattr(mcp_lib, "_timestamp_suffix", lambda: "20260101T000000Z")
        target = tmp_path / "f.json"
        target.write_text("first", encoding="utf-8")
        one = mcp_lib.backup_if_exists(target)
        target.write_text("second", encoding="utf-8")
        two = mcp_lib.backup_if_exists(target)
        assert one != two and one.read_text(encoding="utf-8") == "first" and two.read_text(encoding="utf-8") == "second"


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


class TestCommands:
    def test_install_writes_the_user_scope_entry_under_a_chosen_name(self, home):
        result = runner.invoke(app, ["mcp", "install", "--api-key", KEY, "--name", "spaider-uni", "--no-claude-cli"])
        assert result.exit_code == 0, result.output
        assert load(home / ".claude.json")["mcpServers"]["spaider-uni"] == entry()
        assert (home / ".claude" / "skills" / "spaider" / "SKILL.md").exists()

    def test_install_never_prints_the_key(self, home, tmp_path, monkeypatch):
        prime_legacy(home)
        fake_claude(tmp_path, monkeypatch)
        result = runner.invoke(app, ["mcp", "install", "--api-key", KEY])
        assert result.exit_code == 0, result.output
        assert KEY not in result.output and "sk-spaider" not in result.output

    def test_install_reports_a_malformed_config_instead_of_a_traceback(self, home):
        (home / ".claude.json").write_text("{nope", encoding="utf-8")
        result = runner.invoke(app, ["mcp", "install", "--api-key", KEY, "--no-claude-cli"])
        assert result.exit_code == 1 and "not valid JSON" in result.output and KEY not in result.output

    def test_migrate_dry_run_then_real(self, home):
        legacy = prime_legacy(home)
        dry = runner.invoke(app, ["mcp", "migrate", "--dry-run"])
        assert dry.exit_code == 0 and "would move" in dry.output and "spaider-uni" in dry.output
        assert legacy.exists()
        real = runner.invoke(app, ["mcp", "migrate"])
        assert real.exit_code == 0, real.output
        assert "sk-" not in real.output and not legacy.exists()
        assert set(load(home / ".claude.json")["mcpServers"]) == set(THREE)
        assert "nothing to migrate" in runner.invoke(app, ["mcp", "migrate"]).output

    def test_skill_command_moves_the_flat_skill_and_leaves_servers_alone(self, home):
        legacy = prime_legacy(home)
        result = runner.invoke(app, ["mcp", "skill"])
        assert result.exit_code == 0, result.output
        assert "spaider.recall" in (home / ".claude" / "skills" / "spaider" / "SKILL.md").read_text(encoding="utf-8")
        assert not (home / ".claude" / "skills" / "spaider.md").exists()
        assert load(legacy)["mcpServers"] == THREE  # `skill` does not touch MCP entries

    def test_mcp_add_claude_code_writes_the_file_claude_code_reads(self, home):
        from spaider_cli.lib import clients

        path = clients.install("claude-code", URL, KEY, cwd=home)
        assert path == home / ".claude.json" and load(path)["mcpServers"]["spaider"] == entry()


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------


class TestDoctorSeesTheNewPlaces:
    def test_entry_in_claude_json_is_ok(self, home):
        write_json(home / ".claude.json", {"mcpServers": {"spaider": entry()}})
        assert doctor.check_mcp_config(home=home).status == "ok"

    def test_entry_only_in_the_stale_file_warns_with_the_fix(self, home):
        prime_legacy(home)
        result = doctor.check_mcp_config(home=home)
        assert result.status == "warn" and "spaider mcp migrate" in result.detail

    def test_stale_leftovers_next_to_a_good_entry_still_warn(self, home):
        prime_legacy(home)
        write_json(home / ".claude.json", {"mcpServers": {"spaider": entry()}})
        assert doctor.check_mcp_config(home=home).status == "warn"

    def test_a_flat_skill_is_flagged_and_the_nested_one_is_ok(self, home):
        prime_legacy(home, {})
        assert "spaider mcp migrate" in doctor.check_skill_file(home=home).detail
        mcp_lib.migrate_claude_code(home=home)
        mcp_lib.atomic_write_text(home / ".claude" / "skills" / "spaider" / "SKILL.md", mcp_lib.read_packaged_skill())
        assert doctor.check_skill_file(home=home).status == "ok"
