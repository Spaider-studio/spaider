"""What may be merged without a person: scripts/merge_small.py."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "merge_small.py"
_spec = importlib.util.spec_from_file_location("merge_small", SCRIPT)
merge_small = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(merge_small)

BOT = "dependabot[bot]"
PASSED = [{"name": "ci-ok", "conclusion": "success", "app": {"id": 15368}}]


def ask(
    *paths, author="MYCL94", draft=False, fork=False, status="modified", updates=("minor",), by=None, checks=PASSED,
    before=None,
):
    repo = {"full_name": "o/r"}
    said = "\n".join(f"- dependency-name: p\n  update-type: version-update:semver-{size}" for size in updates)
    return merge_small.why_not(
        {
            "user": {"login": author}, "draft": draft, "base": {"ref": "main", "repo": repo},
            "head": {"repo": {"full_name": "x/r"} if fork else repo},
        },
        [{"filename": path, "status": status, **({"previous_filename": before} if before else {})} for path in paths],
        [{"author": {"login": by or author}, "commit": {"message": said, "verification": {"verified": True}}}],
        checks,
    )


@pytest.mark.parametrize("paths", [
    ["docs/studio.md", "docs/images/reviews.png", "README.md", "CHANGELOG.md", "sdk/python/README.md"],
    ["backend/tests/core/test_reviews.py", "cli/tests/test_mcp.py", "frontend/e2e/feed.spec.ts"],
    ["frontend/src/lib/auth.test.ts"],
])
def test_only_documentation_or_only_tests_may(paths):
    assert ask(*paths) is None


@pytest.mark.parametrize("path", [
    "frontend/src/lib/auth.ts", "backend/app/main.py", ".github/workflows/ci.yml", ".github/dependabot.yml",
    "SECURITY.md",
    "RELEASING.md", "LICENSE", "backend/pyproject.toml", "scripts/merge_small.py", "docs/cto.py",
    "cli/src/spaider_cli/skills/spaider/SKILL.md",
    # They keep the tests away from real data.
    "backend/tests/_safety.py", "backend/tests/conftest.py", "cli/tests/conftest.py", "backend/tests/rig/small.py",
    "backend/tests/docker-compose.test.yml", "frontend/e2e/rig.ts",
])
def test_anything_else_waits_also_next_to_something_small(path):
    assert ask(path)
    assert ask("README.md", path)
    assert ask("cli/tests/test_mcp.py", path)
    assert ask("README.md", before=path, status="renamed")


def test_updates_may_unless_one_of_them_is_major():
    files = ["backend/pyproject.toml", "backend/uv.lock"]
    assert ask(*files, author=BOT, updates=("minor", "patch")) is None
    assert "major" in ask(*files, author=BOT, updates=("minor", "major"))
    assert ask(*files, author=BOT, updates=())
    assert ask(*files, "backend/app/main.py", author=BOT)
    assert ask(".github/workflows/ci.yml", author=BOT)
    assert "not by Dependabot" in ask(*files, author=BOT, by="MYCL94")


def test_who_and_when():
    assert ask("README.md", author="stranger")
    assert ask("README.md", fork=True)
    assert ask("README.md", draft=True)
    assert "takes a test away" in ask("cli/tests/test_mcp.py", status="removed")
    assert "ci-ok" in ask("README.md", checks=[])
    for wrong in ({"conclusion": "failure"}, {"conclusion": None}, {"app": {"id": 1}}):
        assert "ci-ok" in ask("README.md", checks=[{**PASSED[0], **wrong}])


def test_the_stop_switch(monkeypatch, capsys):
    monkeypatch.setenv("CREW_STOPPED", "true")
    monkeypatch.setattr(merge_small, "gh", lambda *_: pytest.fail("asked GitHub"))
    assert merge_small.main() == 0
    assert "Stopped" in capsys.readouterr().out
