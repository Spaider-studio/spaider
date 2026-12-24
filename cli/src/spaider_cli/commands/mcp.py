"""``spaider mcp install`` and ``spaider mcp add``: connect SpAIder to the MCP clients on this machine.

Both are thin entry points over one registry (``lib/clients.py``), so every client is connected the same
way. Each client gets its own service-account key (``lib/clientkeys.py``), so connecting a second client
never breaks the first. A literal key goes only into a private file in your home folder. A file inside a
repository gets a reference, never the key.

``install`` also puts the skill in place: the agent-side usage protocol that turns "MCP server present"
into "the model reaches for SpAIder when it matters".
"""
from __future__ import annotations

import os
from pathlib import Path

import typer
from rich.console import Console

from spaider_cli.lib import api as api_client
from spaider_cli.lib import client as http_client
from spaider_cli.lib import clientkeys
from spaider_cli.lib import clients as clients_lib
from spaider_cli.lib import mcp as mcp_lib
from spaider_cli.lib import skills as skills_lib

app = typer.Typer(no_args_is_help=True)
console = Console()
err_console = Console(stderr=True)


DEFAULT_MCP_URL = "http://localhost:8000/api/v1/mcp"
_SCOPES = ("user", "project")


def _check(clients: list[str], scope: str, *, unknown_code: int = 2) -> None:
    unknown = [name for name in clients if name not in clients_lib.SUPPORTED]
    if unknown:
        err_console.print(
            f"[red]✗[/] unsupported client '{unknown[0]}'. Supported: {', '.join(clients_lib.SUPPORTED)}."
        )
        raise typer.Exit(code=unknown_code)
    if scope not in _SCOPES:
        err_console.print(f"[red]✗[/] unsupported --scope '{scope}'. Supported: user, project.")
        raise typer.Exit(code=2)


def _default_agent_name() -> str:
    """Return ``dev-${USER}`` (falling back to ``dev-user`` on no $USER)."""
    user = os.environ.get("USER") or os.environ.get("USERNAME") or "user"
    return f"dev-{user}"


def _agent_id(name: str) -> str:
    """The id of the agent called ``name``; it is created if it does not exist. Its own key is not touched."""
    existing = api_client.find_agent_by_name(name)
    if existing is not None:
        return existing.id
    return api_client.create_agent(name).id


def _ensure_agent_key(name: str) -> str:
    """Find or create an agent named ``name`` and return a fresh key of the agent itself (it rotates)."""
    existing = api_client.find_agent_by_name(name)
    if existing is not None:
        return api_client.rotate_key(existing.id)
    created = api_client.create_agent(name)
    if not created.api_key:
        raise api_client.SpaiderApiError("create_agent returned no api_key: the backend may be misconfigured.")
    return created.api_key


@app.command("install")
def install(
    clients: list[str] = typer.Option(
        None,
        "--for",
        help=(
            "MCP client to connect, repeatable: "
            + ", ".join(clients_lib.SUPPORTED)
            + ". Default: claude-code."
        ),
    ),
    agent: str | None = typer.Option(
        None,
        "--agent",
        help="Agent (knowledge base) name. Found by name, created if missing. Defaults to dev-$USER.",
    ),
    api_key: str | None = typer.Option(
        None,
        "--api-key",
        help=(
            "Use this key for every client instead of a per-client service account. "
            "The default is one service account per client, reused on later runs."
        ),
    ),
    url: str = typer.Option(DEFAULT_MCP_URL, "--url", help="MCP server URL. Override for a standalone MCP host."),
    scope: str = typer.Option(
        "user",
        "--scope",
        help=(
            "user = global config (default; one literal key in a private file in your home folder). "
            "project = THIS repo only: files inside the repo get a reference, never the key, "
            "and the key waits in ~/.spaider/env/."
        ),
    ),
    name: str = typer.Option(
        "spaider",
        "--name",
        help="claude-code only. Name of the MCP server entry. Use another (e.g. spaider-uni) to keep several.",
    ),
    claude_cli: bool = typer.Option(
        True,
        "--claude-cli/--no-claude-cli",
        help=(
            "claude-code only. `claude mcp add-json` writes the entry (key on stdin, never on the command "
            "line) when the claude binary exists and this is not run inside a Claude Code session. "
            "--no-claude-cli always edits ~/.claude.json directly."
        ),
    ),
    rotate_key: bool = typer.Option(False, "--rotate-key", help="Replace each client's key with a new one."),
    rotate_agent_key: bool = typer.Option(
        False,
        "--rotate-agent-key",
        help="Use the agent's own key, rotating it. This breaks every other place that holds the old one.",
    ),
) -> None:
    """Connect SpAIder to one or more MCP clients and put the skill in place.

    Idempotent: re-running reuses each client's key, refreshes the skill and backs up any file it changes.
    Other servers and settings in a client's config are preserved. A file with comments is never rewritten:
    the exact snippet is printed instead.
    """
    chosen = clients or ["claude-code"]
    _check(chosen, scope)
    agent_name = agent or _default_agent_name()
    try:
        if api_key:
            keys = {c: api_key for c in chosen}
            how = {c: "given" for c in chosen}
        elif rotate_agent_key:
            shared = _ensure_agent_key(agent_name)
            keys = {c: shared for c in chosen}
            how = {c: "agent key rotated" for c in chosen}
        else:
            kb = _agent_id(agent_name)
            pairs = {c: clientkeys.key_for(kb, c, rotate=rotate_key) for c in chosen}
            keys = {c: key for c, (key, _) in pairs.items()}
            how = {c: why for c, (_, why) in pairs.items()}
    except api_client.SpaiderApiError as exc:
        err_console.print(f"[red]✗[/] could not resolve credentials for agent '{agent_name}': {exc}")
        err_console.print("  Pass [bold]--api-key sk-...[/] to skip the API lookup, or start the backend first.")
        raise typer.Exit(code=1)
    _connect(chosen, keys, how, url, scope, name, claude_cli, agent_name, with_skill=True)


