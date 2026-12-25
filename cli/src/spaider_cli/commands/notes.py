"""Bring the notes you already have."""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.prompt import Prompt

from spaider_cli.lib import client
from spaider_cli.lib import notes as notes_lib

console = Console()
_AT_ONCE = 50
_AGENT = typer.Option(None, "--agent", "-a", help="Knowledge base id. Defaults to the logged-in one.")


def _chosen(answer: str, files: int) -> list[int]:
    answer = answer.strip().lower()
    if answer in ("all", "none"):
        return list(range(1, files + 1)) if answer == "all" else []
    chosen: set[int] = set()
    for part in answer.replace(",", " ").split():
        first, _, last = part.partition("-")
        if not first.isdigit() or not (last or first).isdigit() or not 1 <= int(first) <= int(last or first) <= files:
            console.print(f"[red]✗[/] {escape(part)} is not one of the files. Nothing was sent.")
            raise typer.Exit(code=1)
        chosen.update(range(int(first), int(last or first) + 1))
    return sorted(chosen)


def import_notes(
    files: Optional[list[Path]] = typer.Argument(
        None, exists=True, dir_okay=False, help="Take these files. Without any, it looks for the notes of this project."
    ),
    agent: Optional[str] = _AGENT,
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask."),
    show: bool = typer.Option(False, "--show", help="Only print the statements. Nothing is sent."),
) -> None:
    """Propose what is in CLAUDE.md, AGENTS.md, Cursor's rules and Claude Code's notes. You approve each statement."""
    project = Path.cwd()
    paths = files or notes_lib.find(project)
    found = {path: notes_lib.read(path, project) for path in paths}
    statements = [note for notes in found.values() for note in notes]
    if not statements:
        console.print("No notes found here. Name the files: [bold]spaider import-notes NOTES.md[/]")
        return
    if show:
        for note in statements:
            console.print(f"[dim]{escape(note.source)}[/]\n{escape(note.text)}\n", highlight=False)
        return
    numbered = [notes for notes in found.values() if notes]
    for number, notes in enumerate(numbered, 1):
        console.print(f"  {number:>3}  {escape(notes[0].source)}: {len(notes)}", highlight=False)
    kb = client.agent_or_exit(agent)
    if not yes:
        if not sys.stdin.isatty():
            console.print("[red]✗[/] Nothing was sent. Add --yes to go on without a question.")
            raise typer.Exit(code=1)
        console.print(f"\n{len(statements)} statements. You approve each one, so leave out what is old.")
        chosen = _chosen(Prompt.ask("Which files? all, none, or numbers like 1 3-5", default="all"), len(numbered))
        statements = [note for number in chosen for note in numbered[number - 1]]
        if not statements:
            console.print("Nothing was sent.")
            return

    count: Counter[str] = Counter()
    refused: list[tuple[str, str]] = []
    for start in range(0, len(statements), _AT_ONCE):
        part = statements[start:start + _AT_ONCE]
        body = {"agent_id": kb, "statements": [{"text": note.text, "source": note.source} for note in part]}
        for note, answer in zip(part, client.request("POST", "/reviews", json=body)["statements"]):
            count[answer["status"]] += 1
            if answer["status"] == "refused":
                refused.append((note.source, answer["reason"]))
    console.print(f"[green]✓[/] {count['waiting']} waiting for your approval.")
    if count["known"]:
        console.print(f"  {count['known']} were proposed before and are not asked again.")
    for (source, reason), times in Counter(refused).items():
        console.print(f"[yellow]![/] {times} refused from {escape(source)}: {escape(reason)}")
    if count["waiting"]:
        console.print("Decide in the Studio ([bold]spaider studio[/]), or with [bold]spaider review list[/]")
