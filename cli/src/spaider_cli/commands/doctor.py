"""``spaider doctor`` — read-only self-check.

Inspects everything ``spaider init`` set up, prints a status table, and exits
non-zero if any red items remain. The actual repair flow (offering one-click
fixes for each red item) is v0.2 — keeping doctor read-only in v0.1.0 means
running it is always safe to share with support.

Checks (in order, fail-fast for the ones that block later checks):

1. ``docker`` CLI present.
2. Docker daemon running.
3. ``.env`` file present at the repo root.
4. ``LLM_API_KEY`` set and accepted by OpenAI (1-token probe).
5. Backend ``/health`` returns healthy.
6. Stored embeddings all match ``EMBEDDING_DIMENSIONS`` (no silent vector-index
   degradation from mixing providers/dimensions).
7. ``~/.claude.json`` (user scope) has a SpAIder MCP entry.
8. ``~/.claude/skills/spaider/SKILL.md`` exists and describes the current MCP tools.
9. The saved API key is accepted by the server.
10. Every other client with a SpAIder entry or skill: where it points, how it holds the key, and a current
    skill. A literal key in a repo file is a warning.
"""
from __future__ import annotations

import json
import shutil
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
import typer
from rich.console import Console
from rich.table import Table

from spaider_cli.commands.model import how_to_change, how_to_leave_trained
from spaider_cli.lib import api as api_client
from spaider_cli.lib import autostart
from spaider_cli.lib import clients as clients_lib
from spaider_cli.lib import config as config_lib
from spaider_cli.lib import docker as docker_lib
from spaider_cli.lib import env as env_lib
from spaider_cli.lib import llm as llm_lib
from spaider_cli.lib import mcp as mcp_lib
from spaider_cli.lib import native as native_lib
from spaider_cli.lib import skills as skills_lib
from spaider_cli.lib.client import headers as client_headers

console = Console()

# Neo4j keeps several hundred megabytes of its log, and an update makes a copy of the data.
_ENOUGH_DISK_GB = 2


@dataclass
class CheckResult:
    name: str
    status: str  # "ok" | "warn" | "fail"
    detail: str  # short hint shown alongside the status


def _ok(name: str, detail: str = "") -> CheckResult:
    return CheckResult(name=name, status="ok", detail=detail)


def _warn(name: str, detail: str) -> CheckResult:
    return CheckResult(name=name, status="warn", detail=detail)


def _fail(name: str, detail: str) -> CheckResult:
    return CheckResult(name=name, status="fail", detail=detail)


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


def check_docker() -> tuple[CheckResult, CheckResult]:
    status = docker_lib.check_docker_available()
    cli = (
        _ok("docker CLI")
        if status.cli_present
        else _fail("docker CLI", "not on PATH. Install Docker Desktop.")
    )
    if not status.cli_present:
        return cli, _fail("docker daemon", "skipped: docker CLI missing.")
    daemon = (
        _ok("docker daemon")
        if status.daemon_running
        else _fail("docker daemon", f"not running. {(status.error or '')[:80]}")
    )
    return cli, daemon


def check_native() -> CheckResult:
    if native_lib.running():
        return _ok("Neo4j and API", f"running without Docker from {native_lib.home()}")
    return _fail("Neo4j and API", "installed without Docker, but not running. Run `spaider up --native`.")


def check_login_start() -> CheckResult | None:
    if not autostart.enabled():
        return None
    command = autostart.command()
    if command is None or not command.is_file():
        wrong = command or autostart.file()
        return _fail("start at login", f"{wrong} cannot be run. Run `spaider up --native --at-login` again.")
    return _ok("start at login")


def check_env_file(repo: Path) -> CheckResult:
    env_path = repo / ".env"
    if not env_path.exists():
        return _fail(
            ".env file",
            f"missing at {env_path}. Run `spaider init` or `cp .env.example .env`.",
        )
    values = env_lib.parse_env_text(env_path.read_text(encoding="utf-8"))
    if problem := env_lib.neo4j_password_problem(values.get("NEO4J_PASSWORD")):
        return _fail(".env file", f"{problem} Run `spaider init` again, which replaces it.")
    return _ok(".env file", str(env_path))


