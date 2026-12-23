"""Claude Code reads MCP servers from ``~/.claude.json``: top-level (user scope) and under ``projects`` (local
scope, private to one repo), and skills only from ``skills/<name>/SKILL.md``. Earlier versions wrote
``~/.claude/.mcp.json`` and a flat ``skills/spaider.md``, which Claude Code never loaded, and put the project
key into the repo's ``.mcp.json``, a file meant to be committed. These tests run against a temporary HOME and a
fake ``claude`` binary; nothing touches the real ``~/.claude``."""
from __future__ import annotations

import json
import os
import stat
import subprocess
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
    headers = {"Authorization": f"Bearer {key}", "X-Spaider-Client": "claude-code"}
    return {"type": "http", "url": URL, "headers": headers}


def fake_claude(tmp_path: Path, monkeypatch, *, exit_code: int = 0) -> Path:
    """A `claude` that only records how it was called: per call its arguments, HOME and working
    directory, and what it got on stdin when the last argument is ``-``. Returns the log file."""
    log = tmp_path / "claude-calls.log"
    script = tmp_path / "bin" / "claude"
    script.parent.mkdir()
    script.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        f'printf "HOME=%s\\n" "$HOME" >> "{log}"\n'
        f'printf "PWD=%s\\n" "$(pwd -P)" >> "{log}"\n'
        f'case "$*" in *" -") cat >> "{stdin_log(log)}" ;; esac\n'
        f"exit {exit_code}\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr("spaider_cli.lib.mcp._claude_binary", lambda: str(script))
    return log


def stdin_log(log: Path) -> Path:
    return log.with_name("claude-stdin.log")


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


def local_servers(home: Path, repo: Path) -> dict:
    """The servers of Claude Code's local scope for ``repo``."""
    return load(home / ".claude.json")["projects"][str(repo.resolve())]["mcpServers"]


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
    def test_uses_claude_mcp_add_json_with_the_key_on_stdin(self, home, tmp_path, monkeypatch):
        log = fake_claude(tmp_path, monkeypatch)
        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)
        calls = log.read_text(encoding="utf-8").splitlines()
        assert report.config_method == "claude-cli"
        # An existing name is removed first, otherwise `claude mcp add-json` refuses it.
        assert calls[0] == "mcp remove --scope user spaider"
        assert calls[3] == "mcp add-json --scope user spaider -"
        assert calls[4] == f"HOME={home}"  # it edits this home, not the real one
        # The key is never on a command line, where other local users could read it.
        assert KEY not in log.read_text(encoding="utf-8")
        assert json.loads(stdin_log(log).read_text(encoding="utf-8")) == entry()
        assert not (home / ".claude.json").exists()  # claude did the writing, we did not

    def test_inside_a_claude_code_session_the_file_is_edited_instead(self, home, tmp_path, monkeypatch):
        # There `claude mcp add-json` refuses stdin, so the binary is not even tried.
        log = fake_claude(tmp_path, monkeypatch)
        monkeypatch.setenv("CLAUDECODE", "1")
        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, home=home)
        assert report.config_method == "file" and not log.exists()
        assert load(home / ".claude.json")["mcpServers"]["spaider"] == entry()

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
    def test_the_key_goes_to_the_private_local_scope_and_never_into_the_repo(self, home, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        write_json(repo / ".mcp.json", {"mcpServers": {"other": {"command": "x"}}})
        project = {str(repo.resolve()): {"allowedTools": ["Bash"]}}
        write_json(home / ".claude.json", {"numStartups": 3, "projects": project})

        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, scope="project", project_root=repo, home=home)

        assert load(repo / ".mcp.json") == {"mcpServers": {"other": {"command": "x"}}}  # the repo file is untouched
        assert local_servers(home, repo) == {"spaider": entry()}
        data = load(home / ".claude.json")
        assert data["numStartups"] == 3 and data["projects"][str(repo.resolve())]["allowedTools"] == ["Bash"]
        assert "mcpServers" not in data  # not the user scope, so other repos don't get this memory
        assert report.config_path == home / ".claude.json" and report.config_method == "file"
        assert report.skill_path == repo / ".claude" / "skills" / "spaider" / "SKILL.md"
        assert report.skill_path.read_text(encoding="utf-8").startswith("---\nname: spaider\n")
        assert not any(KEY in p.read_text(encoding="utf-8") for p in repo.rglob("*") if p.is_file())

    def test_uses_claude_mcp_add_json_with_local_scope_from_the_repo(self, home, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        log = fake_claude(tmp_path, monkeypatch)
        report = mcp_lib.install_for_claude_code(url=URL, api_key=KEY, scope="project", project_root=repo, home=home)
        calls = log.read_text(encoding="utf-8").splitlines()
        assert report.config_method == "claude-cli"
        assert calls[0] == "mcp remove --scope local spaider" and calls[2] == f"PWD={repo.resolve()}"
        assert calls[3] == "mcp add-json --scope local spaider -" and calls[5] == f"PWD={repo.resolve()}"
        assert KEY not in log.read_text(encoding="utf-8")
        assert json.loads(stdin_log(log).read_text(encoding="utf-8")) == entry()

    def test_a_flat_project_skill_moves_to_the_loadable_path(self, tmp_path):
        old = tmp_path / ".claude" / "skills" / "spaider.md"
        old.parent.mkdir(parents=True)
        old.write_text("OLD", encoding="utf-8")
        report = mcp_lib.migrate_claude_code(scope="project", project_root=tmp_path)
        assert report.skill_moved and not old.exists()
        assert (tmp_path / ".claude" / "skills" / "spaider" / "SKILL.md").read_text(encoding="utf-8") == "OLD"
        assert backups(old.parent, "spaider.md")[0].read_text(encoding="utf-8") == "OLD"


def git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=cwd, check=True, capture_output=True,
    )


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git("init", "-q", cwd=path)
    git("commit", "-q", "--allow-empty", "-m", "init", cwd=path)
    return path


