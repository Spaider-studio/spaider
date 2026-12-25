"""``spaider model``: which model learns and answers, and changing it."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markup import escape

from spaider_cli.lib import api, env, llm, native, stack

console = Console()


def model(
    name: Optional[str] = typer.Argument(None, help="The provider's name for it. Without it, shows the current one."),
    directory: Optional[Path] = typer.Option(None, "--dir", help="Where docker-compose.yml is, if it runs in Docker."),
    force: bool = typer.Option(False, "--force", help="Also if the provider does not know the name."),
) -> None:
    """Show or change the model that learns and answers. The provider and its key stay."""
    # As `spaider up` and `spaider down`: what runs without Docker comes first, unless a directory is named.
    root = None if directory is None and native.installed() else (directory or stack.used() or stack.locate())
    file = native.env_file() if root is None else root / ".env"
    if not file.exists():
        console.print("[red]✗[/] No settings at", escape(str(file)))
        console.print("Name the directory with --dir, or set SpAIder up first: [bold]spaider init[/]")
        raise typer.Exit(code=1)
    settings = env.parse_env_text(file.read_text(encoding="utf-8"))
    current = settings.get("LLM_MODEL", "").strip()

    if name is None:
        console.print(f"[bold]{escape(current or 'not set')}[/], set in {escape(str(file))}")
        if ends := (api.health_report() or {}).get("model_ends"):
            console.print(f"[yellow]![/] The provider switches it off on {ends['on']}. Change it:")
            console.print(f"  [bold]spaider model {escape(ends['use'])}[/]")
        return

    name = name.strip()
    if name == current:
        console.print(f"[green]✓[/] It is {escape(name)} already.")
        return
    provider = settings.get("LLM_PROVIDER", "").strip().lower() or "openai"
    own_address = settings.get("LLM_BASE_URL", "").strip()
    key = settings.get("LLM_API_KEY", "").strip().strip("\"'")
    if not own_address and not force and llm.knows_model(provider, key, name) is False:
        console.print(f"[red]✗[/] {escape(provider)} has no model {escape(name)} for your key. Nothing was changed.")
        console.print("[dim]--force sets it anyway.[/]")
        raise typer.Exit(code=1)

    if root is None:
        running = native.running()
        native.write_settings({"LLM_MODEL": name})
        if running:
            try:
                native.restart_api(lambda line: console.print(f"  {escape(line)}"))
            except native.NativeError as exc:
                console.print("[red]✗[/]", escape(str(exc)))
                raise typer.Exit(code=1)
    else:
        env.write_env_file(target=file, example=file, overrides={"LLM_MODEL": name})
        shown = stack.compose(root, "ps", "--services", "--status", "running", profile="*", capture=True)
        running = shown.stdout.split()
        # Of what runs, Compose starts again only what reads the changed setting.
        again = ("up", "-d", "--no-build", "--no-deps", "--wait", *running)
        if running and stack.compose(root, *again, profile="*").returncode:
            raise typer.Exit(code=1)
    console.print(f"[green]✓[/] {escape(name)} learns and answers from now on, not {escape(current or 'nothing')}.")
    if not running:
        console.print(f"It is not running. Start it with [bold]spaider up{' --native' if root is None else ''}[/]")
