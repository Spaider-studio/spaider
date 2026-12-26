"""``spaider model``: which model learns and answers, and changing it."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markup import escape

from spaider_cli.commands.ops import native_is_meant
from spaider_cli.lib import api, env, llm, native, stack

console = Console()


def how_to_change(ends: dict) -> str:
    """The models for side jobs are set by hand, so that is what to say about them."""
    if ends.get("setting", "LLM_MODEL") == "LLM_MODEL":
        return f"Run `spaider model {ends['use']}`."
    return f"Set {ends['setting']}={ends['use']} in .env, and start SpAIder again."


def how_to_leave_trained() -> str:
    """A trained model cannot be changed, only left. Then the configured model answers again."""
    return (
        "Go back to the configured model: `spaider finetune rollback <knowledge base>`. "
        "`spaider finetune list <knowledge base>` shows its trained models."
    )


def _is_ours(directory: Path) -> bool:
    try:
        return "spaider-backend" in (directory / "docker-compose.yml").read_text(encoding="utf-8")
    except OSError:
        return False


def _stack(directory: Optional[Path]) -> Path:
    """Where the settings of a stack in Docker are. Unlike ``stack.locate`` it creates none."""
    here = Path.cwd()
    return directory or (here if _is_ours(here) else stack.used() or stack.stack_home())


def model(
    name: Optional[str] = typer.Argument(None, help="The provider's name for it. Without it, shows the current one."),
    directory: Optional[Path] = typer.Option(None, "--dir", help="Where docker-compose.yml is, if it runs in Docker."),
    force: bool = typer.Option(False, "--force", help="Also if the provider does not know the name."),
) -> None:
    """Show or change the model that learns and answers. The provider and its key stay."""
    root = None if directory is None and native_is_meant(None) else _stack(directory)
    file = native.env_file() if root is None else root / ".env"
    if not file.exists() or (root is not None and not _is_ours(root)):
        console.print("[red]✗[/] No settings at", escape(str(file)))
        console.print("Name the directory with --dir, or set SpAIder up first: [bold]spaider init[/]")
        raise typer.Exit(code=1)
    settings = env.parse_env_text(file.read_text(encoding="utf-8"))
    current = settings.get("LLM_MODEL", "").strip()

    if name is None:
        console.print(f"[bold]{escape(current or 'not set')}[/], set in {escape(str(file))}")
        report = api.health_report() or {}
        if ends := report.get("model_ends"):
            console.print(f"[yellow]![/] The provider switches {escape(ends['model'])} off on {ends['on']}.")
            console.print(escape(how_to_change(ends)))
        if trained := report.get("trained_model_ends"):
            console.print(
                f"[yellow]![/] A knowledge base answers with a model trained from {escape(trained['from'])}. "
                f"The provider switches it off on {trained['on']}."
            )
            console.print(escape(how_to_leave_trained()))
        return

    name = name.strip()
    if name == current:
        console.print(f"[green]✓[/] It is {escape(name)} already.")
        return
    report = api.health_report()
    if report and "model_ends" not in report and not force:
        console.print("[red]✗[/] The server is older than 0.8.1 and may not get along with a newer model.")
        console.print("Update it first (docs/upgrading.md). Nothing was changed. [dim]--force sets it anyway.[/]")
        raise typer.Exit(code=1)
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
        if shown.returncode:
            console.print(f"[yellow]![/] {escape(name)} counts from the next start. Docker does not answer now.")
            return
        running = shown.stdout.split()
        # Of what runs, Compose starts again only what reads the changed setting.
        again = ("up", "-d", "--no-build", "--no-deps", "--wait", *running)
        if running and stack.compose(root, *again, profile="*").returncode:
            raise typer.Exit(code=1)
    console.print(f"[green]✓[/] {escape(name)} learns and answers from now on, not {escape(current or 'nothing')}.")
    if not running:
        console.print(f"It is not running. Start it with [bold]spaider up{' --native' if root is None else ''}[/]")
