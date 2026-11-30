"""Where the SpAIder skill goes, for every client that loads Agent Skills.

The skill is the open-standard ``spaider/SKILL.md`` (agentskills.io): only ``name`` and ``description`` in
the frontmatter. Clients read different folders, and several read more than one (opencode reads
``~/.config/opencode/skills``, ``~/.claude/skills`` and ``~/.agents/skills``). A skill that sits in two
folders one client reads is listed twice and costs tokens every session, so the skill is written to the
smallest set of folders that still reaches every selected client, and where that cannot be avoided the
result says which client may see it twice.

Older versions put the same guidance into rules files instead: a marked block in ``AGENTS.md`` (opencode)
and a block in ``.cursorrules`` (Cursor, which also carried the bearer token in a repo file). Once the
client has the skill, that block is removed and everything else in the file is left alone.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path

from spaider_cli.lib import clients as clients_lib
from spaider_cli.lib import mcp as mcp_lib

NAME = "spaider"
BLOCK_START = "<!-- spaider:start (managed by `spaider mcp install`) -->"
BLOCK_END = "<!-- spaider:end -->"
CURSOR_BANNER = "# ── SpAIder MCP"  # the first line of the block older versions appended to .cursorrules
SHARED = ".agents/skills"  # the folder the open standard shares between clients


@dataclass
class SkillReport:
    """What happened. Paths and names only."""

    written: list[Path] = field(default_factory=list)
    backups: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    guidance_removed: list[Path] = field(default_factory=list)
    rotate: list[Path] = field(default_factory=list)  # removed files that held a key and are, or were, in git


def reads(client: str, scope: str) -> tuple[str, ...]:
    spec = clients_lib.REGISTRY[client]
    return spec.skill_user if scope == "user" else spec.skill_project


def choose_folders(selected: list[str], scope: str) -> list[str]:
    """The fewest folders that reach every selected client, then the fewest clients that see two copies,
    then the shared ``.agents/skills``."""
    capable = [c for c in selected if reads(c, scope)]
    candidates = sorted({folder for c in capable for folder in reads(c, scope)})
    for size in range(1, len(candidates) + 1):
        best: tuple[tuple[int, int, tuple[str, ...]], tuple[str, ...]] | None = None
        for combo in itertools.combinations(candidates, size):
            if not all(set(reads(c, scope)) & set(combo) for c in capable):
                continue
            doubled = sum(max(0, len(set(reads(c, scope)) & set(combo)) - 1) for c in capable)
            key = (doubled, 0 if SHARED in combo else 1, combo)
            if best is None or key < best[0]:
                best = (key, combo)
        if best is not None:
            return list(best[1])
    return []


def _base(scope: str, home: Path, root: Path) -> Path:
    return home if scope == "user" else root


def skill_path(base: Path, folder: str) -> Path:
    return base / folder / NAME / "SKILL.md"


def install(selected: list[str], scope: str, *, home: Path, root: Path, cwd: Path | None = None) -> SkillReport:
    """Write the skill for ``selected`` clients and remove the guidance older versions wrote for them."""
    report = SkillReport()
    base = _base(scope, home, root)
    folders = choose_folders(selected, scope)
    text = mcp_lib.read_packaged_skill()
    for folder in folders:
        path = skill_path(base, folder)
        backup = mcp_lib.backup_if_exists(path)
        if backup:
            report.backups.append(backup)
        mcp_lib.atomic_write_text(path, text)
        report.written.append(path)
    without = [clients_lib.REGISTRY[c].label for c in selected if not reads(c, scope)]
    if without:
        report.notes.append(
            f"{', '.join(without)}: no skills folder is confirmed in its documentation, so no skill is installed. "
            "The MCP server's own instructions carry the core rules."
        )
    for client in selected:
        copies = [f for f in reads(client, scope) if skill_path(base, f).exists()]
        if len(copies) > 1:
            where = ", ".join(str(skill_path(base, f).parent) for f in copies)
            report.notes.append(
                f"{clients_lib.REGISTRY[client].label} reads more than one of these and may list the skill "
                f"twice: {where}. Remove the copy you do not need."
            )
    _migrate_guidance(selected, scope, report, home=home, root=root, cwd=cwd or root)
    return report


def refresh(scope: str, *, home: Path, root: Path) -> SkillReport:
    """Rewrite every copy of the skill that exists in a known folder; with none, install it for Claude Code."""
    base = _base(scope, home, root)
    known = sorted({f for client in clients_lib.REGISTRY for f in reads(client, scope)})
    existing = [f for f in known if skill_path(base, f).exists()]
    if not existing:
        return install(["claude-code"], scope, home=home, root=root)
    report = SkillReport()
    text = mcp_lib.read_packaged_skill()
    for folder in existing:
        path = skill_path(base, folder)
        backup = mcp_lib.backup_if_exists(path)
        if backup:
            report.backups.append(backup)
        mcp_lib.atomic_write_text(path, text)
        report.written.append(path)
    return report


# ---------------------------------------------------------------------------
# Older guidance in rules files
# ---------------------------------------------------------------------------


def _remove_marked_block(path: Path) -> tuple[bool, Path | None]:
    """Remove SpAIder's marked block from ``AGENTS.md``. Everything else in the file stays."""
    if not path.is_file():
        return False, None
    text = path.read_text(encoding="utf-8")
    if BLOCK_START not in text or BLOCK_END not in text:
        return False, None
    backup = mcp_lib.backup_if_exists(path)
    before = text.split(BLOCK_START, 1)[0].rstrip()
    after = text.split(BLOCK_END, 1)[1].lstrip("\n")
    kept = before + ("\n\n" if before and after.strip() else "") + after
    if kept.strip():
        mcp_lib.atomic_write_text(path, kept.rstrip("\n") + "\n")
    else:
        path.unlink()
    return True, backup