@app.command("add")
def add(
    client: str = typer.Argument(..., help=f"One of: {', '.join(clients_lib.SUPPORTED)}."),
    agent: str | None = typer.Option(None, "--agent", help="Knowledge base id."),
    url: str = typer.Option(DEFAULT_MCP_URL, "--url"),
    scope: str = typer.Option("user", "--scope", help="user (default) or project (no key in the repo)."),
    rotate_key: bool = typer.Option(False, "--rotate-key", help="Replace this client's key with a new one."),
) -> None:
    """Connect one client, with its own key that can be revoked separately. No skill is written."""
    _check([client], scope, unknown_code=1)
    kb = http_client.agent_or_exit(agent)
    key, why = clientkeys.key_for(kb, client, rotate=rotate_key)
    _connect([client], {client: key}, {client: why}, url, scope, "spaider", True, kb, with_skill=False)


def _connect(
    chosen: list[str],
    keys: dict[str, str],
    how: dict[str, str],
    url: str,
    scope: str,
    server_name: str,
    claude_cli: bool,
    agent: str,
    *,
    with_skill: bool,
) -> None:
    here = Path.cwd()
    results = []
    try:
        for client in chosen:
            results.append(
                clients_lib.install(
                    client, url, keys[client], scope=scope, cwd=here,
                    use_claude_cli=None if claude_cli else False, server_name=server_name,
                )
            )
        skill_report = None
        if with_skill:
            if "claude-code" in chosen:  # a flat skills/spaider.md moves to SKILL.md first
                mcp_lib.migrate_claude_code(scope=scope, project_root=here, servers=False)
            skill_report = skills_lib.install(
                chosen, scope, home=Path.home(), root=mcp_lib.project_roots(here)[0], cwd=here
            )
    except (mcp_lib.MalformedConfigError, OSError) as exc:
        err_console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(code=1)
    for result in results:
        _print_result(result, agent, how[result.client], scope)
    if skill_report is not None:
        _print_skills(skill_report)
    console.print()
    console.print("[yellow]Restart the client(s)[/] so they pick up the new server and skill.")


def _print_skills(report: skills_lib.SkillReport) -> None:
    for path in report.written:
        console.print(f"  skill     : {path}")
        if mcp_lib.is_untracked(path):
            console.print(
                f"  [yellow]![/] git shows [bold]{path.name}[/] as a new file in this repository. It holds no key. "
                "Commit it if everyone who works here should have the skill, or add it to .gitignore."
            )
    for path in report.guidance_removed:
        console.print(f"  moved the old SpAIder guidance out of [bold]{path}[/] (the skill replaces it)")
    for backup in report.backups:
        console.print(f"  backup of : [dim]{backup}[/]")
    for path in report.rotate:
        console.print(
            f"[red]![/] {path.name} held the key and is or was tracked by git, so it may be in this repo's "
            "history. Rotate it with [bold]spaider mcp install --rotate-key[/]."
        )
    for note in report.notes:
        console.print(f"  [yellow]![/] {note}")


