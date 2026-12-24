"""Stack lifecycle and login."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markup import escape

from spaider_cli.lib import autostart, client, config, logins, native, stack

console = Console()
_PROFILE = typer.Option("lite", "--profile", help="lite (Neo4j and API) or full.")
_DIRECTORY = typer.Option(None, "--dir", help="Directory holding docker-compose.yml.")


def start_native(directory: Optional[Path], *, as_installed: bool = False) -> None:
    """Start without Docker, or explain why not and exit."""
    try:
        if as_installed:
            native.start_as_installed(lambda line: console.print(f"  {escape(line)}"))
        else:
            native.start(native.find_checkout(directory), lambda line: console.print(f"  {escape(line)}"))
    except native.NativeError as exc:
        console.print("[red]✗[/]", escape(str(exc)))
        raise typer.Exit(code=1)


def pick_login() -> None:
    """With and without Docker there are different keys for the same address."""
    key = config.api_key()
    if key and not client.accepts(key) and logins.switch(config.api_base()):
        console.print("[yellow]![/] Switched to the key of this SpAIder. Your editor may still use the other one:")
        console.print("  [bold]spaider mcp install[/]")


def _set_login_start(wanted: bool) -> None:
    try:
        if wanted:
            autostart.enable()
            console.print("[green]✓[/] Starts at every login from now on. Undo it with --no-at-login.")
        elif autostart.disable():
            console.print("[green]✓[/] No longer starts at login.")
        else:
            console.print("[green]✓[/] It did not start at login.")
    except (native.NativeError, OSError) as exc:
        console.print("[red]✗[/]", escape(str(exc)))
        raise typer.Exit(code=1)


def _native_is_meant(directory: Optional[Path]) -> bool:
    """Whether a command without ``--native`` is about the one without Docker, even if it is stopped."""
    return native.running() or (
        directory is None and native.installed() and not client.healthy(config.DEFAULT_API_BASE)
    )


def up(
    profile: str = _PROFILE,
    directory: Optional[Path] = _DIRECTORY,
    without_docker: bool = typer.Option(
        False, "--native", help="Run Neo4j and the API directly, without Docker. Linux and macOS."
    ),
    at_login: Optional[bool] = typer.Option(
        None, "--at-login/--no-at-login", help="With --native: start now and at every login, or no longer at login."
    ),
    as_installed: bool = typer.Option(False, "--as-installed", hidden=True, help="What a login runs: no update."),
) -> None:
    """Start the stack."""
    if at_login is not None and not without_docker:
        console.print("[red]✗[/] --at-login goes with --native. Docker starts its containers again by itself.")
        raise typer.Exit(code=1)
    if at_login is False:
        # Whether it runs now has nothing to do with it, and it may be the reason to end this.
        _set_login_start(False)
        return
    if without_docker:
        start_native(directory, as_installed=as_installed)
        console.print(f"[green]✓[/] Stack up, without Docker, from {native.home()}")
        pick_login()
        if at_login:
            _set_login_start(True)
        if config.api_key():
            console.print("Open the Studio with [bold]spaider studio[/]")
        else:
            console.print("First time? [bold]spaider init --native[/] sets the model, the owner and your editor.")
        return
    root = stack.locate(directory)
    result = stack.compose(root, "up", "-d", "--wait", profile=profile)
    if result.returncode:
        raise typer.Exit(code=result.returncode)
    console.print(f"[green]✓[/] Stack up ({profile}) from {root}")
    stack.remember(root)
    pick_login()
    console.print("Open the Studio with [bold]spaider studio[/]")


def down(
    profile: str = _PROFILE,
    directory: Optional[Path] = _DIRECTORY,
    only_native: bool = typer.Option(False, "--native", help="Only the one without Docker."),
) -> None:
    """Stop the stack. Data is kept."""
    if native.running():
        try:
            native.stop(lambda line: console.print(f"  {escape(line)}"))
        except native.NativeError as exc:
            console.print("[red]✗[/]", escape(str(exc)))
            raise typer.Exit(code=1)
        console.print(f"[green]✓[/] Stopped. Your data stays in {native.home()}")
        return
    if only_native or _native_is_meant(directory):
        console.print("[green]✓[/] Already stopped. For a stack in Docker, name its directory with --dir.")
        return
    result = stack.compose(stack.locate(directory), "down", profile=profile)
    raise typer.Exit(code=result.returncode)


def status() -> None:
    """Show whether the API answers and who you are logged in as."""
    base = config.api_base()
    if not client.healthy():
        console.print(f"[red]✗[/] No API at {base}")
        if native.installed():
            console.print("Start it with [bold]spaider up --native[/]")
        raise typer.Exit(code=1)
    console.print(f"[green]✓[/] API healthy at {base}")
    if native.running():
        off = "Does not start at login. To change that: [bold]spaider up --native --at-login[/]"
        console.print("[green]✓[/] Starts at login" if autostart.enabled() else f"[dim]•[/] {off}")
    if not config.api_key():
        console.print("[yellow]![/] Not logged in. Run [bold]spaider login[/].")
        return
    who = client.request("GET", "/auth/whoami")
    console.print(f"[green]✓[/] {who.get('name') or who.get('id')} ({who.get('org_role')})")


def logs(service: Optional[str] = typer.Argument(None), directory: Optional[Path] = _DIRECTORY) -> None:
    """Follow the logs. Without Docker, the services are api and neo4j."""
    if _native_is_meant(directory):
        files = native.log_files(service)
        if not files:
            console.print("[red]✗[/] No such log. The services are api and neo4j.")
            raise typer.Exit(code=1)
        raise typer.Exit(code=subprocess.run(["tail", "-n", "100", "-F", *map(str, files)], check=False).returncode)
    arguments = ["logs", "-f", "--tail", "100"] + ([service] if service else [])
    raise typer.Exit(code=stack.compose(stack.locate(directory), *arguments).returncode)


def login(
    api_key: Optional[str] = typer.Option(None, "--api-key", help="Omit to be prompted without echo."),
    url: str = typer.Option(config.DEFAULT_API_BASE, "--url"),
    agent: Optional[str] = typer.Option(None, "--agent", help="Default knowledge base for commands."),
) -> None:
    """Save and verify an API key."""
    key = api_key or typer.prompt("API key", hide_input=True)
    base = config.with_path(url)
    who = client.request("GET", "/auth/whoami", base=base, key=key)
    path = config.save(api_base=base, api_key=key, agent_id=agent or who.get("default_kb"))
    console.print(f"[green]✓[/] Logged in as {who.get('name') or who.get('id')}. Saved to {path}")