def _remove_cursor_block(path: Path, home: Path) -> tuple[bool, Path | None]:
    """Remove the block older versions appended to ``.cursorrules``. It carried the bearer token, so its
    backup goes outside the repo. Only a block that still looks like what was written is removed."""
    if not path.is_file():
        return False, None
    text = path.read_text(encoding="utf-8")
    start = text.find(CURSOR_BANNER)
    if start == -1:
        return False, None
    body = text[start:].split("\n\n", 1)
    if len(body) < 2 or not body[1].lstrip().startswith("---\nname: spaider"):
        return False, None  # edited by hand: left alone
    backup = mcp_lib.backup_if_exists(path, home / ".spaider" / "backups")
    kept = text[:start].rstrip()
    if kept:
        mcp_lib.atomic_write_text(path, kept + "\n")
    else:
        path.unlink()
    return True, backup


def _migrate_guidance(
    selected: list[str], scope: str, report: SkillReport, *, home: Path, root: Path, cwd: Path
) -> None:
    for client in selected:
        guidance = clients_lib.REGISTRY[client].guidance
        if guidance == "agents-md":
            paths = [home / ".config/opencode/AGENTS.md"]
            if scope != "user":
                paths = [root / "AGENTS.md", cwd / "AGENTS.md"]
            for path in dict.fromkeys(paths):
                removed, backup = _remove_marked_block(path)
                if removed:
                    report.guidance_removed.append(path)
                    if backup:
                        report.backups.append(backup)
        elif guidance == "cursorrules":
            for path in dict.fromkeys([root / ".cursorrules", cwd / ".cursorrules"]):
                tracked = path.is_file() and mcp_lib._in_git(path)
                removed, backup = _remove_cursor_block(path, home)
                if removed:
                    report.guidance_removed.append(path)
                    if backup:
                        report.backups.append(backup)
                    if tracked:
                        report.rotate.append(path)