def _print_result(result: clients_lib.Result, agent: str, how: str, scope: str) -> None:
    """Names, paths and instructions only. A key is never printed."""
    console.print()
    if result.method == "manual":
        console.print(f"[yellow]![/] [bold]{result.label}[/]: set up by hand")
        console.print(result.manual or "")
    else:
        console.print(f"[bold green]✓[/] SpAIder connected to [bold]{result.label}[/]")
        via = {"claude-cli": "  [dim](written by `claude mcp add-json`)[/]", "file": ""}.get(result.method, "")
        console.print(f"  config    : {result.config_path}{via}")
    console.print(f"  agent     : [bold]{agent}[/]  [dim](key: {how})[/]")
    console.print(f"  scope     : [bold]{scope}[/]" + ("  [dim](this repo only)[/]" if scope == "project" else ""))
    if result.backup:
        console.print(f"  backup of : [dim]{result.backup}[/]")
    if result.client == "claude-code" and scope == "project" and result.method != "manual":
        console.print(
            "  [dim]The key is in Claude Code's private local scope for this repo, not in a repo file, "
            "so it can't be committed.[/]"
        )
    if result.env_file:
        console.print(f"  key       : kept private in [bold]{result.env_file}[/] (mode 0600, outside any repo)")
    if result.reference == "env":
        console.print(
            f"  [dim]The repo file only refers to ${clients_lib.ENV_VAR}. Run `source {result.env_file}` in the "
            "shell you start the client from. A client started from a launcher may not see your shell "
            "environment.[/]"
        )
    elif result.reference == "prompt":
        console.print(f"  [dim]{result.label} asks for the key once and stores it. Paste it from {result.env_file}.[/]")
    if result.migration is not None:
        _print_migration(result.migration)


@app.command("skill")
def skill(
    scope: str = typer.Option("user", "--scope", help="user (default) or project (this repo)."),
) -> None:
    """Refresh the SpAIder skill wherever it is installed. Keys and MCP entries are not touched."""
    if scope not in _SCOPES:
        err_console.print(f"[red]✗[/] unsupported --scope '{scope}'. Supported: user, project.")
        raise typer.Exit(code=2)
    here = Path.cwd()
    # An older flat skills/spaider.md is moved aside first (Claude Code never loaded it).
    mcp_lib.migrate_claude_code(scope=scope, project_root=here, servers=False)
    report = skills_lib.refresh(scope, home=Path.home(), root=mcp_lib.project_roots(here)[0])
    for path in report.written:
        console.print(f"[green]✓[/] {path}")


@app.command("migrate")
def migrate(
    scope: str = typer.Option("user", "--scope", help="user (default) or project (this repo)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would move and change nothing."),
) -> None:
    """Move what older versions wrote where Claude Code never looked.

    MCP servers in ~/.claude/.mcp.json go to ~/.claude.json, and the flat
    skills/spaider.md becomes skills/spaider/SKILL.md. With --scope project,
    SpAIder's entries in this repo's .mcp.json (a key in a file meant to be
    committed) move to Claude Code's private local scope. Keys are kept as they
    are and are not rotated or printed. Every changed file is backed up first.
    """
    if scope not in _SCOPES:
        err_console.print(f"[red]✗[/] unsupported --scope '{scope}'. Supported: user, project.")
        raise typer.Exit(code=2)
    try:
        report = mcp_lib.migrate_claude_code(scope=scope, project_root=Path.cwd(), dry_run=dry_run)
    except mcp_lib.MalformedConfigError as exc:
        err_console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(code=1)
    _print_migration(report, dry_run=dry_run)
    if not report.changed and not report.conflicts:
        console.print("[green]✓[/] nothing to migrate")


def _print_migration(report: mcp_lib.MigrationReport, *, dry_run: bool = False) -> None:
    """Names and paths only. Entries carry bearer tokens and are never printed."""
    verb = "would move" if dry_run else "moved"
    source = report.source or Path("~/.claude/.mcp.json")
    if report.moved_servers:
        console.print(
            f"  {verb} MCP servers from {source} to ~/.claude.json: [bold]{', '.join(report.moved_servers)}[/]"
        )
    if report.repaired:
        label = "would add" if dry_run else "added"
        console.print(
            f"  {label} the missing `type: http` (Claude Code skips an entry without it) to: "
            f"[bold]{', '.join(report.repaired)}[/]"
        )
    if report.skill_moved:
        console.print(f"  {verb} the skill to skills/spaider/SKILL.md")
    if report.conflicts:
        console.print(
            f"[yellow]![/] left in {source} because ~/.claude.json already has a different entry "
            f"of that name: [bold]{', '.join(report.conflicts)}[/]"
        )
    for backup in report.backups:
        console.print(f"  backup of : [dim]{backup}[/]")
    if report.secret_in_git:
        console.print(
            f"[red]![/] {source.name} is or was tracked by git, so the key may be in this repo's history. "
            "Rotate it with [bold]spaider mcp install --rotate-key[/]."
        )