class TestProjectRoot:
    """Claude Code files a project's local-scope servers under its git root, whatever directory you stand in,
    and under the main working tree for every worktree of a repo. Outside git it is the directory itself.
    An entry under any other key is one Claude Code never finds. Checked against claude 2.1.331."""

    def test_from_a_subdirectory_the_key_is_the_repo_root_and_the_files_go_there(self, home, tmp_path):
        repo = make_repo(tmp_path / "repo")
        sub = repo / "sub" / "dir"
        sub.mkdir(parents=True)
        paths = mcp_lib.claude_code_paths(scope="project", home=home, project_root=sub)
        assert paths.mcp_project == str(repo.resolve())
        assert paths.skill_file == repo.resolve() / ".claude" / "skills" / "spaider" / "SKILL.md"
        assert paths.legacy_mcp_config == repo.resolve() / ".mcp.json"

    def test_the_file_fallback_from_a_subdirectory_writes_the_key_claude_code_reads(self, home, tmp_path):
        repo = make_repo(tmp_path / "repo")
        sub = repo / "sub"
        sub.mkdir()
        mcp_lib.install_for_claude_code(url=URL, api_key=KEY, scope="project", project_root=sub, home=home)
        assert list(load(home / ".claude.json")["projects"]) == [str(repo.resolve())]
        assert local_servers(home, repo) == {"spaider": entry()}
        assert not (sub / ".claude").exists()  # the skill is at the repo root

    def test_claude_is_run_from_the_repo_root(self, home, tmp_path, monkeypatch):
        repo = make_repo(tmp_path / "repo")
        sub = repo / "sub"
        sub.mkdir()
        log = fake_claude(tmp_path, monkeypatch)
        mcp_lib.install_for_claude_code(url=URL, api_key=KEY, scope="project", project_root=sub, home=home)
        pwds = {line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("PWD=")}
        assert pwds == {f"PWD={repo.resolve()}"}

    def test_in_a_worktree_the_key_is_the_main_working_tree_but_the_files_stay_in_the_worktree(self, home, tmp_path):
        main = make_repo(tmp_path / "main")
        git("worktree", "add", "-q", str(tmp_path / "wt"), "-b", "feature", cwd=main)
        deep = tmp_path / "wt" / "deep"
        deep.mkdir()
        paths = mcp_lib.claude_code_paths(scope="project", home=home, project_root=deep)
        assert paths.mcp_project == str(main.resolve())
        assert paths.skill_file == (tmp_path / "wt").resolve() / ".claude" / "skills" / "spaider" / "SKILL.md"
        assert paths.legacy_mcp_config == (tmp_path / "wt").resolve() / ".mcp.json"

    def test_in_the_main_working_tree_of_a_repo_with_worktrees_nothing_changes(self, home, tmp_path):
        main = make_repo(tmp_path / "main")
        git("worktree", "add", "-q", str(tmp_path / "wt"), "-b", "feature", cwd=main)
        paths = mcp_lib.claude_code_paths(scope="project", home=home, project_root=main)
        assert paths.mcp_project == str(main.resolve())
        assert paths.skill_file.parent.parent.parent.parent == main.resolve()

    def test_outside_git_it_is_the_directory_itself(self, home, tmp_path):
        plain = tmp_path / "plain" / "sub"
        plain.mkdir(parents=True)
        paths = mcp_lib.claude_code_paths(scope="project", home=home, project_root=plain)
        assert paths.mcp_project == str(plain.resolve())
        assert paths.skill_file == plain.resolve() / ".claude" / "skills" / "spaider" / "SKILL.md"

    def test_a_symlinked_path_is_followed_to_the_real_one(self, home, tmp_path):
        repo = make_repo(tmp_path / "repo")
        (repo / "s").mkdir()
        (tmp_path / "link").symlink_to(repo)
        paths = mcp_lib.claude_code_paths(scope="project", home=home, project_root=tmp_path / "link" / "s")
        assert paths.mcp_project == str(repo.resolve())

    def test_without_a_working_git_it_falls_back_to_the_directory(self, home, tmp_path, monkeypatch):
        repo = make_repo(tmp_path / "repo")
        monkeypatch.setattr(mcp_lib, "_git", lambda *a, **k: None)
        paths = mcp_lib.claude_code_paths(scope="project", home=home, project_root=repo)
        assert paths.mcp_project == str(repo.resolve())