def check_llm_key(repo: Path) -> CheckResult:
    env_path = repo / ".env"
    if not env_path.exists():
        return _warn("LLM_API_KEY", "skipped: .env not present yet.")
    parsed = env_lib.parse_env_text(env_path.read_text(encoding="utf-8"))
    provider = parsed.get("LLM_PROVIDER", "").strip() or "openai"
    if provider == "ollama":
        return _ok("LLM_API_KEY", "not needed for Ollama")
    key = parsed.get("LLM_API_KEY", "").strip().strip('"').strip("'")
    if not key or key == "sk-your-key-here":
        return _fail(
            "LLM_API_KEY",
            f"not set, or still the .env.example placeholder. Set a real key for {provider}.",
        )
    if provider == "anthropic":
        result = llm_lib.validate_anthropic_key(key)
        return _ok("LLM_API_KEY", "Anthropic accepts the key") if result.ok else _fail("LLM_API_KEY", result.detail)
    if provider != "openai" or parsed.get("LLM_BASE_URL", "").strip():
        return _warn("LLM_API_KEY", f"set, but not checked: {provider} with its own address.")
    result = llm_lib.validate_openai_key(key)
    if not result.ok:
        return _fail("LLM_API_KEY", result.detail)
    return _ok("LLM_API_KEY", "OpenAI accepts the key")


def check_backend_health() -> CheckResult:
    report = api_client.health_report()
    if report is None:
        return _fail(
            "backend /health",
            "not reachable. Run `make dev` or `docker compose up -d backend-api`.",
        )
    # "disabled" means switched off on purpose (the Lite profile). Only a
    # service that is switched on and does not answer is a problem.
    broken = sorted(name for name, state in report.get("services", {}).items() if state == "unavailable")
    if report.get("healthy") is False:
        return _fail("backend /health", "not healthy: " + (", ".join(broken) or "see /health"))
    if broken:
        return _warn("backend /health", "answers, but not available: " + ", ".join(broken))
    return _ok("backend /health", "healthy on :8000")


def check_model() -> CheckResult | None:
    """Providers switch models off. Older servers do not say when."""
    ends = (api_client.health_report() or {}).get("model_ends")
    if not ends:
        return None
    change = how_to_change(ends)
    if ends["on"] <= date.today().isoformat():
        return _fail("model", f"{ends['model']} was switched off on {ends['on']}. Nothing is learned. {change}")
    return _warn("model", f"{ends['model']} is switched off on {ends['on']}. {change}")


def check_trained_model() -> CheckResult | None:
    """A knowledge base may answer with a trained model, which ends with the model it was made from."""
    ends = (api_client.health_report() or {}).get("trained_model_ends")
    if not ends:
        return None
    over = ends["on"] <= date.today().isoformat()
    detail = (
        f"a knowledge base answers with a model trained from {ends['from']}, which "
        f"{'was' if over else 'is'} switched off on {ends['on']}. {how_to_leave_trained()}"
    )
    return (_fail if over else _warn)("trained model", detail)


def _said(response: httpx.Response) -> str:
    try:
        return str(response.json()["detail"])
    except (ValueError, KeyError, TypeError):
        return f"the server answered {response.status_code}"


def check_disk(folder: Path) -> CheckResult | None:
    """Neo4j stops for good when it cannot write, so this has to be said before."""
    free = shutil.disk_usage(folder).free / 1024**3
    if free >= _ENOUGH_DISK_GB:
        return None
    return _warn("disk", f"only {free:.1f} GB free. The database stops when the disk is full. Make space.")


