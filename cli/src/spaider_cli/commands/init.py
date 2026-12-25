"""``spaider init`` — first-time install wizard.

Takes a machine from "uv tool install spaider-cli" to a running Studio and a
connected Claude Code in one command. The questions can be answered with
flags, so it also runs in scripts.

Order of operations:

1. Choose how it runs. Without a checkout: directly on this machine, from
   ``~/.spaider/native``, without Docker. In a checkout: with Docker, built from
   it. ``--native`` and ``--docker`` decide it by hand.
2. Prompt for LLM provider + API key; validate the key with a real probe.
3. Generate the secrets the user shouldn't have to type (connector key,
   Neo4j password, token for the first login).
4. Merge the values into the ``.env`` file (creating from ``.env.example`` if
   needed, preserving any user-set keys, backing up any prior version).
5. Build and start the stack with ``docker compose up``; wait for ``/health``.
6. Provision a dev agent named ``dev-${USER}``, unless it exists.
7. Install the MCP server entry + skill file into ``~/.claude/`` (skip with
   ``--skip-mcp``). Claude Code gets a contributor key of its own, so that
   ``spaider review mode contributors`` applies to it.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt

from spaider_cli.commands import ops
from spaider_cli.commands import studio as studio_cmd
from spaider_cli.commands.review import Mode as ReviewMode
from spaider_cli.lib import api as api_client
from spaider_cli.lib import client as http_client
from spaider_cli.lib import clientkeys, logins, stack
from spaider_cli.lib import config as config_lib
from spaider_cli.lib import docker as docker_lib
from spaider_cli.lib import env as env_lib
from spaider_cli.lib import llm as llm_lib
from spaider_cli.lib import mcp as mcp_lib
from spaider_cli.lib import native as native_lib

console = Console()
err_console = Console(stderr=True)
_LOCAL = ("localhost", "127.0.0.1", "::1")


def run(
    repo: Path = typer.Option(
        Path.cwd(),
        "--repo",
        help="Path to the SpAIder checkout. Defaults to the current directory.",
    ),
    provider: str | None = typer.Option(
        None,
        "--provider",
        help="LLM provider: openai, anthropic, or ollama. Prompted if omitted.",
    ),
    llm_key: str | None = typer.Option(
        None,
        "--llm-key",
        help="API key for the chosen --provider. Not needed for ollama. Prompted if omitted.",
    ),
    llm_base_url: str | None = typer.Option(
        None,
        "--llm-base-url",
        help="Base URL for self-hosted providers (e.g. Ollama). Prompted for ollama if omitted.",
    ),
    skip_docker: bool = typer.Option(
        False,
        "--skip-docker",
        help="Do not run docker compose up. Useful when the stack is already running.",
    ),
    skip_mcp: bool = typer.Option(
        False,
        "--skip-mcp",
        help="Do not write to ~/.claude/. The agent + .env are still configured.",
    ),
    agent_name: str | None = typer.Option(
        None,
        "--agent",
        help="Override the auto-generated agent name (default: dev-${USER}).",
    ),
    without_docker: bool | None = typer.Option(
        None,
        "--native/--docker",
        help="Run Neo4j and the API directly (Linux and macOS), or in Docker. Default: directly, but with Docker "
        "in a checkout. A new one starts empty: each keeps its own data, and the key of the other one is kept as well.",
    ),
    review: ReviewMode | None = typer.Option(
        None, "--review", help="Whose new statements wait for your approval. Change it later: spaider review mode."
    ),
) -> None:
    """Run the first-time install wizard."""
    repo = repo.expanduser().resolve()
    console.print(
        Panel.fit(
            "[bold cyan]SpAIder init[/]\n"
            "Memory infrastructure for AI agents — let's get you set up.",
            border_style="cyan",
        )
    )

    # 1. How it runs
    checkout = (repo / ".env.example").exists()
    if without_docker is None:
        without_docker = not checkout and native_lib.obstacle() is None
    if without_docker:
        console.print("\n[bold][1/6] Checking this machine[/]")
        try:
            native_lib.supported()
        except native_lib.NativeError as exc:
            err_console.print(f"[red]✗[/] {exc}")
            raise typer.Exit(code=1)
        console.print(f"  [green]✓[/] Everything goes to {native_lib.home()}")
    else:
        console.print("\n[bold][1/6] Checking Docker[/]")
        _require_docker()

    # 2. LLM provider + credentials
    console.print("\n[bold][2/6] LLM provider[/]")
    ollama = "http://localhost:11434" if without_docker else _OLLAMA_DEFAULT_URL
    provider_overrides = _configure_providers(
        provider_opt=provider, llm_key=llm_key, base_url_opt=llm_base_url, ollama_url=ollama,
    )

    if without_docker:
        console.print("\n[bold][3/6] Writing settings and secrets[/]")
        native_lib.write_settings(provider_overrides)
        console.print(f"  [green]✓[/] {native_lib.env_file()}")
        console.print("\n[bold][4/6] Installing[/] and [bold][5/6] starting[/]")
        ops.start_native(None)
        bootstrap_token = native_lib.settings()["SPAIDER_BOOTSTRAP_TOKEN"]
        started = True
    else:
        if not checkout:
            # The stack that comes with this command, from the images of its release.
            repo = stack.stack_home()
            stack.unpack(repo)
            provider_overrides |= {"COMPOSE_PROFILES": "lite", "SPAIDER_VERSION": native_lib.SERVER_VERSION}
        bootstrap_token = _start_with_docker(repo, provider_overrides, skip_docker, build=checkout)
        started = not skip_docker
        if started:
            stack.remember(repo)

    if started:
        _log_in(bootstrap_token, without_docker)

    # 6. Agent + MCP
    resolved_agent = agent_name or _default_agent_name()
    console.print(f"\n[bold][6/6] Provisioning agent '{resolved_agent}'[/]")
    try:
        existing = api_client.find_agent_by_name(resolved_agent)
        agent = existing or api_client.create_agent(resolved_agent)
    except api_client.SpaiderApiError as exc:
        err_console.print(f"  [red]✗[/] agent provisioning failed: {exc}")
        raise typer.Exit(code=1)
    console.print(f"  [green]✓[/] agent ready (id={agent.id})")
    config_lib.save(agent_id=agent.id)
    if review is None and sys.stdin.isatty() and not existing:
        console.print("\n  Agents write down what they learn. You can decide what counts before anyone hears it.")
        review = ReviewMode.contributors if Confirm.ask("  Should they wait for your approval?", default=True) else None
    if review is not None:
        http_client.request("PUT", "/reviews/mode", params={"agent_id": agent.id}, json={"mode": review.value})
        console.print(f"  [green]✓[/] review mode: {review.value}")

    if skip_mcp:
        console.print("\n[dim]Skipping MCP install (--skip-mcp).[/]")
        _finish(mcp_done=False, without_docker=without_docker)
        return

    console.print("\n[bold]Installing MCP into Claude Code[/]")
    client_key, _ = clientkeys.key_for(agent.id, "claude-code")
    report = mcp_lib.install_for_claude_code(
        url="http://localhost:8000/api/v1/mcp",
        api_key=client_key,
    )
    console.print(f"  [green]✓[/] {report.config_path}")
    console.print(f"  [green]✓[/] {report.skill_path}")

    _finish(mcp_done=True, without_docker=without_docker)


def _log_in(bootstrap_token: str, native: bool) -> None:
    """Have a key that the SpAIder just started accepts. A key for another one is kept."""
    key, base = config_lib.api_key(), config_lib.api_base()
    here = config_lib.DEFAULT_API_BASE if native or urlsplit(base).hostname not in _LOCAL else base
    if key and base == here and http_client.accepts(key):
        return
    # These win over anything saved, so saving a key would change nothing.
    for name, wrong in (("SPAIDER_API_BASE", base != here), ("SPAIDER_API_KEY", bool(key))):
        if wrong and os.environ.get(name):
            err_console.print(f"  [red]✗[/] {name} is set and belongs to another SpAIder. Unset it and run this again.")
            raise typer.Exit(code=1)
    if logins.switch(here):
        console.print("  [green]✓[/] Using the key you had for this SpAIder before")
        return
    try:
        owner = api_client.bootstrap(bootstrap_token, "SpAIder", _default_agent_name(), here)
    except api_client.SpaiderApiError as exc:
        if key and str(exc) == "already-bootstrapped":
            err_console.print(
                f"  [red]✗[/] This SpAIder does not know the key in {config_lib.config_path()}, and it already has "
                "an owner. Log in with the owner's key and run this again: [bold]spaider login[/]"
            )
            raise typer.Exit(code=1)
        err_console.print(f"  [yellow]![/] Could not create the owner: {exc}. Run [bold]spaider login[/].")
        return
    kept = logins.set_aside()
    config_lib.save(api_key=owner["api_key"], agent_id=None, **({"api_base": here} if base != here else {}))
    console.print("  [green]✓[/] Owner key saved to your SpAIder config")
    if kept:
        back = "spaider up" if base == here else f"spaider login --url {base}"
        console.print(
            f"  [yellow]![/] This is a new, empty SpAIder. The key of your other one is kept in {kept}.\n"
            f"    To use that one again: [bold]{back}[/]\n"
            "    To move one knowledge base here: spaider export, then spaider import\n"
            "    To move everything, with accounts and reviews: "
            "https://github.com/Spaider-studio/spaider/blob/main/docs/upgrading.md"
        )


def _require_docker() -> None:
    status = docker_lib.check_docker_available()
    if not status.cli_present:
        err_console.print(
            "[red]✗[/] docker CLI not found in PATH. Install Docker Desktop first: "
            "https://www.docker.com/products/docker-desktop/\n"
            "  Or go without it: [bold]spaider init --native[/]"
        )
        raise typer.Exit(code=1)
    if not status.daemon_running:
        err_console.print(
            f"[red]✗[/] Docker daemon not running. Start Docker Desktop and try again.\n"
            f"  Underlying error: {status.error}\n"
            "  Or go without it: [bold]spaider init --native[/]"
        )
        raise typer.Exit(code=1)
    console.print("  [green]✓[/] Docker CLI present + daemon running")


def _start_with_docker(repo: Path, provider_overrides: dict[str, str], skip_docker: bool, build: bool) -> str:
    """Steps 3 to 5. Returns the token that creates the owner."""

    # 3. Secrets
    # Re-run safety: NEVER regenerate a secret that already exists in .env.
    # The running Neo4j container is created with whatever NEO4J_PASSWORD was in
    # .env at first boot; rewriting it on a re-run would lock the backend out of
    # its own database (and make connector ciphertext unreadable).
    # So generate only the secrets that are missing/empty, and preserve the rest.
    console.print("\n[bold][3/6] Generating secrets[/]")
    env_path = repo / ".env"
    existing = (
        env_lib.parse_env_text(env_path.read_text(encoding="utf-8"))
        if env_path.exists()
        else {}
    )

    def _keep_or_generate(key: str, generator) -> tuple[str, bool]:
        current = existing.get(key, "").strip()
        return (current, True) if current else (generator(), False)

    bootstrap_token, bootstrap_kept = _keep_or_generate("SPAIDER_BOOTSTRAP_TOKEN", env_lib.generate_bootstrap_token)
    connector_key, ck_kept = _keep_or_generate("CONNECTOR_SECRET_KEY", env_lib.generate_connector_key)
    if problem := env_lib.neo4j_password_problem(existing.get("NEO4J_PASSWORD", "").strip()):
        # It never started with this one, so no database was made with it, either.
        console.print(f"  [yellow]![/] {problem} It gets a new one.")
        existing["NEO4J_PASSWORD"] = ""
    neo4j_pw, neo_kept = _keep_or_generate("NEO4J_PASSWORD", env_lib.generate_neo4j_password)
    if bootstrap_kept or ck_kept or neo_kept:
        console.print("  [green]✓[/] Reused existing secrets where present (re-run safe)")
    else:
        console.print("  [green]✓[/] Bootstrap token, connector encryption key, Neo4j password")

    # 4. .env
    console.print("\n[bold][4/6] Writing .env[/]")
    overrides = {
        **provider_overrides,
        "SPAIDER_BOOTSTRAP_TOKEN": bootstrap_token,
        "CONNECTOR_SECRET_KEY": connector_key,
        "NEO4J_PASSWORD": neo4j_pw,
    }
    example_path = repo / ".env.example"
    try:
        backup = env_lib.write_env_file(
            target=env_path, example=example_path, overrides=overrides,
        )
    except FileNotFoundError as exc:
        err_console.print(f"  [red]✗[/] {exc}")
        raise typer.Exit(code=1)
    if backup:
        console.print(f"  [green]✓[/] {env_path} (backup: {backup})")
    else:
        console.print(f"  [green]✓[/] {env_path}")

    # 5. Stack up
    if skip_docker:
        console.print("\n[bold][5/6] Stack startup[/]  [dim](skipped via --skip-docker)[/]")
    else:
        console.print(
            f"\n[bold][5/6] {'Building and starting' if build else 'Downloading and starting'} the stack[/]  "
            "[dim](several minutes the first time)[/]"
        )
        compose = docker_lib.compose_up(repo, build)
        if not compose.ok:
            err_console.print(
                f"  [red]✗[/] docker compose up failed (rc={compose.returncode}):\n"
                f"  {compose.stderr.strip()[:400]}"
            )
            raise typer.Exit(code=1)
        console.print("  Containers started")
        if not docker_lib.wait_for_backend():
            err_console.print(
                "  [red]✗[/] backend-api did not become healthy within 120s. "
                "Run [bold]docker compose logs backend-api[/] to investigate."
            )
            raise typer.Exit(code=1)
        console.print("  [green]✓[/] backend-api healthy on :8000")
    return bootstrap_token


# ---------------------------------------------------------------------------
# Prompts + final summary
# ---------------------------------------------------------------------------


# Per-provider defaults written to .env. The backend (LiteLLM) derives the
# provider prefix from LLM_PROVIDER + LLM_BASE_URL, so these only need the bare
# model id. EMBEDDING_DIMENSIONS MUST match the embedding model's real output —
# a wrong value silently breaks the Neo4j vector index.
_PROVIDERS = ("openai", "anthropic", "ollama")
_LLM_DEFAULT_MODEL = {
    "openai": "gpt-6-luna",
    "anthropic": "claude-haiku-5-5",
    "ollama": "llama3.1",
}
_OLLAMA_DEFAULT_URL = "http://host.docker.internal:11434"
_EMBED_OPENAI = {"model": "text-embedding-3-small", "dims": "1536"}
_EMBED_OLLAMA = {"model": "embeddinggemma:300m", "dims": "768"}
_OPENAI_KEY_URL = "https://platform.openai.com/api-keys"
_ANTHROPIC_KEY_URL = "https://console.anthropic.com/"


def _configure_providers(
    *, provider_opt: str | None, llm_key: str | None,
    base_url_opt: str | None = None, ollama_url: str,
) -> dict[str, str]:
    """Resolve the LLM + embedding provider config and return .env overrides.

    Prompts (and validates) interactively unless the relevant flags are
    supplied (``--provider`` / ``--llm-key`` / ``--llm-base-url``).
    """
    provider = (provider_opt or _prompt_provider_choice()).lower().strip()
    if provider not in _PROVIDERS:
        err_console.print(
            f"  [red]✗[/] unknown provider '{provider}'. "
            f"Choose one of: {', '.join(_PROVIDERS)}."
        )
        raise typer.Exit(code=1)

    llm_api_key = ""
    llm_base_url = ""

    if provider == "openai":
        key = llm_key or _prompt_api_key("OpenAI", _OPENAI_KEY_URL)
        llm_api_key = _validate_openai_loop(key)
        embed = _embed_openai(llm_api_key)
    elif provider == "anthropic":
        key = llm_key or _prompt_api_key("Anthropic", _ANTHROPIC_KEY_URL)
        llm_api_key = _validate_anthropic_loop(key)
        # Anthropic has no embedding API — pick a separate embedding backend.
        embed = _configure_embeddings_for_anthropic(ollama_url)
    else:  # ollama — local, no key
        base_url = base_url_opt or _prompt_base_url(default=ollama_url)
        llm_base_url = _validate_ollama_loop(base_url)
        embed = _embed_ollama(llm_base_url)

    model = _LLM_DEFAULT_MODEL[provider]
    console.print(
        f"  [green]✓[/] LLM=[bold]{provider}[/] ({model}) · "
        f"embeddings=[bold]{embed['EMBEDDING_PROVIDER']}[/] "
        f"({embed['EMBEDDING_MODEL']}, {embed['EMBEDDING_DIMENSIONS']}d)"
    )
    if provider != "openai":
        console.print("  [dim]Edit LLM_MODEL in .env if you want a different model.[/]")

    return {
        "LLM_PROVIDER": provider,
        "LLM_MODEL": model,
        "LLM_API_KEY": llm_api_key,
        "LLM_BASE_URL": llm_base_url,
        **embed,
    }


def _embed_openai(api_key: str) -> dict[str, str]:
    return {
        "EMBEDDING_PROVIDER": "openai",
        "EMBEDDING_MODEL": _EMBED_OPENAI["model"],
        "EMBEDDING_API_KEY": api_key,
        "EMBEDDING_BASE_URL": "",
        "EMBEDDING_DIMENSIONS": _EMBED_OPENAI["dims"],
    }


def _embed_ollama(base_url: str) -> dict[str, str]:
    return {
        "EMBEDDING_PROVIDER": "ollama",
        "EMBEDDING_MODEL": _EMBED_OLLAMA["model"],
        "EMBEDDING_API_KEY": "",
        "EMBEDDING_BASE_URL": base_url,
        "EMBEDDING_DIMENSIONS": _EMBED_OLLAMA["dims"],
    }


def _configure_embeddings_for_anthropic(ollama_url: str) -> dict[str, str]:
    console.print(
        "  [dim]Anthropic has no embedding API — choose a separate embedding "
        "provider.[/]"
    )
    choice = Prompt.ask(
        "  Embedding provider", choices=["openai", "ollama"], default="openai",
    )
    if choice == "openai":
        key = _validate_openai_loop(
            _prompt_api_key("OpenAI (for embeddings)", _OPENAI_KEY_URL)
        )
        return _embed_openai(key)
    return _embed_ollama(_validate_ollama_loop(_prompt_base_url(default=ollama_url)))


# --- validation loops -------------------------------------------------------


def _validate_openai_loop(key: str) -> str:
    console.print("  Validating key with OpenAI…")
    result = llm_lib.validate_openai_key(key)
    while not result.ok:
        err_console.print(f"  [red]✗[/] {result.detail}")
        key = _prompt_api_key("OpenAI", _OPENAI_KEY_URL, retry=True)
        console.print("  Validating key with OpenAI…")
        result = llm_lib.validate_openai_key(key)
    console.print("  [green]✓[/] OpenAI key works")
    return key


def _validate_anthropic_loop(key: str) -> str:
    result = llm_lib.validate_anthropic_key(key)
    while not result.ok:
        err_console.print(f"  [red]✗[/] {result.detail}")
        key = _prompt_api_key("Anthropic", _ANTHROPIC_KEY_URL, retry=True)
        result = llm_lib.validate_anthropic_key(key)
    console.print("  [green]✓[/] Anthropic key accepted")
    return key


def _validate_ollama_loop(base_url: str) -> str:
    console.print(f"  Checking Ollama at {base_url}…")
    result = llm_lib.validate_ollama_local(base_url)
    while not result.ok:
        err_console.print(f"  [red]✗[/] {result.detail}")
        base_url = _prompt_base_url(default=base_url, retry=True)
        console.print(f"  Checking Ollama at {base_url}…")
        result = llm_lib.validate_ollama_local(base_url)
    console.print("  [green]✓[/] Ollama reachable")
    return base_url


# --- prompts ----------------------------------------------------------------


def _prompt_provider_choice() -> str:
    console.print("  [dim]Which LLM provider should SpAIder use?[/]")
    return Prompt.ask("  Provider", choices=list(_PROVIDERS), default="openai")


def _prompt_api_key(label: str, url: str, *, retry: bool = False) -> str:
    prefix = "Try again — your key wasn't accepted" if retry else "Get a key at"
    console.print(f"  [dim]{prefix} {'' if retry else url}[/]")
    return Prompt.ask(f"  {label} API key", password=True).strip()


def _prompt_base_url(*, default: str, retry: bool = False) -> str:
    if retry:
        console.print("  [dim]Make sure Ollama is running (`ollama serve`).[/]")
    return Prompt.ask("  Ollama base URL", default=default).strip()


def _default_agent_name() -> str:
    user = os.environ.get("USER") or os.environ.get("USERNAME") or "user"
    return f"dev-{user}"


def _finish(*, mcp_done: bool, without_docker: bool) -> None:
    """One clear next step. The Studio shows the rest."""
    console.print("\n[bold green]SpAIder is ready.[/]")
    if mcp_done:
        console.print("Restart Claude Code once, so that it finds SpAIder.")
    if without_docker:
        console.print("\nTo have it after a restart of the computer, too: [bold]spaider up --native --at-login[/]")
    console.print("\nNext, open the Studio. It takes you through the first steps:\n\n  [bold]spaider studio[/]\n")
    if sys.stdin.isatty() and Confirm.ask("Open it now?", default=True):
        studio_cmd.studio(page=None, show=False)