class TestProjectMigration:
    """Versions up to 0.2.1 put the key into the repo's .mcp.json. SpAIder's own entries move to the
    local scope; everything else in that shared file stays."""

    @staticmethod
    def repo_with(tmp_path: Path, servers: dict, **extra) -> Path:
        repo = tmp_path / "repo"
        write_json(repo / ".mcp.json", {"mcpServers": servers, **extra})
        return repo

    def test_spaider_entries_leave_the_repo_and_other_servers_stay(self, home, tmp_path):
        github = {"type": "http", "url": "https://api.github.com/mcp", "headers": {"Authorization": "Bearer ghp_x"}}
        repo = self.repo_with(tmp_path, {"spaider": entry(), "spaider-uni": entry("sk-uni"), "github": github})
        (repo / ".mcp.json").chmod(0o644)

        report = mcp_lib.migrate_claude_code(scope="project", project_root=repo, home=home)

        assert report.moved_servers == ["spaider", "spaider-uni"] and report.source == repo / ".mcp.json"
        assert local_servers(home, repo) == {"spaider": entry(), "spaider-uni": entry("sk-uni")}
        assert load(repo / ".mcp.json") == {"mcpServers": {"github": github}}
        assert stat.S_IMODE(os.stat(repo / ".mcp.json").st_mode) == 0o644  # a shared repo file keeps its mode
        # The copy that still holds the keys is outside the repo, and private.
        assert not list(repo.glob("*.bak"))
        (backup,) = backups(home / ".spaider" / "backups", "repo-.mcp.json")
        assert stat.S_IMODE(os.stat(backup).st_mode) == 0o600
        assert not report.secret_in_git  # not a git repo

    def test_a_file_that_only_held_spaider_is_removed(self, home, tmp_path):
        repo = self.repo_with(tmp_path, {"spaider": entry()})
        mcp_lib.migrate_claude_code(scope="project", project_root=repo, home=home)
        assert not (repo / ".mcp.json").exists()
        assert local_servers(home, repo) == {"spaider": entry()}

    def test_env_references_and_other_urls_are_left_alone(self, home, tmp_path):
        servers = {
            "spaider": {"type": "http", "url": URL, "headers": {"Authorization": "Bearer ${SPAIDER_API_KEY}"}},
            "elsewhere": {"type": "http", "url": "https://example.com/mcp", "headers": {"Authorization": "Bearer x"}},
        }
        repo = self.repo_with(tmp_path, servers)
        report = mcp_lib.migrate_claude_code(scope="project", project_root=repo, home=home)
        assert not report.changed and load(repo / ".mcp.json")["mcpServers"] == servers
        assert not (home / ".claude.json").exists()

    def test_a_different_local_entry_is_never_overwritten(self, home, tmp_path):
        repo = self.repo_with(tmp_path, {"spaider": entry()})
        newer = {"mcpServers": {"spaider": entry("sk-new")}}
        write_json(home / ".claude.json", {"projects": {str(repo.resolve()): newer}})
        report = mcp_lib.migrate_claude_code(scope="project", project_root=repo, home=home)
        assert report.conflicts == ["spaider"] and report.moved_servers == []
        assert load(repo / ".mcp.json")["mcpServers"] == {"spaider": entry()}
        assert local_servers(home, repo)["spaider"] == entry("sk-new")

    def test_a_committed_file_says_to_rotate_the_key(self, home, tmp_path, monkeypatch):
        repo = self.repo_with(tmp_path, {"spaider": entry()})
        def git(*args: str) -> None:
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                            *args], cwd=repo, check=True, capture_output=True)
        git("init", "-q")
        git("add", ".mcp.json")
        git("commit", "-qm", "add mcp config")

        dry = mcp_lib.migrate_claude_code(scope="project", project_root=repo, home=home, dry_run=True)
        assert dry.secret_in_git and load(repo / ".mcp.json")["mcpServers"] == {"spaider": entry()}

        monkeypatch.chdir(repo)
        result = runner.invoke(app, ["mcp", "migrate", "--scope", "project"])
        assert result.exit_code == 0, result.output
        assert "rotate-key" in result.output and KEY not in result.output
        assert not (repo / ".mcp.json").exists() and local_servers(home, repo) == {"spaider": entry()}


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


