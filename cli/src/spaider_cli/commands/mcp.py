"""``spaider mcp install`` — write SpAIder into MCP client configs.

Two things land for the chosen client:

1. The MCP server entry (URL + Authorization Bearer header).
2. The skill file — the agent-side usage protocol that converts "MCP server
   present" into "LLM reflexively reaches for SpAIder when context warrants".

The skill is the higher-leverage half: without it Claude Code sees the
``spaider.*`` tools as just-another-tool and rarely invokes them. The skill
file teaches the LLM when to call each tool, the feedback protocol, and the
failure-mode etiquette.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import typer
from rich.console import Console

from spaider_cli.lib import api as api_client
from spaider_cli.lib import client as http_client
from spaider_cli.lib import clients as clients_lib
from spaider_cli.lib import mcp as mcp_lib

app = typer.Typer(no_args_is_help=True)
console = Console()
err_console = Console(stderr=True)


DEFAULT_MCP_URL = "http://localhost:8000/api/v1/mcp"


@app.command("install")
def install(
    agent: str | None = typer.Option(
        None,
        "--agent",
        help=(
            "Agent name to use for the MCP credential. Looked up via the API; "
            "if not found, the command prompts to create it. "
            "Defaults to dev-$USER."
        ),
    ),
    api_key: str | None = typer.Option(
        None,
        "--api-key",
        help=(
            "Bearer token to embed in the MCP config. If omitted, the CLI "
            "rotates the agent's key (or creates the agent + new key) so a "
            "valid credential is always written. Pass an existing key to skip rotation."
        ),
    ),
    url: str = typer.Option(
        DEFAULT_MCP_URL,
        "--url",
        help="MCP server URL. Override if you run the standalone MCP host on :8001.",
    ),
    client: str = typer.Option(
        "claude-code",
        "--for",
        help="Which MCP client to install for: claude-code (default), opencode, or cursor.",
    ),
    scope: str = typer.Option(
        "user",
        "--scope",
        help=(
            "claude-code / opencode only. user = global config (default; same "
            "agent memory in every repo). project = THIS repo uses its own agent "
            "memory, overriding the global one. For claude-code the key is stored "
            "privately (Claude Code's local scope), never in a repo file."
        ),
    ),
    name: str = typer.Option(
        "spaider",
        "--name",
        help=(
            "claude-code only. Name of the MCP server entry. Use another name "
            "(e.g. spaider-uni) to keep several knowledge bases side by side."
        ),
    ),
    claude_cli: bool = typer.Option(
        True,
        "--claude-cli/--no-claude-cli",
        help=(
            "claude-code only. By default `claude mcp add-json` writes the entry "
            "(key on stdin, never on the command line) when the claude binary "
            "exists and this is not run inside a Claude Code session. "
            "--no-claude-cli always edits ~/.claude.json directly."
        ),
    ),
) -> None:
    """Install the SpAIder MCP server + skill into your AI coding tool's config.

    Idempotent: re-running upgrades the skill, refreshes the credential, and
    backs up any prior config. Non-destructive — other MCP servers in your
    config are preserved.
    """
    # Resolve the credential we'll embed.
    resolved_key: str
    resolved_agent: str
    if api_key:
        resolved_key = api_key
        resolved_agent = agent or "unspecified"
    else:
        resolved_agent = agent or _default_agent_name()
        try:
            resolved_key = _ensure_agent_key(resolved_agent)
        except api_client.SpaiderApiError as exc:
            err_console.print(
                f"[red]✗[/] could not resolve credentials for agent "
                f"'{resolved_agent}': {exc}"
            )
            err_console.print(
                "  Pass [bold]--api-key sk-...[/] to skip the API lookup, "
                "or start the SpAIder backend first (make dev)."
            )
            raise typer.Exit(code=1)

    # Dispatch via the target registry (see _TARGETS at the bottom).
    spec = _TARGETS.get(client)
    if spec is None:
        err_console.print(
            f"[red]✗[/] unsupported --for value '{client}'. "
            f"Supported: {', '.join(_TARGETS)}."
        )
        raise typer.Exit(code=2)
    if spec.scoped and scope not in ("user", "project"):
        err_console.print(
            f"[red]✗[/] unsupported --scope '{scope}'. Supported: user, project."
        )
        raise typer.Exit(code=2)

    try:
        report = spec.install(
            url=url, api_key=resolved_key, scope=scope, project_root=Path.cwd(),
            name=name, use_claude_cli=None if claude_cli else False,
        )
    except mcp_lib.MalformedConfigError as exc:
        err_console.print(f"[red]✗[/] {exc}")
        raise typer.Exit(code=1)
    spec.report(report=report, agent=resolved_agent, scope=scope)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@app.command("skill")
def skill(
    scope: str = typer.Option("user", "--scope", help="user (default) or project (this repo)."),
) -> None:
    """Refresh the Claude Code skill. Keys and MCP entries are not touched."""
    if scope not in ("user", "project"):
        err_console.print(f"[red]✗[/] unsupported --scope '{scope}'. Supported: user, project.")
        raise typer.Exit(code=2)
    paths = mcp_lib.claude_code_paths(scope=scope, project_root=Path.cwd())
    # An older flat skills/spaider.md is moved aside first (Claude Code never loaded it).
    mcp_lib.migrate_claude_code(scope=scope, project_root=Path.cwd(), servers=False)
    path = paths.skill_file
    path.parent.mkdir(parents=True, exist_ok=True)
    mcp_lib.backup_if_exists(path)
    mcp_lib.atomic_write_text(path, mcp_lib.read_packaged_skill())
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
    if scope not in ("user", "project"):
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


@app.command("add")
def add(
    client: str = typer.Argument(..., help=f"One of: {', '.join(clients_lib.SUPPORTED)}."),
    agent: str | None = typer.Option(None, "--agent", help="Knowledge base id."),
    url: str = typer.Option(DEFAULT_MCP_URL, "--url"),
) -> None:
    """Connect one client, with its own key that can be revoked separately."""
    if client not in clients_lib.SUPPORTED:
        console.print(f"[red]✗[/] Unknown client. Choose from: {', '.join(clients_lib.SUPPORTED)}")
        raise typer.Exit(code=1)
    kb = http_client.agent_or_exit(agent)
    account = http_client.request(
        "POST", f"/agents/{kb}/service-accounts", json={"name": f"mcp-{client}", "role": "contributor"}
    )
    path = clients_lib.install(client, url, account["api_key"])
    console.print(f"[green]✓[/] {client} connected ({path})")


def _default_agent_name() -> str:
    """Return ``dev-${USER}`` (falling back to ``dev-user`` on no $USER)."""
    import os
    user = os.environ.get("USER") or os.environ.get("USERNAME") or "user"
    return f"dev-{user}"


def _ensure_agent_key(name: str) -> str:
    """Find or create an agent named ``name`` and return a fresh API key.

    - If the agent exists: rotate its key (matches setup_mcp_dev_agent.sh).
    - If not: create it and return the just-issued key.
    """
    existing = api_client.find_agent_by_name(name)
    if existing is not None:
        return api_client.rotate_key(existing.id)
    created = api_client.create_agent(name)
    if not created.api_key:
        raise api_client.SpaiderApiError(
            "create_agent returned no api_key — backend may be misconfigured."
        )
    return created.api_key


def _print_migration(report: mcp_lib.MigrationReport, *, dry_run: bool = False) -> None:
    """Names and paths only. Entries carry bearer tokens and are never printed."""
    verb = "would move" if dry_run else "moved"
    source = report.source or Path("~/.claude/.mcp.json")
    if report.moved_servers:
        console.print(
            f"  {verb} MCP servers from {source} to ~/.claude.json: [bold]{', '.join(report.moved_servers)}[/]"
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
            "Rotate it: [bold]spaider agent rotate-key <agent>[/], then re-run [bold]spaider mcp install[/]."
        )


def _report_claude_code(
    *, report: mcp_lib.InstallReport, agent: str, scope: str = "user",
) -> None:
    console.print()
    console.print("[bold green]✓[/] SpAIder MCP installed for Claude Code")
    console.print(f"  agent     : [bold]{agent}[/]")
    console.print(f"  scope     : [bold]{scope}[/]" + (
        "  [dim](this repo only)[/]" if scope == "project" else "  [dim](global)[/]"
    ))
    how = {"claude-cli": "  [dim](written by `claude mcp add`)[/]", "file": "  [dim](edited directly)[/]"}
    console.print(f"  config    : {report.config_path}" + how.get(report.config_method or "", ""))
    if report.config_backup:
        console.print(f"  backup of : [dim]{report.config_backup}[/]")
    if report.skill_path:
        console.print(f"  skill     : {report.skill_path}")
    if report.skill_backup:
        console.print(f"  backup of : [dim]{report.skill_backup}[/]")
    if report.migration is not None:
        _print_migration(report.migration)
    if scope == "project":
        console.print(
            "  [dim]The key is in Claude Code's private local scope for this repo, "
            "not in a repo file, so it can't be committed.[/]"
        )
    console.print()
    console.print(
        "[yellow]Restart Claude Code[/] so it picks up the new MCP server "
        "and skill file."
    )


def _report_cursor(*, report: mcp_lib.InstallReport, agent: str, scope: str = "user") -> None:
    console.print()
    console.print("[bold green]✓[/] SpAIder rules installed for Cursor")
    console.print(f"  agent     : [bold]{agent}[/]")
    console.print(f"  rules     : {report.config_path}")
    if report.config_backup:
        console.print(f"  backup of : [dim]{report.config_backup}[/]")
    console.print()
    console.print(
        "[yellow]Reload the Cursor window[/] so it picks up the updated .cursorrules."
    )


def _report_opencode(
    *, report: mcp_lib.InstallReport, agent: str, scope: str = "user",
) -> None:
    console.print()
    console.print("[bold green]✓[/] SpAIder MCP installed for OpenCode")
    console.print(f"  agent     : [bold]{agent}[/]")
    console.print(f"  scope     : [bold]{scope}[/]" + (
        "  [dim](this repo only)[/]" if scope == "project" else "  [dim](global)[/]"
    ))
    console.print(f"  config    : {report.config_path}")
    if report.config_backup:
        console.print(f"  backup of : [dim]{report.config_backup}[/]")
    if report.skill_path:
        console.print(f"  guidance  : {report.skill_path}  [dim](AGENTS.md)[/]")
    if report.skill_backup:
        console.print(f"  backup of : [dim]{report.skill_backup}[/]")
    if scope == "project":
        console.print()
        console.print(
            "[yellow]![/] [bold]opencode.json[/] holds a secret Bearer token; add it "
            "to this repo's [bold].gitignore[/] so it is never committed."
        )
    console.print()
    console.print(
        "[yellow]Restart OpenCode[/] so it picks up the new MCP server. "
        "Tip: OpenCode runs on local models too. Point it at an Ollama model "
        "for a fully self-hosted, no-API-key setup."
    )


# ---------------------------------------------------------------------------
# Target registry. Adding an MCP client is one entry here; `scoped` controls
# whether `--scope user|project` applies; `install` adapts the common kwargs to
# the target's installer; `report` prints the result.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _TargetSpec:
    scoped: bool
    install: Callable[..., mcp_lib.InstallReport]
    report: Callable[..., None]


_TARGETS: dict[str, _TargetSpec] = {
    "claude-code": _TargetSpec(
        scoped=True,
        install=lambda *, url, api_key, scope, project_root, name, use_claude_cli: mcp_lib.install_for_claude_code(
            url=url, api_key=api_key, scope=scope, project_root=project_root,
            server_name=name, use_claude_cli=use_claude_cli,
        ),
        report=_report_claude_code,
    ),
    "opencode": _TargetSpec(
        scoped=True,
        install=lambda *, url, api_key, scope, project_root, name, use_claude_cli: mcp_lib.install_for_opencode(
            url=url, api_key=api_key, scope=scope, project_root=project_root,
        ),
        report=_report_opencode,
    ),
    "cursor": _TargetSpec(
        scoped=False,
        install=lambda *, url, api_key, scope, project_root, name, use_claude_cli: mcp_lib.install_for_cursor(
            project_root=project_root, url=url, api_key=api_key,
        ),
        report=_report_cursor,
    ),
}
