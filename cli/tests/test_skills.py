"""The skill is the open-standard ``spaider/SKILL.md``, installed into the fewest folders that reach every
selected client, and the guidance older versions wrote into rules files moves out once a client has it."""
from __future__ import annotations

import fnmatch
import itertools
import os
import re
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from spaider_cli.lib import clients, skills
from spaider_cli.lib import mcp as mcp_lib
from spaider_cli.main import app

URL = "http://localhost:8000/api/v1/mcp"
KEY = "ss-skill-test-secret-0123456789"
SKILL = mcp_lib.read_packaged_skill()


@pytest.fixture
def world(tmp_path):
    home = Path(os.environ["HOME"])
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return {"home": home, "repo": repo}


def put(world, selected, scope="user", cwd=None):
    return skills.install(selected, scope, home=world["home"], root=world["repo"], cwd=cwd or world["repo"])


def folders_written(report, base: Path) -> set[str]:
    return {str(p.parent.parent.relative_to(base)) for p in report.written}


# ---------------------------------------------------------------------------
# The skill itself follows agentskills.io
# ---------------------------------------------------------------------------


def frontmatter(text: str) -> tuple[dict[str, str], str]:
    head, body = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S).groups()
    return dict(line.split(": ", 1) for line in head.splitlines()), body


def test_the_packaged_skill_follows_the_open_standard():
    fields, body = frontmatter(SKILL)
    assert set(fields) == {"name", "description"}  # nothing a client would have to ignore
    assert fields["name"] == "spaider" and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", fields["name"])
    assert 1 <= len(fields["description"]) <= 1024
    assert SKILL.count("\n") < 500 and body.strip()


def test_the_skill_names_only_tools_that_exist():
    server = (Path(__file__).resolve().parents[2] / "backend/app/api/v1/mcp_server.py").read_text(encoding="utf-8")
    real = set(re.findall(r'name="(spaider\.[a-z_]+)"', server))
    mentioned = set(re.findall(r"`(spaider\.[a-z_]+)[`(]", SKILL))
    assert mentioned and mentioned <= real, mentioned - real


def test_the_skill_is_covered_by_the_package_data():
    patterns = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )["tool"]["setuptools"]["package-data"]["spaider_cli"]
    assert any(fnmatch.fnmatch("skills/spaider/SKILL.md", pattern) for pattern in patterns)


# ---------------------------------------------------------------------------
# Which folders
# ---------------------------------------------------------------------------

CASES = {
    ("claude-code",): [".claude/skills"],
    ("codex",): [".agents/skills"],
    ("opencode",): [".agents/skills"],  # it reads three; the shared one wins the tie
    ("gemini",): [".agents/skills"],
    ("claude-code", "codex"): [".agents/skills", ".claude/skills"],  # nothing reads both
    ("claude-code", "cursor"): [".claude/skills"],  # Cursor reads Claude Code's folder, so one copy serves both
    ("claude-code", "opencode"): [".claude/skills"],
    ("cursor", "codex"): [".agents/skills"],
    ("windsurf", "zed", "claude-desktop"): [],
}


@pytest.mark.parametrize("selected, expected", CASES.items())
def test_the_fewest_folders_that_reach_every_client(selected, expected):
    assert sorted(skills.choose_folders(list(selected), "user")) == expected


@pytest.mark.parametrize("scope", ["user", "project"])
def test_every_selection_is_covered_with_no_folder_nobody_reads(scope):
    names = clients.SUPPORTED
    for size in range(1, len(names) + 1):
        for combo in itertools.combinations(names, size):
            chosen = set(skills.choose_folders(list(combo), scope))
            capable = [c for c in combo if skills.reads(c, scope)]
            assert all(set(skills.reads(c, scope)) & chosen for c in capable), combo
            assert chosen <= {f for c in capable for f in skills.reads(c, scope)}, combo
            assert len(chosen) <= len(capable), combo


def test_writes_only_the_chosen_folders_and_is_idempotent(world):
    report = put(world, ["claude-code", "cursor", "windsurf"])
    assert folders_written(report, world["home"]) == {".claude/skills"}
    assert (world["home"] / ".claude/skills/spaider/SKILL.md").read_text(encoding="utf-8") == SKILL
    assert not (world["home"] / ".agents").exists()
    again = put(world, ["claude-code", "cursor", "windsurf"])
    assert (world["home"] / ".claude/skills/spaider/SKILL.md").read_text(encoding="utf-8") == SKILL
    assert len(again.backups) == 1  # the previous copy, kept
    assert any("Windsurf" in note and "no skill" in note for note in again.notes)


def test_project_scope_writes_into_the_repo_root(world):
    report = put(world, ["codex", "opencode"], scope="project", cwd=world["repo"])
    assert report.written == [world["repo"] / ".agents/skills/spaider/SKILL.md"]


def test_a_client_that_reads_two_chosen_folders_is_told(world):
    report = put(world, ["claude-code", "codex", "cursor"])
    assert folders_written(report, world["home"]) == {".claude/skills", ".agents/skills"}
    assert any("Cursor" in note and "twice" in note for note in report.notes)


