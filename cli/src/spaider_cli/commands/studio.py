"""``spaider studio``: open the Studio in a browser, already signed in."""
from __future__ import annotations

import webbrowser
from typing import Optional
from urllib.parse import quote, urlsplit

import httpx
import typer
from rich.console import Console
from rich.markup import escape

from spaider_cli.commands import ops
from spaider_cli.lib import client, config, native, stack

console = Console()
_LOCAL = ("localhost", "127.0.0.1", "::1")


def _running() -> bool:
    """Have the server answer. One on this machine is started if it was set up here."""
    base = config.api_base()
    if client.healthy(base):
        return True
    if urlsplit(base).hostname not in _LOCAL:
        console.print(f"[red]✗[/] No answer from {escape(base)}")
        return False
    if native.installed():
        ops.start_native(None)
    elif directory := stack.used():
        console.print(f"Starting SpAIder from {escape(str(directory))}")
        stack.compose(directory, "up", "-d", "--wait", profile="lite")
    if client.healthy(base):
        return True
    console.print("[red]✗[/] SpAIder is not running. Set it up with [bold]spaider init[/].")
    return False


def address() -> Optional[str]:
    """Where the Studio is: on the API's own address, or in its own container on port 3000."""
    root = config.api_base().rsplit("/api/", 1)[0]
    try:
        if httpx.get(root + "/health", timeout=5).json().get("studio"):
            return root
        parts = urlsplit(root)
        beside = f"{parts.scheme}://{parts.hostname}:3000"
        return beside if httpx.get(beside + "/login", timeout=5).status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def studio(
    page: Optional[str] = typer.Argument(None, help="Page to open, for example: reviews."),
    show: bool = typer.Option(False, "--print", help="Print the address instead of opening a browser."),
) -> None:
    """Open the Studio in your browser, signed in as you."""
    if not _running():
        raise typer.Exit(code=1)
    ops.pick_login()
    if not config.api_key():
        console.print(
            "[red]✗[/] No key on this machine. Run [bold]spaider init[/], or [bold]spaider login[/] with yours."
        )
        raise typer.Exit(code=1)
    where = address()
    if where is None:
        console.print(
            "[red]✗[/] This server has no Studio. It is part of the released packages and images. In a checkout, "
            "build it with [bold]python scripts/build_studio.py[/] and start SpAIder again."
        )
        raise typer.Exit(code=1)
    code = client.request("POST", "/auth/login-code")["code"]
    # The code works once and for a minute. After the "#" it is not sent to any server or written to its log.
    following = f"?next=/{quote(page.strip('/'))}" if page else ""
    link = f"{where}/login{following}#code={code}"
    if show or not webbrowser.open(link):
        console.print("Open this within a minute. It works once:")
        console.print(link, soft_wrap=True, markup=False, highlight=False)
        return
    console.print(f"[green]✓[/] Opened {where} in your browser")
