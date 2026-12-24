"""Authenticated calls to the SpAIder API."""
from __future__ import annotations

from typing import Any

import httpx
import typer
from rich.console import Console
from rich.markup import escape

from spaider_cli.lib import config

_err = Console(stderr=True)


def headers(key: str | None = None) -> dict[str, str]:
    token = key or config.api_key()
    return {"X-Api-Key": token} if token else {}


class ApiError(Exception):
    """``status`` is 0 when the API could not be reached."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def call(
    method: str,
    path: str,
    *,
    json: Any = None,
    params: dict | None = None,
    files: Any = None,
    base: str | None = None,
    key: str | None = None,
    timeout: float | None = 120.0,
) -> Any:
    """Make a call. Raises ``ApiError``."""
    try:
        response = httpx.request(
            method,
            (base or config.api_base()) + path,
            json=json,
            params=params,
            headers=headers(key),
            timeout=timeout,
            **({"files": files} if files else {}),
        )
    except httpx.HTTPError as exc:
        raise ApiError(0, f"Could not reach the API: {exc}") from exc
    if response.status_code >= 400:
        raise ApiError(response.status_code, reason(response))
    return response.json() if response.content else None


def reason(response: httpx.Response) -> str:
    """Why the API refused. An answer that is not from the API says that the address is wrong."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if not detail and response.status_code >= 500:
        return "The server failed at this. Its log says why: spaider logs"
    if not detail or (response.status_code == 404 and detail == "Not Found"):
        return (
            f"The server at {config.api_base()} does not know this. Either the address is wrong (it should look like "
            f"{config.DEFAULT_API_BASE}; set it with: spaider login --url ADDRESS), or the server is older than this "
            "command."
        )
    return detail if isinstance(detail, str) else str(detail)


def request(method: str, path: str, **options: Any) -> Any:
    """Make a call, printing a readable message and exiting on failure. Takes the options of ``call``."""
    try:
        return call(method, path, **options)
    except ApiError as exc:
        prefix = f"{exc.status}: " if exc.status else ""
        _err.print("[red]✗[/]", escape(f"{prefix}{exc.detail}"))
        raise typer.Exit(code=1)


def accepts(key: str, base: str | None = None) -> bool:
    """Whether the server knows this key."""
    try:
        call("GET", "/auth/whoami", key=key, base=base, timeout=10)
    except ApiError:
        return False
    return True


def healthy(base: str | None = None) -> bool:
    root = (base or config.api_base()).rsplit("/api/", 1)[0]
    try:
        return httpx.get(root + "/health", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


def agent_or_exit(agent: str | None) -> str:
    resolved = agent or config.default_agent()
    if not resolved:
        _err.print("[red]✗[/] No knowledge base given. Use --agent or log in with one.")
        raise typer.Exit(code=1)
    return resolved
