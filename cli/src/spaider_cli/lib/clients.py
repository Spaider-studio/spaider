"""The MCP clients SpAIder connects to, declared once.

Every client is one :class:`ClientSpec`: where it reads MCP servers from (user level and project
level), what an entry looks like, how the API key may be stored there, where it loads skills from,
and how to detect it. ``spaider mcp install`` and ``spaider mcp add`` are thin entry points over this
registry, so a path or a format is fixed in exactly one place.

Where a key may live (enforced by the tests, for every client and scope):

* A literal key goes only into a **user-level** file (in the home folder, mode 0600), never into a
  file inside a repository.
* A **project-level** file gets a reference, or nothing: ``${env:...}`` for Cursor, ``{env:...}`` for
  opencode, a password prompt (``inputs``) for VS Code, ``bearer_token_env_var`` for Codex. The key
  itself is kept in ``~/.spaider/env/<client>.env`` (0600) for the user to source.
* A key is never an argument of a subprocess, and never printed. A bridge such as ``mcp-remote`` gets
  it through ``env``.

A client whose format or location is not confirmed by its current official documentation is not
written to. The result carries the exact snippet (with a placeholder for the key) and a manual step.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from spaider_cli.lib import mcp as mcp_lib

ENV_VAR = "SPAIDER_MCP_KEY"  # not SPAIDER_API_KEY: the CLI itself reads that one as its login key
PROMPT_ID = "spaider-api-key"
SERVER = "spaider"
PLACEHOLDER = "<your SpAIder API key>"
_BEARER_KEY = re.compile(r"Bearer\s+(?:sk|ss)-[\w-]{6,}")


# ---------------------------------------------------------------------------
# Entries. ``key`` is the literal key, or None for the client's reference form.
# ---------------------------------------------------------------------------


def _auth(key: str | None, reference: str) -> str:
    return f"Bearer {key}" if key is not None else f"Bearer {reference}"


def _headers(client: str, key: str | None, reference: str) -> dict[str, str]:
    """The key, and which client this is: what it writes says so. Not every client names itself."""
    return {"Authorization": _auth(key, reference), mcp_lib.CLIENT_HEADER: client}


def _cursor(url: str, key: str | None) -> dict[str, Any]:
    return {"url": url, "headers": _headers("cursor", key, "${env:" + ENV_VAR + "}")}


def _opencode(url: str, key: str | None) -> dict[str, Any]:
    return {
        "type": "remote",
        "url": url,
        "enabled": True,
        "headers": _headers("opencode", key, "{env:" + ENV_VAR + "}"),
    }


def _vscode(url: str, key: str | None) -> dict[str, Any]:
    return {"type": "http", "url": url, "headers": _headers("vscode", key, "${input:" + PROMPT_ID + "}")}


def _gemini(url: str, key: str | None) -> dict[str, Any]:
    return {"httpUrl": url, "headers": _headers("gemini", key, PLACEHOLDER)}


def _bridge(url: str, key: str | None) -> dict[str, Any]:
    """For clients that only start local processes: the header travels in ``env``, not in ``args``."""
    return {
        "command": "npx",
        "args": [
            "-y", "mcp-remote", url,
            "--header", "Authorization:${AUTH_HEADER}",
            "--header", f"{mcp_lib.CLIENT_HEADER}:claude-desktop",
        ],
        "env": {"AUTH_HEADER": _auth(key, PLACEHOLDER)},
    }


def _zed(url: str, key: str | None) -> dict[str, Any]:
    return {"url": url, "headers": _headers("zed", key, PLACEHOLDER)}


def _windsurf(url: str, key: str | None) -> dict[str, Any]:
    return {"serverUrl": url, "headers": _headers("windsurf", key, PLACEHOLDER)}


def _snippet(entry: dict[str, Any], container: str) -> str:
    return json.dumps({container: {SERVER: entry}}, indent=2)


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    """One file a client reads MCP servers from, at one scope."""

    path: Callable[[Path, Path], Path]  # (home, project root) -> file
    container: str  # the key that holds the servers ("" for TOML, which uses a marked block)
    entry: Callable[[str, str | None], dict[str, Any]]
    reference: str | None = None  # None: a literal key. "env" or "prompt": the file holds no key.
    fmt: str = "json"  # "json" or "toml"


@dataclass(frozen=True)
class ClientSpec:
    id: str
    label: str
    detect: Callable[[Path], bool]  # home -> does this client look installed here
    user: Target | None = None
    project: Target | None = None
    # Folders (relative to the home folder, and to the repo root) the client loads skills from.
    skill_user: tuple[str, ...] = ()
    skill_project: tuple[str, ...] = ()
    # How to connect by hand where nothing is written: (scope, url) -> the step and the snippet.
    manual: Callable[[str, str], str] | None = None
    # Older guidance this CLI wrote into a rules file; it moves out once the client has the skill.
    guidance: str = ""  # "agents-md" or "cursorrules"


def _on_path(binary: str) -> bool:
    return shutil.which(binary) is not None


def _claude_desktop_path(home: Path, _root: Path) -> Path:
    system = platform.system()
    if system == "Darwin":
        return home / "Library/Application Support/Claude/claude_desktop_config.json"
    if system == "Windows":
        return Path(os.environ.get("APPDATA", home)) / "Claude/claude_desktop_config.json"
    return home / ".config/Claude/claude_desktop_config.json"


def _manual_windsurf(scope: str, url: str) -> str:
    return (
        "Windsurf's documentation now lives with Devin Local and no longer describes this file format, so "
        "nothing is written. Add the server in Windsurf's MCP settings, for example:\n"
        + _snippet(_windsurf(url, None), "mcpServers")
    )


def _manual_zed(scope: str, url: str) -> str:
    return (
        "Zed's documentation does not say where settings.json is on every system, whether it may hold comments "
        "or whether variables are substituted, so nothing is written. Run `zed: open settings file` and add:\n"
        + _snippet(_zed(url, None), "context_servers")
    )


def _manual_vscode(scope: str, url: str) -> str:
    inputs = [{"type": "promptString", "id": PROMPT_ID, "description": "SpAIder API key", "password": True}]
    return (
        "VS Code's documentation does not give the path of the user-level mcp.json, so nothing is written there. "
        "Run `MCP: Open User Configuration` and add (VS Code asks for the key once and stores it):\n"
        + json.dumps({"servers": {SERVER: _vscode(url, None)}, "inputs": inputs}, indent=2)
    )


def _manual_gemini(scope: str, url: str) -> str:
    return (
        "Gemini CLI documents variable expansion only for the `env` block of a server, not for headers, so a "
        "project file would need the literal key. Nothing is written to the repo. Use the user-level file "
        "(`--scope user`), or add this to .gemini/settings.json yourself and keep that file out of git:\n"
        + _snippet(_gemini(url, None), "mcpServers")
    )


REGISTRY: dict[str, ClientSpec] = {
    "claude-code": ClientSpec(
        id="claude-code",
        label="Claude Code",
        detect=lambda home: _on_path("claude") or (home / ".claude").exists(),
        # Written by the Claude Code adapter in lib/mcp.py: user scope in ~/.claude.json, project scope in
        # the private local scope. Both hold the key outside the repo.
        skill_user=(".claude/skills",),
        skill_project=(".claude/skills",),
    ),
    "claude-desktop": ClientSpec(
        id="claude-desktop",
        label="Claude Desktop",
        detect=lambda home: _claude_desktop_path(home, home).parent.exists(),
        user=Target(_claude_desktop_path, "mcpServers", _bridge),
    ),
    "cursor": ClientSpec(
        id="cursor",
        label="Cursor",
        detect=lambda home: (home / ".cursor").exists() or _on_path("cursor"),
        user=Target(lambda home, root: home / ".cursor/mcp.json", "mcpServers", _cursor),
        project=Target(lambda home, root: root / ".cursor/mcp.json", "mcpServers", _cursor, reference="env"),
        skill_user=(".agents/skills", ".cursor/skills", ".claude/skills", ".codex/skills"),
        skill_project=(".agents/skills", ".cursor/skills", ".claude/skills", ".codex/skills"),
        guidance="cursorrules",
    ),
    "vscode": ClientSpec(
        id="vscode",
        label="VS Code",
        detect=lambda home: _on_path("code") or (home / ".vscode").exists(),
        project=Target(lambda home, root: root / ".vscode/mcp.json", "servers", _vscode, reference="prompt"),
        skill_user=(".copilot/skills", ".claude/skills", ".agents/skills"),
        skill_project=(".github/skills", ".claude/skills", ".agents/skills"),
        manual=_manual_vscode,
    ),
    "windsurf": ClientSpec(
        id="windsurf",
        label="Windsurf",
        detect=lambda home: (home / ".codeium/windsurf").exists() or _on_path("windsurf"),
        manual=_manual_windsurf,
    ),
    "zed": ClientSpec(
        id="zed",
        label="Zed",
        detect=lambda home: (home / ".config/zed").exists() or _on_path("zed"),
        manual=_manual_zed,
    ),
    "opencode": ClientSpec(
        id="opencode",
        label="opencode",
        detect=lambda home: _on_path("opencode") or (home / ".config/opencode").exists(),
        user=Target(lambda home, root: home / ".config/opencode/opencode.json", "mcp", _opencode),
        project=Target(lambda home, root: root / "opencode.json", "mcp", _opencode, reference="env"),
        skill_user=(".config/opencode/skills", ".claude/skills", ".agents/skills"),
        skill_project=(".opencode/skills", ".claude/skills", ".agents/skills"),
        guidance="agents-md",
    ),
    "codex": ClientSpec(
        id="codex",
        label="Codex",
        detect=lambda home: _on_path("codex") or (home / ".codex").exists(),
        user=Target(lambda home, root: home / ".codex/config.toml", "", lambda url, key: {}, fmt="toml"),
        project=Target(
            lambda home, root: root / ".codex/config.toml", "", lambda url, key: {}, reference="env", fmt="toml"
        ),
        skill_user=(".agents/skills",),
        skill_project=(".agents/skills",),
    ),
    "gemini": ClientSpec(
        id="gemini",
        label="Gemini CLI",
        detect=lambda home: _on_path("gemini") or (home / ".gemini").exists(),
        user=Target(lambda home, root: home / ".gemini/settings.json", "mcpServers", _gemini),
        skill_user=(".gemini/skills", ".agents/skills"),
        skill_project=(".gemini/skills", ".agents/skills"),
        manual=_manual_gemini,
    ),
}
SUPPORTED = sorted(REGISTRY)


def detected(home: Path | None = None) -> list[str]:
    """The clients that look installed on this machine."""
    home = home or Path.home()
    return [name for name, spec in REGISTRY.items() if spec.detect(home)]


# ---------------------------------------------------------------------------
# Reading and writing a client's file
# ---------------------------------------------------------------------------


def strip_jsonc(text: str) -> str:
    """``text`` without comments and trailing commas, string contents untouched. Only to classify a file."""
    out: list[str] = []
    i, n, in_string = 0, len(text), False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\":
                out.append(text[i + 1 : i + 2])
                i += 2
                continue
            in_string = c != '"'
            i += 1
        elif c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def load_json_config(path: Path) -> tuple[dict[str, Any], str]:
    """``(data, kind)``: kind is ``"json"`` or ``"jsonc"`` (comments or trailing commas, never rewritten)."""
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return {}, "json"
    text = path.read_text(encoding="utf-8")
    for kind, candidate in (("json", text), ("jsonc", strip_jsonc(text))):
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data, kind
        break
    raise mcp_lib.MalformedConfigError(f"existing {path} is not valid JSON: move it aside and re-run.")


def holds_key(text: str) -> bool:
    """True when ``text`` contains a literal SpAIder bearer key."""
    return bool(_BEARER_KEY.search(text))


def inside_work_tree(path: Path) -> bool:
    folder = path.parent
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return mcp_lib._git(folder, "rev-parse", "--is-inside-work-tree") == "true"


def _backup(path: Path, home: Path) -> Path | None:
    """Back up ``path``. A file in a repo that holds a key is backed up outside the repo, privately."""
    if not path.exists():
        return None
    leaky = holds_key(path.read_text(encoding="utf-8", errors="replace")) and inside_work_tree(path)
    return mcp_lib.backup_if_exists(path, home / ".spaider" / "backups" if leaky else None)


def write_env_file(client: str, key: str, home: Path) -> Path:
    """``~/.spaider/env/<client>.env`` (0600): the key that a reference in a project file points at."""
    folder = home / ".spaider" / "env"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    path = folder / f"{client}.env"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f"export {ENV_VAR}='{key}'\n")
    os.chmod(path, 0o600)
    return path


@dataclass
class Result:
    """What one client's setup did. Never holds a key."""

    client: str
    label: str
    scope: str
    config_path: Path | None = None
    method: str = "file"  # "file", "claude-cli" or "manual"
    backup: Path | None = None
    reference: str | None = None  # "env", "prompt" or None for a literal key in a private file
    env_file: Path | None = None
    manual: str | None = None
    migration: mcp_lib.MigrationReport | None = None
    notes: list[str] = field(default_factory=list)


