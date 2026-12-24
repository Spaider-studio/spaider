# ruff: noqa: E501
"""Bringing notes along: what is found, how it is taken apart, and that nothing is sent without a yes."""
from __future__ import annotations

import re

import pytest
import typer
from typer.testing import CliRunner

from spaider_cli.commands.notes import _chosen
from spaider_cli.lib import client, notes
from spaider_cli.main import app

runner = CliRunner(env={"COLUMNS": "200"})
CLAUDE = """# Zephyr

Zephyr is a small shop for kites, written in Go.

## Rules

Always keep to these:

- Run the tests with `make test` before every commit.
  They need the database on port 6000.

  Start it with `make db`.
- Never deploy on a Friday.
- Use Go.

```bash
# not a heading
make everything
```

To see it run:

```bash
make kites
```

### Release

1. Tag the version, and wait for the build.
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SPAIDER_CONFIG", str(tmp_path / "config.json"))
    root = tmp_path / "zephyr"
    root.mkdir()
    (root / "CLAUDE.md").write_text(CLAUDE)
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def server(monkeypatch):
    sent = []

    def answer(method, path, json=None, **_):
        sent.append((method, path, json))
        rows = []
        for item in json["statements"]:
            refused = "Friday" in item["text"]
            rows.append({"status": "refused", "reason": "It contains a key."} if refused else {"status": "waiting", "id": "1"})
        return {"statements": rows}

    monkeypatch.setattr(client, "request", answer)
    monkeypatch.setattr(client, "agent_or_exit", lambda agent: agent or "kb")
    return sent


def test_one_statement_per_bullet_and_paragraph_with_its_headings(project):
    texts = [note.text for note in notes.read(project / "CLAUDE.md", project)]
    assert texts == [
        "Zephyr: Zephyr is a small shop for kites, written in Go.",
        "Zephyr / Rules: Always keep to these: Run the tests with `make test` before every commit.\n  They need the database on port 6000.\n\n"
        "  Start it with `make db`.",
        "Zephyr / Rules: Always keep to these: Never deploy on a Friday.",
        "Zephyr / Rules: Always keep to these: Use Go.\n```bash\n# not a heading\nmake everything\n```",
        "Zephyr / Rules: To see it run:\n```bash\nmake kites\n```",
        "Zephyr / Rules / Release: Tag the version, and wait for the build.",
    ]


def test_nothing_gets_lost_or_turns_into_its_opposite():
    pieces = notes._pieces("# Rules\nNever do any of these:\n- Push to main\n- Deploy at night\n\nBuild it first.\n\n```\nmake\n```\n\nUse pnpm.")
    assert pieces == [
        "Rules: Never do any of these: Push to main", "Rules: Never do any of these: Deploy at night",
        "Rules: Build it first.\n```\nmake\n```", "Rules: Use pnpm.",
    ]
    assert notes._pieces("Never do this by hand:\n\nMove the data.\n\n- pnpm is used") == ["Never do this by hand: Move the data.", "pnpm is used"]
    assert notes._pieces("Never run:\n```\nrm\n```\n- Use the tests.") == ["Never run:\n```\nrm\n```", "Use the tests."]
    assert notes._pieces("# Tools\n- pnpm") == ["Tools: pnpm"]
    assert notes._pieces("One fact.\n\n```\n\nAnother fact.\n\nA third.")[-2:] == ["Another fact.", "A third."]


def test_a_link_out_of_the_project_and_what_is_no_text_are_left_alone(project, tmp_path):
    (tmp_path / "secrets.md").write_text("Something about another project.")
    (project / "AGENTS.md").symlink_to(tmp_path / "secrets.md")
    assert [path.name for path in notes.find(project)] == ["CLAUDE.md"]
    (project / "photo.md").write_bytes(b"\x89PNG\x00\x01 and more words")
    assert notes.read(project / "photo.md", project) == []


def test_the_source_is_the_file_and_when_it_last_changed(project):
    assert re.fullmatch(r"CLAUDE\.md \(\d{4}-\d\d-\d\d\)", notes.read(project / "CLAUDE.md", project)[0].source)


def test_everything_that_tools_read_is_found_once(project, tmp_path):
    (project / "AGENTS.md").symlink_to(project / "CLAUDE.md")
    (project / ".cursor/rules").mkdir(parents=True)
    (project / ".cursor/rules/style.mdc").write_text("---\nglobs: '*.go'\n---\nKeep every function below fifty lines.\n")
    own = tmp_path / "home/.claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(project.resolve())) / "memory"
    own.mkdir(parents=True)
    (own / "MEMORY.md").write_text("- [Ports](ports.md)")
    (own / "ports.md").write_text("---\nname: ports\ndescription: which ports are taken\n---\nThe API listens on port 9000.\n")
    (own / "long.md").write_text("---\nname: history\ndescription: all of it\n---\n" + "- It took a week to find out.\n" * 2 + "x" * 2000)
    found = notes.find(project)
    assert [path.name for path in found] == ["CLAUDE.md", "style.mdc", "long.md", "ports.md"]
    assert [note.text for note in notes.read(found[1], project)] == ["Keep every function below fifty lines."]
    assert [note.text for note in notes.read(found[3], project)] == ["which ports are taken\n\nThe API listens on port 9000."]
    assert [note.text for note in notes.read(found[2], project)][:2] == ["history: all of it", "history: It took a week to find out."]


def test_nothing_is_sent_without_a_yes(project, server):
    result = runner.invoke(app, ["import-notes"])
    assert result.exit_code == 1 and "Nothing was sent" in result.output and server == []
    result = runner.invoke(app, ["import-notes", "--show"])
    assert result.exit_code == 0 and "small shop for kites" in result.output and server == []


def test_it_says_what_waits_and_what_was_refused(project, server):
    result = runner.invoke(app, ["import-notes", "--yes"])
    assert result.exit_code == 0, result.output
    assert "5 waiting" in result.output and "1 refused from CLAUDE.md" in result.output
    [(method, path, body)] = server
    assert (method, path, body["agent_id"]) == ("POST", "/reviews", "kb") and len(body["statements"]) == 6


def test_a_project_without_notes(project, server):
    (project / "CLAUDE.md").unlink()
    result = runner.invoke(app, ["import-notes", "--yes"])
    assert result.exit_code == 0 and "No notes found" in result.output and server == []


def test_the_files_can_be_chosen():
    assert _chosen("all", 3) == [1, 2, 3] and _chosen("none", 3) == []
    assert _chosen("1, 3-5", 5) == [1, 3, 4, 5]
    for wrong in ("0", "4", "2-9", "3-1", "yes", "-1"):
        with pytest.raises(typer.Exit):
            _chosen(wrong, 3)
