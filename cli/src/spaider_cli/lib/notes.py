"""The notes somebody already has: the files that coding agents read, taken apart into single statements.

Nothing here judges what is still true. That is for the person who approves them.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path

# What the tools read in a project.
_IN_PROJECT = (
    "CLAUDE.md", ".claude/CLAUDE.md", "AGENTS.md", ".cursorrules", ".cursor/rules/*.mdc",
    ".github/copilot-instructions.md",
)
_MIN_CHARS = 25
_MAX_WHOLE = 1500
_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_BULLET = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
_FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass(frozen=True)
class Note:
    text: str
    source: str


def find(project: Path) -> list[Path]:
    """The notes of this project, and what Claude Code has written down about it."""
    found = [path for pattern in _IN_PROJECT for path in sorted(project.glob(pattern)) if path.is_file()]
    # Often one is a link to the other.
    unique = list({path.resolve(): path for path in reversed(found)}.values())[::-1]
    return [*unique, *_of_claude_code(project)]


def _of_claude_code(project: Path) -> list[Path]:
    folder = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(project.resolve())) / "memory"
    # MEMORY.md only lists the others.
    return [path for path in sorted(folder.glob("*.md")) if path.name != "MEMORY.md"]


def _changed(path: Path) -> str:
    """When the file last changed. A clone gives every file the date of today, so Git is asked first."""
    try:
        said = subprocess.run(
            ["git", "log", "-1", "--format=%cs", "--", path.name],
            cwd=path.parent, capture_output=True, text=True, check=False,
        ).stdout.strip()
    except OSError:
        said = ""
    return said or date.fromtimestamp(path.stat().st_mtime).isoformat()


def _pieces(text: str) -> list[str]:
    """One per bullet and per paragraph, each under the headings it stood below."""
    pieces: list[str] = []
    headings: list[tuple[int, str]] = []
    block: list[str] = []
    fence = False
    announced = ""

    def close() -> None:
        nonlocal announced
        body = "\n".join(block).strip()
        block.clear()
        words = _BULLET.sub("", body)
        if _FENCE.match(words) and announced:
            words = f"{announced}\n{words}"
        # A line that only announces says nothing without what follows, and a command nothing without a word on it.
        announced = words if words.endswith(":") and "\n" not in words else ""
        if len(words) < _MIN_CHARS or _FENCE.match(words) or announced:
            return
        above = " / ".join(title for _, title in headings)
        pieces.append(f"{above}: {words}" if above else words)

    for line in text.splitlines():
        if _FENCE.match(line):
            if not fence and block and block[-1] == "" and not line[0].isspace():
                close()
            fence = not fence
            block.append(line)
        elif fence:
            block.append(line)
        elif heading := _HEADING.match(line):
            close()
            level = len(heading[1])
            headings[:] = [*(item for item in headings if item[0] < level), (level, heading[2])]
        elif not line.strip():
            # What is indented below a bullet still belongs to it.
            block.append("") if block and _BULLET.match(block[0]) else close()
        elif _BULLET.match(line) or (block and _BULLET.match(block[0]) and block[-1] == "" and not line[0].isspace()):
            close()
            block.append(line)
        else:
            block.append(line)
    close()
    return pieces


def read(path: Path, project: Path) -> list[Note]:
    text = path.read_text(encoding="utf-8", errors="replace")
    front = _FRONT.match(text)
    body = text[front.end():] if front else text
    name = path.relative_to(project) if path.is_relative_to(project) else path.name
    source = f"{name} ({_changed(path)})"
    if path.parent.name == "memory" and front:
        # Claude Code means to keep one fact per file, with what it is about in the description. Some files grow.
        about = re.search(r"^description:\s*(.+)$", front[1], re.M)
        whole = "\n\n".join(part for part in (about[1].strip("\"' ") if about else "", body.strip()) if part)
        if len(whole) <= _MAX_WHOLE:
            return [Note(whole, source)] if len(whole) >= _MIN_CHARS else []
        title = re.search(r"^name:\s*(.+)$", front[1], re.M)
        body = f"# {title[1].strip() if title else path.stem}\n\n{body}"
    return [Note(piece, source) for piece in dict.fromkeys(_pieces(body))]