def _manual_result(spec: ClientSpec, scope: str, url: str, key: str, home: Path) -> Result:
    """Nothing is written. The snippet carries a placeholder, and the key waits in a private file."""
    if spec.manual is not None:
        text = spec.manual(scope, url)
    else:
        other = "user" if scope == "project" else "project"
        text = f"{spec.label} has no {scope}-level MCP file this CLI knows of. Try --scope {other}."
    return Result(spec.id, spec.label, scope, method="manual", manual=text, env_file=write_env_file(spec.id, key, home))


# ---- JSON clients -----------------------------------------------------------------------------


def _install_json(spec: ClientSpec, target: Target, url: str, key: str, scope: str, home: Path, root: Path) -> Result:
    path = target.path(home, root)
    result = Result(spec.id, spec.label, scope, config_path=path, reference=target.reference)
    data, kind = load_json_config(path)
    literal = None if target.reference else key
    if kind == "jsonc":
        # Rewriting would delete the user's comments, so the file is left alone.
        shown = target.entry(url, None if target.reference else PLACEHOLDER)
        result.method, result.config_path = "manual", None
        result.manual = f"{path} has comments, which a rewrite would delete, so it is left alone. Add by hand:\n"
        result.manual += _snippet(shown, target.container)
        result.env_file = write_env_file(spec.id, key, home)
        return result
    data.setdefault(target.container, {})[SERVER] = target.entry(url, literal)
    if target.reference == "prompt":
        inputs = [i for i in data.get("inputs", []) if not (isinstance(i, dict) and i.get("id") == PROMPT_ID)]
        inputs.append({"type": "promptString", "id": PROMPT_ID, "description": "SpAIder API key", "password": True})
        data["inputs"] = inputs
    result.backup = _backup(path, home)
    mcp_lib.atomic_write_json(path, data)
    if target.reference is None:
        os.chmod(path, 0o600)  # a user-level file holds the key
    else:  # a reference: the key waits in a private file, for the environment or for the password prompt
        result.env_file = write_env_file(spec.id, key, home)
    return result