def check_login() -> CheckResult:
    """Auth is always on since 0.5, so a working key is part of a working install."""
    if not config_lib.api_key():
        return _warn("API key", "not logged in. Run `spaider login`.")
    try:
        response = httpx.get(f"{config_lib.api_base()}/auth/whoami", headers=client_headers(), timeout=5)
    except httpx.HTTPError as exc:
        return _warn("API key", f"could not check it: {type(exc).__name__}")
    if response.status_code >= 500:
        return _warn("API key", f"could not check it: {_said(response)}")
    if response.status_code != 200:
        return _fail("API key", "rejected by the server. Run `spaider login` with a current key.")
    who = response.json()
    return _ok("API key", f"{who.get('name') or who.get('id')} ({who.get('org_role')})")


def check_embedding_dimensions() -> CheckResult:
    """Flag a graph whose vectors don't match EMBEDDING_DIMENSIONS.

    A mismatch (e.g. 768-dim Ollama data left behind after switching to a
    1536-dim OpenAI model) can't live in the vector index and silently degrades
    semantic search — so it's a failure, not a warning.
    """
    report = api_client.embedding_health()
    if report is None:
        return _warn("embedding dimensions", "skipped: backend not reachable.")
    if report.get("error"):
        return _warn("embedding dimensions", f"could not check: {report['error']}")
    expected = report.get("expected_dims")
    present = report.get("present_dims") or []
    if not present:
        return _ok("embedding dimensions", f"no embeddings yet; will use {expected}-dim.")
    if report.get("consistent"):
        return _ok(
            "embedding dimensions",
            f"all {expected}-dim — matches EMBEDDING_DIMENSIONS.",
        )
    return _fail(
        "embedding dimensions",
        f"graph has {present}-dim vectors but EMBEDDING_DIMENSIONS={expected}; "
        f"vector search degrades. Re-seed the agent(s) at {expected}-dim, or "
        f"revert EMBEDDING_DIMENSIONS.",
    )


def _legacy_server_names(home: Path) -> list[str]:
    """Servers in ~/.claude/.mcp.json, a file older versions wrote and Claude Code never reads."""
    path = home / ".claude" / ".mcp.json"
    try:
        servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}
    except (OSError, ValueError, AttributeError):
        return []
    return sorted(servers) if isinstance(servers, dict) else []