def untyped(key: str) -> dict:
    """How older versions and hand-written files had it: a url and headers, but no `type`."""
    return {"url": URL, "headers": {"Authorization": f"Bearer {key}"}}


class TestMissingType:
    """Claude Code skips a server entry that has a `url` but no `"type": "http"`, with a warning in
    `claude mcp list`. That is why the entries in ~/.claude/.mcp.json never connected, and moving them
    verbatim would not have fixed it."""

    def test_a_moved_entry_without_a_type_gets_one_and_keeps_its_key(self, home):
        prime_legacy(home, {"spaider-uni": untyped("sk-uni")})
        mcp_lib.migrate_claude_code(home=home)
        moved = load(home / ".claude.json")["mcpServers"]["spaider-uni"]
        assert moved == {"type": "http", **untyped("sk-uni")}

    def test_an_entry_already_in_the_user_scope_is_repaired(self, home):
        write_json(
            home / ".claude.json",
            {"numStartups": 3, "mcpServers": {"spaider-uni": untyped("sk-uni"), "other": {"command": "x"}}},
        )
        report = mcp_lib.migrate_claude_code(home=home)
        data = load(home / ".claude.json")
        assert report.repaired == ["spaider-uni"] and report.changed
        assert data["mcpServers"]["spaider-uni"]["type"] == "http" and data["numStartups"] == 3
        assert data["mcpServers"]["other"] == {"command": "x"}  # nothing else is touched
        assert load(backups(home, ".claude.json")[0])["mcpServers"]["spaider-uni"] == untyped("sk-uni")

    def test_it_is_done_once(self, home):
        write_json(home / ".claude.json", {"mcpServers": {"spaider": untyped(KEY)}})
        mcp_lib.migrate_claude_code(home=home)
        assert mcp_lib.migrate_claude_code(home=home).changed is False

    def test_other_urls_and_entries_with_a_type_are_left_alone(self, home):
        elsewhere = {"url": "https://example.com/sse", "headers": {}}
        typed = {"type": "sse", "url": URL}
        write_json(home / ".claude.json", {"mcpServers": {"x": elsewhere, "y": typed, "z": {"command": "c"}}})
        report = mcp_lib.migrate_claude_code(home=home)
        assert report.repaired == [] and load(home / ".claude.json")["mcpServers"] == {
            "x": elsewhere, "y": typed, "z": {"command": "c"},
        }

    def test_a_dry_run_reports_and_writes_nothing(self, home):
        write_json(home / ".claude.json", {"mcpServers": {"spaider": untyped(KEY)}})
        report = mcp_lib.migrate_claude_code(home=home, dry_run=True)
        assert report.repaired == ["spaider"]
        assert load(home / ".claude.json")["mcpServers"]["spaider"] == untyped(KEY)
        assert not backups(home, ".claude.json")

    def test_an_untyped_old_entry_equals_its_typed_twin_and_is_not_a_conflict(self, home):
        prime_legacy(home, {"spaider": untyped(KEY)})
        write_json(home / ".claude.json", {"mcpServers": {"spaider": entry()}})
        report = mcp_lib.migrate_claude_code(home=home)
        assert report.conflicts == [] and report.moved_servers == ["spaider"]

    def test_local_scope_entries_are_repaired_too(self, home, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        key = str(repo.resolve())
        write_json(home / ".claude.json", {"projects": {key: {"mcpServers": {"spaider": untyped(KEY)}}}})
        mcp_lib.migrate_claude_code(scope="project", home=home, project_root=repo)
        assert local_servers(home, repo)["spaider"]["type"] == "http"

    def test_the_command_names_what_it_fixed_and_never_a_key(self, home):
        write_json(home / ".claude.json", {"mcpServers": {"spaider-uni": untyped(KEY)}})
        result = runner.invoke(app, ["mcp", "migrate"])
        assert result.exit_code == 0, result.output
        said = " ".join(result.output.split())
        assert "added the missing `type: http`" in said and "spaider-uni" in said and KEY not in result.output

    def test_doctor_warns_about_an_entry_without_a_type(self, home):
        write_json(home / ".claude.json", {"mcpServers": {"spaider": untyped(KEY)}})
        result = doctor.check_mcp_config(home=home)
        assert result.status == "warn" and "no type" in result.detail and "spaider mcp migrate" in result.detail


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
        assert result.exit_code == 1 and KEY not in result.output
        assert "not valid JSON" in " ".join(result.output.split())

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

        result = clients.install("claude-code", URL, KEY, home=home, cwd=home)
        assert result.config_path == home / ".claude.json"
        assert load(result.config_path)["mcpServers"]["spaider"] == entry()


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