# ---- Codex (TOML) -----------------------------------------------------------------------------

_MARK_START = "# spaider:start (managed by `spaider mcp add`)"
_MARK_END = "# spaider:end"


def _codex_block(url: str, key: str | None) -> str:
    client = f'"{mcp_lib.CLIENT_HEADER}" = "codex"'
    if key is None:
        auth = f"bearer_token_env_var = {json.dumps(ENV_VAR)}\nhttp_headers = {{ {client} }}\n"
    else:
        auth = f"http_headers = {{ Authorization = {json.dumps('Bearer ' + key)}, {client} }}\n"
    return f"{_MARK_START}\n[mcp_servers.{SERVER}]\nurl = {json.dumps(url)}\n{auth}{_MARK_END}\n"


def _without_block(text: str) -> str:
    if _MARK_START not in text:
        return text
    before = text.split(_MARK_START)[0]
    after = text.split(_MARK_END, 1)[1] if _MARK_END in text else ""
    return before + after.lstrip("\n")


def _install_codex(spec: ClientSpec, target: Target, url: str, key: str, scope: str, home: Path, root: Path) -> Result:
    """Native streamable HTTP. Replaces SpAIder's own block, which older versions wrote as an ``npx`` bridge
    with the key in its arguments, and leaves everything else in the file alone."""
    path = target.path(home, root)
    result = Result(spec.id, spec.label, scope, config_path=path, reference=target.reference)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    rest = _without_block(existing)
    try:
        defined = SERVER in (tomllib.loads(rest).get("mcp_servers") or {})
    except tomllib.TOMLDecodeError as exc:
        raise mcp_lib.MalformedConfigError(f"existing {path} is not valid TOML: {exc}") from exc
    literal = None if target.reference else key
    if defined:
        result.method, result.config_path = "manual", None
        result.manual = (
            f"{path} already defines [mcp_servers.{SERVER}] outside the block this CLI manages, so it is left "
            "alone. Replace that table by hand with:\n" + _codex_block(url, None if target.reference else PLACEHOLDER)
        )
        result.env_file = write_env_file(spec.id, key, home)
        return result
    new = (rest.rstrip("\n") + "\n\n" if rest.strip() else "") + _codex_block(url, literal)
    tomllib.loads(new)  # what is written must parse
    result.backup = _backup(path, home)
    mcp_lib.atomic_write_text(path, new)
    if target.reference is None:
        os.chmod(path, 0o600)
    else:
        result.env_file = write_env_file(spec.id, key, home)
    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def install(
    client: str,
    url: str,
    key: str,
    *,
    scope: str = "user",
    home: Path | None = None,
    cwd: Path | None = None,
    use_claude_cli: bool | None = None,
    server_name: str = SERVER,
) -> Result:
    """Connect one client. ``scope`` is ``"user"`` (a literal key in a private file) or ``"project"``
    (references only; the key goes to ``~/.spaider/env``)."""
    spec = REGISTRY[client]
    home = home or Path.home()
    here = cwd or Path.cwd()
    if client == "claude-code":
        migration = mcp_lib.migrate_claude_code(
            scope=scope, home=home, project_root=here, skill=False, use_claude_cli=use_claude_cli
        )
        paths = mcp_lib.claude_code_paths(scope=scope, home=home, project_root=here)
        backup = mcp_lib.backup_if_exists(paths.mcp_config)
        method = mcp_lib.write_claude_code_server(
            name=server_name,
            entry=mcp_lib._spaider_server_entry(url, key),
            home=home,
            project=paths.mcp_project,
            use_claude_cli=use_claude_cli,
        )
        return Result(
            client, spec.label, scope, config_path=paths.mcp_config, method=method, backup=backup, migration=migration
        )
    target = spec.project if scope == "project" else spec.user
    if target is None:
        return _manual_result(spec, scope, url, key, home)
    root = mcp_lib.project_roots(here)[0] if scope == "project" else here
    if target.fmt == "toml":
        return _install_codex(spec, target, url, key, scope, home, root)
    return _install_json(spec, target, url, key, scope, home, root)