def check_mcp_config(home: Path | None = None) -> CheckResult:
    home = home or Path.home()
    path = home / ".claude.json"
    stale = _legacy_server_names(home)
    if not path.exists():
        if stale:
            return _warn(
                "~/.claude.json",
                f"no user-scope servers, and {len(stale)} entries sit in ~/.claude/.mcp.json, which Claude "
                "Code does not read. Run `spaider mcp migrate`.",
            )
        return _warn("~/.claude.json", "no Claude Code MCP config yet. Run `spaider mcp install`.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return _fail("~/.claude.json", f"malformed JSON: {exc}")
    servers = (data.get("mcpServers") or {}) if isinstance(data, dict) else {}
    if "spaider" not in servers:
        if "spaider" in stale:
            return _warn(
                "~/.claude.json",
                "the SpAIder entry is in ~/.claude/.mcp.json, which Claude Code does not read. "
                "Run `spaider mcp migrate`.",
            )
        return _warn("~/.claude.json", "no SpAIder user-scope entry. Run `spaider mcp install`.")
    entry = servers.get("spaider")
    if isinstance(entry, dict) and "type" not in entry and "url" in entry:
        return _warn(
            "~/.claude.json",
            "the SpAIder entry has a url but no type, so Claude Code skips it. Run `spaider mcp migrate`.",
        )
    if stale:
        return _warn(
            "~/.claude.json",
            f"SpAIder entry present, but ~/.claude/.mcp.json still holds {len(stale)} entries that Claude Code "
            "does not read. Run `spaider mcp migrate`.",
        )
    return _ok("~/.claude.json", "SpAIder entry present")


def check_skill_file(home: Path | None = None) -> CheckResult:
    home = home or Path.home()
    label = "~/.claude/skills/spaider/SKILL.md"
    path = home / ".claude" / "skills" / "spaider" / "SKILL.md"
    if not path.exists():
        if (home / ".claude" / "skills" / "spaider.md").exists():
            return _warn(
                label,
                "the skill is at ~/.claude/skills/spaider.md, a path Claude Code does not load. "
                "Run `spaider mcp migrate`.",
            )
        return _warn(label, "skill not installed. Run `spaider mcp install`.")
    body = path.read_text(encoding="utf-8")
    missing_tools = [
        t for t in ("spaider.query", "spaider.feedback", "spaider.recall", "spaider.remember") if t not in body
    ]
    if missing_tools:
        return _warn(label, f"out of date (no {', '.join(missing_tools)}). Run `spaider mcp skill`.")
    return _ok(label, "loaded by Claude Code at session start")


# Files in a repo that older versions, or a hand edit, may have put a literal key into.
_REPO_FILES = (
    ".mcp.json",
    ".cursor/mcp.json",
    ".vscode/mcp.json",
    "opencode.json",
    "opencode.jsonc",
    ".codex/config.toml",
    ".gemini/settings.json",
    ".cursorrules",
    "AGENTS.md",
)


def _entry_of(path: Path, target: clients_lib.Target) -> dict | None:
    """SpAIder's entry in ``path``, or None. Comments are fine: this only reads."""
    try:
        if target.fmt == "toml":
            return (tomllib.loads(path.read_text(encoding="utf-8")).get("mcp_servers") or {}).get("spaider")
        data, _ = clients_lib.load_json_config(path)
    except (OSError, ValueError, mcp_lib.MalformedConfigError):
        return None
    return (data.get(target.container) or {}).get("spaider")


def _key_kind(entry: dict) -> str:
    text = json.dumps(entry)
    if clients_lib.holds_key(text):
        return "literal key"
    if "bearer_token_env_var" in entry or "${env:" in text or "{env:" in text:
        return "env reference"
    if "${input:" in text:
        return "password prompt"
    return "no key found"


def _url_of(entry: dict) -> str:
    for field in ("url", "httpUrl", "serverUrl"):
        if isinstance(entry.get(field), str):
            return entry[field]
    return next((a for a in entry.get("args", []) if isinstance(a, str) and a.startswith("http")), "?")


def _shown(path: Path, home: Path, root: Path) -> Path:
    if root in path.parents:
        return path.relative_to(root)
    return Path("~") / path.relative_to(home) if home in path.parents else path


def _skill_row(spec: clients_lib.ClientSpec, name: str, home: Path, root: Path) -> tuple[str, str] | None:
    """``(status, detail)`` for the skill of a connected client, or None when it has no skills folder."""
    base_of = {"user": home, "project": root}
    reads = {"user": spec.skill_user, "project": spec.skill_project}
    if not any(reads.values()):
        return None
    packaged = mcp_lib.read_packaged_skill()
    found = [
        skills_lib.skill_path(base_of[scope], folder)
        for scope in ("user", "project")
        for folder in reads[scope]
        if skills_lib.skill_path(base_of[scope], folder).exists()
    ]
    if not found:
        return "warn", f"skill: missing, run `spaider mcp install --for {name}`"
    if any(path.read_text(encoding="utf-8") != packaged for path in found):
        return "warn", "skill: out of date, run `spaider mcp skill`"
    return "ok", f"skill: current ({_shown(found[0].parent.parent, home, root)})"


def check_clients(home: Path | None = None, repo: Path | None = None) -> list[CheckResult]:
    """One row per client other than Claude Code that has a SpAIder entry: where it points, how it holds the
    key, and whether its skill is there and current. A literal key in a repo file is a warning. A client that is
    installed but not connected gets an informational row."""
    home = home or Path.home()
    root = mcp_lib.project_roots(repo or Path.cwd())[0]
    present = clients_lib.detected(home)
    results: list[CheckResult] = []
    for name, spec in clients_lib.REGISTRY.items():
        if name == "claude-code":  # has its own rows above
            continue
        parts: list[str] = []
        status = "ok"
        for scope, target in (("user", spec.user), ("project", spec.project)):
            path = target.path(home, root) if target else None
            entry = _entry_of(path, target) if path and path.exists() else None
            if entry is None:
                continue
            kind = _key_kind(entry)
            parts.append(f"{scope}: {_shown(path, home, root)} -> {_url_of(entry)} ({kind})")
            if kind == "literal key" and root in path.parents:
                status = "warn"
                parts.append("a literal key in a repo file: run `spaider mcp install --scope project` and rotate it")
        if not parts:
            if name in present:
                results.append(_ok(spec.label, f"installed, not connected (optional: `spaider mcp add {name}`)"))
            continue
        skill = _skill_row(spec, name, home, root)
        if skill is not None:
            parts.append(skill[1])
            status = "warn" if "warn" in (status, skill[0]) else "ok"
        results.append(CheckResult(spec.label, status, "; ".join(parts)))
    return results


def check_repo_keys(repo: Path | None = None) -> CheckResult:
    """A literal SpAIder key anywhere in the repo's client files. Names only, never the key."""
    root = mcp_lib.project_roots(repo or Path.cwd())[0]
    leaks = []
    for relative in _REPO_FILES:
        path = root / relative
        try:
            if path.is_file() and clients_lib.holds_key(path.read_text(encoding="utf-8", errors="replace")):
                leaks.append(relative)
        except OSError:
            continue
    if leaks:
        return _warn(
            "keys in the repo",
            f"a literal SpAIder key is in {', '.join(leaks)}. Move it with `spaider mcp install --scope project`, "
            "then rotate it with `spaider mcp install --rotate-key`.",
        )
    return _ok("keys in the repo", "no literal SpAIder key in the client files of this repo")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run(
    repo: Path = typer.Option(
        Path.cwd(),
        "--repo",
        help="Path to the SpAIder checkout. Defaults to the current directory.",
    ),
) -> None:
    """Run every check and print a status table."""
    results: list[CheckResult] = []

    without_docker = native_lib.installed() and not (repo / ".env").exists()
    if without_docker:
        results.append(check_native())
        if (at_login := check_login_start()) is not None:
            results.append(at_login)
    else:
        results.extend(check_docker())
    settings = native_lib.home() if without_docker else repo
    results.append(check_env_file(settings))
    results.append(check_llm_key(settings))
    if (disk := check_disk(settings)) is not None:
        results.append(disk)
    results.append(check_backend_health())
    if (model := check_model()) is not None:
        results.append(model)
    if (trained := check_trained_model()) is not None:
        results.append(trained)
    results.append(check_login())
    results.append(check_embedding_dimensions())
    results.append(check_mcp_config())
    results.append(check_skill_file())
    results.extend(check_clients(repo=repo))
    results.append(check_repo_keys(repo))

    table = Table(title="SpAIder doctor", header_style="bold cyan")
    table.add_column("Check")
    table.add_column("Status", justify="center")
    table.add_column("Detail", overflow="fold")
    icon = {"ok": "[green]✓[/]", "warn": "[yellow]⚠[/]", "fail": "[red]✗[/]"}
    for r in results:
        table.add_row(r.name, icon[r.status], r.detail)
    console.print(table)

    failures = [r for r in results if r.status == "fail"]
    warnings = [r for r in results if r.status == "warn"]
    if failures:
        console.print(
            f"\n[red]{len(failures)} failure(s)[/] — fix the rows above and re-run "
            "[bold]spaider doctor[/]."
        )
        raise typer.Exit(code=1)
    if warnings:
        console.print(
            f"\n[yellow]{len(warnings)} warning(s)[/] — non-blocking, but worth addressing."
        )
        raise typer.Exit(code=0)
    console.print("\n[bold green]All clear.[/] SpAIder is ready.")