def test_a_copy_left_by_an_earlier_run_is_reported_not_deleted(world):
    old = world["home"] / ".claude/skills/spaider/SKILL.md"
    old.parent.mkdir(parents=True)
    old.write_text("EARLIER", encoding="utf-8")
    report = put(world, ["cursor"])  # now goes to .agents/skills, which Cursor reads next to .claude/skills
    assert old.read_text(encoding="utf-8") == "EARLIER"
    assert any("Cursor" in note and "twice" in note for note in report.notes)


def test_refresh_rewrites_the_copies_that_exist_and_installs_for_claude_code_when_there_are_none(world):
    first = skills.refresh("user", home=world["home"], root=world["repo"])
    assert first.written == [world["home"] / ".claude/skills/spaider/SKILL.md"]
    other = world["home"] / ".agents/skills/spaider/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("STALE", encoding="utf-8")
    skills.refresh("user", home=world["home"], root=world["repo"])
    assert other.read_text(encoding="utf-8") == SKILL


# ---------------------------------------------------------------------------
# Older guidance in rules files
# ---------------------------------------------------------------------------


def legacy_cursorrules(key: str, before: str = "") -> str:
    dash = "—"
    banner = (
        f"# ── SpAIder MCP {dash} auto-installed by `spaider mcp install --for cursor` ──\n"
        f"# MCP endpoint: {URL}\n# Bearer token: {key}\n"
        "# Edit above if needed; the skill content below is portable.\n\n"
    )
    return before + banner + SKILL


def test_the_marked_block_leaves_agents_md_and_the_rest_stays(world):
    path = world["home"] / ".config/opencode/AGENTS.md"
    path.parent.mkdir(parents=True)
    block = f"{skills.BLOCK_START}\n# SpAIder memory\nold guidance\n{skills.BLOCK_END}\n"
    path.write_text("my own rules\n\n" + block + "\nmore of mine\n", encoding="utf-8")
    report = put(world, ["opencode"])
    text = path.read_text(encoding="utf-8")
    assert "my own rules" in text and "more of mine" in text
    assert "spaider:start" not in text and "old guidance" not in text
    assert report.guidance_removed == [path]


def test_an_agents_md_that_held_only_the_block_is_removed(world):
    path = world["home"] / ".config/opencode/AGENTS.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"{skills.BLOCK_START}\nold\n{skills.BLOCK_END}\n", encoding="utf-8")
    put(world, ["opencode"])
    assert not path.exists()


def test_the_cursorrules_block_leaves_with_its_key_and_the_backup_is_private_and_outside_the_repo(world):
    path = world["repo"] / ".cursorrules"
    path.write_text(legacy_cursorrules(KEY, before="# my cursor rules\nbe brief\n\n"), encoding="utf-8")
    report = put(world, ["cursor"], cwd=world["repo"])
    assert path.read_text(encoding="utf-8") == "# my cursor rules\nbe brief\n"
    assert KEY not in path.read_text(encoding="utf-8")
    (backup,) = [b for b in report.backups if ".cursorrules" in b.name]
    assert world["repo"] not in backup.parents and KEY in backup.read_text(encoding="utf-8")
    assert stat.S_IMODE(os.stat(backup).st_mode) == 0o600


def test_a_cursorrules_that_held_only_the_block_is_removed(world):
    path = world["repo"] / ".cursorrules"
    path.write_text(legacy_cursorrules(KEY), encoding="utf-8")
    put(world, ["cursor"])
    assert not path.exists()


def test_a_committed_cursorrules_says_to_rotate_the_key(world):
    path = world["repo"] / ".cursorrules"
    path.write_text(legacy_cursorrules(KEY), encoding="utf-8")
    subprocess.run(["git", "add", ".cursorrules"], cwd=world["repo"], check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@e.c", "-c", "user.name=t", "commit", "-q", "-m", "x"], cwd=world["repo"], check=True
    )
    assert put(world, ["cursor"]).rotate == [path]


def test_a_block_that_was_edited_by_hand_is_left_alone(world):
    path = world["repo"] / ".cursorrules"
    text = "# ── SpAIder MCP notes of mine\n\nnot the generated block\n"
    path.write_text(text, encoding="utf-8")
    put(world, ["cursor"])
    assert path.read_text(encoding="utf-8") == text


def test_guidance_stays_for_a_client_that_was_not_selected(world):
    path = world["home"] / ".config/opencode/AGENTS.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"{skills.BLOCK_START}\nold\n{skills.BLOCK_END}\n", encoding="utf-8")
    put(world, ["codex"])
    assert path.exists()


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


def test_install_for_several_clients_prints_the_skill_places_and_never_the_key(world, monkeypatch):
    monkeypatch.chdir(world["repo"])
    result = CliRunner().invoke(
        app, ["mcp", "install", "--api-key", KEY, "--for", "opencode", "--for", "codex", "--for", "zed"],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
    assert KEY not in result.output
    assert str(world["home"] / ".agents/skills/spaider/SKILL.md") in result.output.replace("\n", "")
    assert not (world["home"] / ".claude").exists()  # Claude Code was not selected
