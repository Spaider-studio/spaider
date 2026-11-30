"""MCP client config + skill file management for ``spaider mcp install``.

Writes two things side-by-side for the chosen client:

1. The MCP server config. For Claude Code that is ``~/.claude.json``, either
   top-level (user scope) or under ``projects[<repo>]`` (Claude Code's private
   local scope, for ``--scope project``), written through ``claude mcp add-json``
   when the ``claude`` binary can be used. The key never goes into the repo, and
   never onto a command line. Non-destructive: every other server and key the
   user already has is preserved.
2. The skill (e.g. ``~/.claude/skills/spaider/SKILL.md``): the agent-side
   instruction set lifted from this package's ``skills/claude_code.md``. Claude
   Code loads a skill only from ``skills/<name>/SKILL.md``.

Both writes are atomic (temp file + rename) and any pre-existing file is
backed up with a timestamp suffix so the user can recover.
"""
from __future__ import annotations

import importlib.resources
import json
import os
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Client config locations
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ClientPaths:
    """Resolved filesystem locations for one MCP client install."""

    name: str
    mcp_config: Path
    skill_file: Path | None  # None means no skill-file slot for this client
    # Claude Code local scope: the key under ``projects`` in ``~/.claude.json``. None = user scope.
    mcp_project: str | None = None
    # Where earlier versions of this CLI wrote the same things.
    legacy_mcp_config: Path | None = None
    legacy_skill_file: Path | None = None
    # True when the legacy MCP config is shared with other tools, so only SpAIder's own
    # entries move out of it (the repo's .mcp.json). False moves every entry.
    legacy_spaider_only: bool = False


def _git(path: Path, *args: str) -> str | None:
    """Output of ``git <args>`` run in ``path``, or None when git is missing, fails or says nothing."""
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args], capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None


def project_roots(start: Path) -> tuple[Path, Path]:
    """``(where the repo's files are, the key Claude Code files its local-scope settings under)``.

    Claude Code identifies a project by its git root, wherever in the repo you stand, and
    every worktree of a repo by the main working tree. Outside git it is the directory
    itself. Symlinks are followed. An entry under any other key is one Claude Code never
    finds. The first path is the working tree you are in: the skill and a stale
    ``.mcp.json`` live there, and for a worktree that is not the main tree.
    """
    here = start.resolve()
    top = _git(here, "rev-parse", "--show-toplevel")
    if top is None:
        return here, here
    work = Path(top).resolve()
    common = _git(here, "rev-parse", "--git-common-dir")
    if common:
        common_dir = Path(common)
        common_dir = (common_dir if common_dir.is_absolute() else here / common_dir).resolve()
        # <main>/.git is shared by a repo's worktrees; a submodule's lives elsewhere and keeps its own root.
        if common_dir.name == ".git" and common_dir.parent != work:
            return work, common_dir.parent
    return work, work


def claude_code_paths(
    *,
    scope: str = "user",
    home: Path | None = None,
    project_root: Path | None = None,
) -> ClientPaths:
    """Paths for the Claude Code MCP client.

    ``scope="user"`` (default) targets the global config that every project
    sees, one agent memory everywhere: MCP servers live in ``~/.claude.json``
    under ``mcpServers`` and the skill at ``~/.claude/skills/spaider/SKILL.md``.
    ``scope="project"`` targets the current repo so it can use its own agent
    memory, overriding the global one. The server goes to Claude Code's *local*
    scope (``~/.claude.json`` under ``projects[<root>]``): private to this user
    and this repo, so the bearer token is never in a file that gets committed.
    The skill holds no secret and goes to ``<root>/.claude/skills/spaider/SKILL.md``.
    ``<root>`` is the repo the directory belongs to, not the directory itself (see
    :func:`project_roots`), so running this from a subdirectory or a worktree works.

    The ``legacy_*`` paths are where versions up to 0.2.1 wrote. Claude Code
    never read the user-scope ones. The repo's ``.mcp.json`` was read, but it put
    the key in a file meant to be committed, so SpAIder's entries move out of it.
    """
    home = home or Path.home()
    if scope == "project":
        root, project_key = project_roots(project_root or Path.cwd())
        return ClientPaths(
            name="claude-code",
            mcp_config=home / ".claude.json",
            mcp_project=str(project_key),
            skill_file=root / ".claude" / "skills" / "spaider" / "SKILL.md",
            legacy_mcp_config=root / ".mcp.json",
            legacy_skill_file=root / ".claude" / "skills" / "spaider.md",
            legacy_spaider_only=True,
        )
    return ClientPaths(
        name="claude-code",
        mcp_config=home / ".claude.json",
        skill_file=home / ".claude" / "skills" / "spaider" / "SKILL.md",
        legacy_mcp_config=home / ".claude" / ".mcp.json",
        legacy_skill_file=home / ".claude" / "skills" / "spaider.md",
    )


def opencode_paths(
    *,
    scope: str = "user",
    home: Path | None = None,
    project_root: Path | None = None,
) -> ClientPaths:
    """Paths for OpenCode.

    OpenCode reads MCP servers from ``opencode.json``: globally at
    ``~/.config/opencode/opencode.json`` (``scope="user"``, default) or
    per-project at ``<root>/opencode.json`` (``scope="project"``). Agent
    guidance goes in ``AGENTS.md`` (the project root for project scope, the
    global config dir otherwise).
    """
    if scope == "project":
        root = project_root or Path.cwd()
        return ClientPaths(
            name="opencode",
            mcp_config=root / "opencode.json",
            skill_file=root / "AGENTS.md",
        )
    home = home or Path.home()
    cfg_dir = home / ".config" / "opencode"
    return ClientPaths(
        name="opencode",
        mcp_config=cfg_dir / "opencode.json",
        skill_file=cfg_dir / "AGENTS.md",
    )


def cursor_paths(project_root: Path) -> ClientPaths:
    """Paths for Cursor (per-project ``.cursorrules``).

    Cursor's MCP support is project-scoped via ``.cursorrules``; we treat that
    file as both the "config" surface and the "skill" surface — they're not
    separate concepts in Cursor's mental model.
    """
    return ClientPaths(
        name="cursor",
        mcp_config=project_root / ".cursorrules",
        skill_file=None,  # the same file carries the rules; no second file
    )


# ---------------------------------------------------------------------------
# Skill content
# ---------------------------------------------------------------------------


def read_packaged_skill(filename: str = "claude_code.md") -> str:
    """Load a skill file shipped inside the wheel as package data."""
    skill = importlib.resources.files("spaider_cli.skills").joinpath(filename)
    return skill.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# MCP config merge
# ---------------------------------------------------------------------------


def _spaider_server_entry(url: str, api_key: str) -> dict[str, Any]:
    """The mcpServers block that we add for SpAIder.

    ``type: "http"`` selects the Streamable HTTP transport, the modern MCP
    transport SpAIder's backend serves at ``/api/v1/mcp``.
    """
    return {
        "type": "http",
        "url": url,
        "headers": {"Authorization": f"Bearer {api_key}"},
    }


def merge_mcp_server(
    existing: dict[str, Any] | None,
    *,
    server_name: str = "spaider",
    url: str,
    api_key: str,
) -> dict[str, Any]:
    """Return a new dict with the spaider mcpServers entry merged in.

    Pure function — does not touch the filesystem. Preserves every other
    server the user already has and any unrelated top-level keys.
    """
    merged: dict[str, Any] = dict(existing or {})
    servers = dict(merged.get("mcpServers") or {})
    servers[server_name] = _spaider_server_entry(url=url, api_key=api_key)
    merged["mcpServers"] = servers
    return merged


def _opencode_server_entry(url: str, api_key: str) -> dict[str, Any]:
    """The ``opencode.json`` ``mcp.<name>`` block for SpAIder.

    OpenCode uses ``type: "remote"`` for HTTP/Streamable-HTTP MCP servers
    (vs ``"local"`` stdio servers); ``enabled: true`` registers it.
    """
    return {
        "type": "remote",
        "url": url,
        "enabled": True,
        "headers": {"Authorization": f"Bearer {api_key}"},
    }


def merge_opencode_server(
    existing: dict[str, Any] | None,
    *,
    server_name: str = "spaider",
    url: str,
    api_key: str,
) -> dict[str, Any]:
    """Merge the SpAIder entry into an ``opencode.json`` dict (top-level ``mcp``
    key), preserving every other server and unrelated keys. Pure function."""
    merged: dict[str, Any] = dict(existing or {})
    servers = dict(merged.get("mcp") or {})
    servers[server_name] = _opencode_server_entry(url=url, api_key=api_key)
    merged["mcp"] = servers
    return merged


# ---------------------------------------------------------------------------
# Atomic write + backup
# ---------------------------------------------------------------------------


def _timestamp_suffix() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def backup_if_exists(path: Path, directory: Path | None = None) -> Path | None:
    """If ``path`` exists, copy it to ``path.<timestamp>.bak``. Returns the backup path.

    The timestamp has one-second resolution, so a second backup in the same second gets a
    counter instead of overwriting the first, which may be the only copy of the original.

    ``directory`` puts the backup there instead of next to the file, named after the
    file's folder too. Use it for a file inside a repo that holds a secret, so the copy
    can't be committed by accident. Every backup is private (mode 0600).
    """
    if not path.exists():
        return None
    stamp = _timestamp_suffix()
    if directory is None:
        folder, base = path.parent, path.name
    else:
        directory.mkdir(parents=True, exist_ok=True)
        folder, base = directory, f"{path.parent.name}-{path.name}"
    backup = folder / f"{base}.{stamp}.bak"
    counter = 1
    while backup.exists():
        backup = folder / f"{base}.{stamp}.{counter}.bak"
        counter += 1
    shutil.copy2(path, backup)
    os.chmod(backup, 0o600)  # a backup may hold a key, and is never more open than it needs to be
    return backup


def atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` via temp-file + rename so readers never see partial state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomic JSON write with stable 2-space indent + trailing newline."""
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=False) + "\n")


# ---------------------------------------------------------------------------
# Read existing config (forgiving)
# ---------------------------------------------------------------------------


class MalformedConfigError(RuntimeError):
    """Raised when an existing .mcp.json file can't be parsed."""


def read_mcp_config(path: Path) -> dict[str, Any]:
    """Read an existing .mcp.json. Returns ``{}`` if missing; raises if malformed."""
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MalformedConfigError(
            f"existing {path} is not valid JSON: {exc}. "
            "Move it aside (or delete it) and re-run."
        ) from exc


# ---------------------------------------------------------------------------
# Claude Code user and local scope, and moving what older versions wrote
# ---------------------------------------------------------------------------


def _claude_binary() -> str | None:
    """The ``claude`` executable, if Claude Code is installed on this machine."""
    return shutil.which("claude")


def _inside_claude_code() -> bool:
    """True when this runs inside a Claude Code session (an agent ran ``spaider mcp install``).

    There ``claude mcp add-json`` refuses JSON on stdin, because its permission prompt
    could not show the server, so ``~/.claude.json`` is edited directly instead.
    """
    return os.environ.get("CLAUDECODE") == "1"


def _run_claude(binary: str, home: Path, *args: str, stdin: str | None = None, cwd: Path | None = None) -> bool:
    """Run ``claude <args>`` against ``home``. True when it exited 0.

    Secrets go in ``stdin``, never in ``args``: other local users can read a command
    line in the process list. The output is dropped so nothing it echoes reaches a log.
    """
    try:
        result = subprocess.run(
            [binary, *args],
            input=stdin if stdin is not None else "",  # never wait on the caller's terminal
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            cwd=cwd,
            env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)},
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _servers_in(config: dict[str, Any], project: str | None) -> dict[str, Any]:
    """``mcpServers`` of ``~/.claude.json``: top-level (user scope) or of one project (local scope)."""
    holder: Any = config
    if project is not None:
        holder = (config.get("projects") or {}).get(project)
    servers = holder.get("mcpServers") if isinstance(holder, dict) else None
    return servers if isinstance(servers, dict) else {}


def merge_into_user_config(
    path: Path, servers: dict[str, Any], *, project: str | None = None, backup: bool = True,
) -> Path | None:
    """Merge ``servers`` into ``~/.claude.json``, keeping every other key.

    With ``project`` they go to ``projects[project].mcpServers`` (Claude Code's local
    scope), otherwise to the top-level ``mcpServers`` (user scope). That file also holds
    Claude Code's own state, so nothing else may change. The write is atomic and the
    file stays private (it holds bearer tokens). Returns the backup path.
    """
    existing = read_mcp_config(path)
    if not isinstance(existing, dict):
        raise MalformedConfigError(f"existing {path} is not a JSON object. Move it aside and re-run.")
    merged = dict(existing)
    if project is None:
        merged["mcpServers"] = {**_servers_in(existing, None), **servers}
    else:
        projects = dict(existing.get("projects") or {})
        entry = dict(projects.get(project) or {})
        entry["mcpServers"] = {**_servers_in(existing, project), **servers}
        projects[project] = entry
        merged["projects"] = projects
    saved = backup_if_exists(path) if backup else None
    atomic_write_json(path, merged)
    os.chmod(path, 0o600)
    return saved


def write_claude_code_server(
    *,
    name: str,
    entry: dict[str, Any],
    home: Path,
    project: str | None = None,
    use_claude_cli: bool | None = None,
) -> str:
    """Add ``name`` to Claude Code's user scope, or to its local scope for ``project``.

    Returns ``"claude-cli"`` or ``"file"``. ``claude mcp add-json`` is what Claude Code
    itself supports, so it is preferred, with the entry on stdin so the key never
    reaches a command line. It is skipped when ``use_claude_cli`` is ``False``, when
    the binary is missing, and inside a Claude Code session (which refuses stdin).
    Then, or if it fails, the entry is merged into ``~/.claude.json`` directly.
    """
    scope = "user" if project is None else "local"
    cwd = Path(project) if project is not None else None
    binary = _claude_binary() if use_claude_cli is not False and not _inside_claude_code() else None
    if binary:
        # `claude mcp add-json` refuses a name that already exists; replace it so re-runs work.
        _run_claude(binary, home, "mcp", "remove", "--scope", scope, name, cwd=cwd)
        if _run_claude(
            binary, home, "mcp", "add-json", "--scope", scope, name, "-", stdin=json.dumps(entry), cwd=cwd,
        ):
            return "claude-cli"
    merge_into_user_config(home / ".claude.json", {name: entry}, project=project, backup=False)
    return "file"


def write_user_scope_server(
    *,
    name: str,
    url: str,
    api_key: str,
    home: Path,
    use_claude_cli: bool | None = None,
) -> str:
    """Add a SpAIder server to Claude Code's user scope. See :func:`write_claude_code_server`."""
    return write_claude_code_server(
        name=name, entry=_spaider_server_entry(url, api_key), home=home, use_claude_cli=use_claude_cli,
    )


@dataclass
class MigrationReport:
    """What :func:`migrate_claude_code` moved. Holds names and paths only, never entries or keys."""

    moved_servers: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)  # same name, different entry: left in place
    skill_moved: bool = False
    backups: list[Path] = field(default_factory=list)
    source: Path | None = None  # the file the servers moved out of
    secret_in_git: bool = False  # that file is (or was) in git, so a key may be in the repo history

    @property
    def changed(self) -> bool:
        return bool(self.moved_servers or self.skill_moved)


def _holds_spaider_key(entry: Any) -> bool:
    """A SpAIder entry with a literal bearer token, as this CLI wrote it (not an env reference)."""
    if not isinstance(entry, dict):
        return False
    url = str(entry.get("url") or "").rstrip("/")
    headers = entry.get("headers") if isinstance(entry.get("headers"), dict) else {}
    auth = str(headers.get("Authorization") or "")
    return url.endswith("/api/v1/mcp") and auth.startswith("Bearer ") and "${" not in auth


def _in_git(path: Path) -> bool:
    """True when git tracks ``path`` now or any commit ever contained it."""
    def git(*args: str) -> subprocess.CompletedProcess[str] | None:
        try:
            return subprocess.run(
                ["git", *args], cwd=path.parent, capture_output=True, text=True, timeout=10, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None

    tracked = git("ls-files", "--error-unmatch", "--", path.name)
    if tracked is not None and tracked.returncode == 0:
        return True
    history = git("log", "--all", "-1", "--format=%H", "--", path.name)
    return history is not None and history.returncode == 0 and bool(history.stdout.strip())


def _migrate_servers(
    paths: ClientPaths, report: MigrationReport, dry_run: bool, use_claude_cli: bool | None,
) -> None:
    legacy = paths.legacy_mcp_config
    if legacy is None or not legacy.exists():
        return
    old = read_mcp_config(legacy)
    stale = old.get("mcpServers") if isinstance(old, dict) else None
    if not isinstance(stale, dict) or not stale:
        return
    # A repo's .mcp.json is shared with the team and other tools: only SpAIder's own entries leave it.
    movable = {n: e for n, e in stale.items() if not paths.legacy_spaider_only or _holds_spaider_key(e)}
    if not movable:
        return
    home = paths.mcp_config.parent
    current = _servers_in(read_mcp_config(paths.mcp_config), paths.mcp_project)
    to_add = {name: entry for name, entry in movable.items() if name not in current}
    # The target already has a different entry of that name: never overwrite it.
    report.conflicts = [name for name, entry in movable.items() if name in current and current[name] != entry]
    report.moved_servers = [name for name in movable if name not in report.conflicts]
    report.source = legacy
    if paths.legacy_spaider_only and report.moved_servers:
        report.secret_in_git = _in_git(legacy)
    if dry_run or not report.moved_servers:
        return
    # New location first, so a crash half way never loses an entry.
    if to_add:
        saved = backup_if_exists(paths.mcp_config)
        if saved:
            report.backups.append(saved)
        for name, entry in to_add.items():
            write_claude_code_server(
                name=name, entry=entry, home=home, project=paths.mcp_project, use_claude_cli=use_claude_cli,
            )
    # A copy of a repo file holds the key, so it goes outside the repo, next to SpAIder's own config.
    outside = home / ".spaider" / "backups" if paths.legacy_spaider_only else None
    mode = stat.S_IMODE(legacy.stat().st_mode)
    report.backups.append(backup_if_exists(legacy, outside))
    keep = {name: entry for name, entry in stale.items() if name not in report.moved_servers}
    remaining = {key: value for key, value in old.items() if key != "mcpServers"}
    if keep:
        remaining["mcpServers"] = keep
    if remaining:
        atomic_write_json(legacy, remaining)
        # The stale user file held keys; a repo file keeps the mode it had.
        os.chmod(legacy, mode if paths.legacy_spaider_only else 0o600)
    else:
        legacy.unlink()


def _migrate_skill(paths: ClientPaths, report: MigrationReport, dry_run: bool) -> None:
    legacy, new = paths.legacy_skill_file, paths.skill_file
    if legacy is None or new is None or not legacy.is_file():
        return
    report.skill_moved = True
    if dry_run:
        return
    report.backups.append(backup_if_exists(legacy))
    if not new.exists():
        atomic_write_text(new, legacy.read_text(encoding="utf-8"))
    legacy.unlink()


def migrate_claude_code(
    *,
    scope: str = "user",
    home: Path | None = None,
    project_root: Path | None = None,
    servers: bool = True,
    skill: bool = True,
    dry_run: bool = False,
    use_claude_cli: bool | None = None,
) -> MigrationReport:
    """Move what older CLI versions wrote to the wrong place.

    * User scope: MCP servers from ``~/.claude/.mcp.json`` (which Claude Code never
      read) go to ``~/.claude.json``.
    * Project scope: SpAIder's entries in the repo's ``.mcp.json`` (a key in a file
      meant to be committed) go to Claude Code's private local scope. Other servers
      in that file stay. ``secret_in_git`` in the report says to rotate the key.
    * The flat ``skills/spaider.md`` becomes ``skills/spaider/SKILL.md``.

    A name that already exists at the target with a different entry is left alone and
    reported as a conflict. Every file that is changed or removed is backed up first
    (a repo file's copy outside the repo). The stale entry is removed only after it was
    written to the new place. Idempotent: nothing to do means an empty report.
    """
    paths = claude_code_paths(scope=scope, home=home, project_root=project_root)
    report = MigrationReport()
    if servers:
        _migrate_servers(paths, report, dry_run, use_claude_cli)
    if skill:
        _migrate_skill(paths, report, dry_run)
    return report


# ---------------------------------------------------------------------------
# High-level orchestration — used by the mcp.install command
# ---------------------------------------------------------------------------


@dataclass
class InstallReport:
    """What ``install_for_claude_code`` actually did (for UI / tests)."""
    config_path: Path
    config_backup: Path | None
    skill_path: Path | None
    skill_backup: Path | None
    config_method: str | None = None  # Claude Code: "claude-cli" or "file"
    migration: MigrationReport | None = None


def write_claude_skill(paths: ClientPaths) -> Path | None:
    """Write the packaged skill to its Claude Code place. Returns the backup of the one it replaced."""
    assert paths.skill_file is not None  # claude-code always has a skill slot
    backup = backup_if_exists(paths.skill_file)
    atomic_write_text(paths.skill_file, read_packaged_skill("claude_code.md"))
    return backup


def install_for_claude_code(
    *,
    url: str,
    api_key: str,
    scope: str = "user",
    home: Path | None = None,
    project_root: Path | None = None,
    server_name: str = "spaider",
    use_claude_cli: bool | None = None,
) -> InstallReport:
    """Idempotently install SpAIder into Claude Code on this machine.

    Steps (paths depend on ``scope``, see :func:`claude_code_paths`):
    1. Move anything older versions left in the wrong place (:func:`migrate_claude_code`).
    2. Add the server to ``~/.claude.json``: user scope, or the private local scope of
       this repo for ``scope="project"``. ``claude mcp add-json`` with the entry on
       stdin when the binary can be used, else a direct merge. Every other server and
       key is preserved, and the file is backed up first.
    3. Back up + atomic-write the bundled skill to ``skills/spaider/SKILL.md``.
    """
    paths = claude_code_paths(scope=scope, home=home, project_root=project_root)
    migration = migrate_claude_code(
        scope=scope, home=home, project_root=project_root, use_claude_cli=use_claude_cli,
    )

    config_backup = backup_if_exists(paths.mcp_config)
    method = write_claude_code_server(
        name=server_name,
        entry=_spaider_server_entry(url, api_key),
        home=paths.mcp_config.parent,
        project=paths.mcp_project,
        use_claude_cli=use_claude_cli,
    )

    skill_backup = write_claude_skill(paths)

    return InstallReport(
        config_path=paths.mcp_config,
        config_backup=config_backup,
        skill_path=paths.skill_file,
        skill_backup=skill_backup,
        config_method=method,
        migration=migration,
    )


def install_for_cursor(
    *,
    project_root: Path,
    url: str,
    api_key: str,
) -> InstallReport:
    """Install SpAIder's usage rules into a Cursor project as .cursorrules.

    Cursor's MCP support is per-project: the rules + server entry live in
    ``.cursorrules`` at the project root. If a rules file already exists, we
    append a clearly-delimited SpAIder block (preserving the user's existing
    rules) rather than overwriting.
    """
    paths = cursor_paths(project_root)
    skill_content = read_packaged_skill("claude_code.md")  # same source for now

    # Compose: a banner with the MCP server URL + key, followed by the skill.
    banner = (
        "# ── SpAIder MCP — auto-installed by `spaider mcp install --for cursor` ──\n"
        f"# MCP endpoint: {url}\n"
        f"# Bearer token: {api_key}\n"
        "# Edit above if needed; the skill content below is portable.\n\n"
    )
    payload = banner + skill_content

    if paths.mcp_config.exists():
        existing = paths.mcp_config.read_text(encoding="utf-8")
        if "spaider mcp install" in existing:
            # Already installed — back up and replace the spaider block.
            config_backup = backup_if_exists(paths.mcp_config)
            atomic_write_text(paths.mcp_config, payload)
        else:
            # Append, preserving user's prior rules.
            config_backup = backup_if_exists(paths.mcp_config)
            atomic_write_text(paths.mcp_config, existing.rstrip() + "\n\n" + payload)
    else:
        config_backup = None
        atomic_write_text(paths.mcp_config, payload)

    return InstallReport(
        config_path=paths.mcp_config,
        config_backup=config_backup,
        skill_path=None,
        skill_backup=None,
    )


# ---------------------------------------------------------------------------
# OpenCode
# ---------------------------------------------------------------------------

_SPAIDER_BLOCK_START = "<!-- spaider:start (managed by `spaider mcp install`) -->"
_SPAIDER_BLOCK_END = "<!-- spaider:end -->"


def upsert_marked_block(path: Path, inner: str) -> Path | None:
    """Idempotently write a SpAIder-delimited block into a markdown file.

    Missing file → create with just the block. Existing file with our markers →
    replace what's between them (preserving the user's surrounding content).
    Existing file without markers → append. Returns the backup path (or None).
    """
    block = f"{_SPAIDER_BLOCK_START}\n{inner.rstrip()}\n{_SPAIDER_BLOCK_END}\n"
    if not path.exists():
        atomic_write_text(path, block)
        return None
    existing = path.read_text(encoding="utf-8")
    backup = backup_if_exists(path)
    if _SPAIDER_BLOCK_START in existing and _SPAIDER_BLOCK_END in existing:
        pre = existing.split(_SPAIDER_BLOCK_START, 1)[0].rstrip()
        post = existing.split(_SPAIDER_BLOCK_END, 1)[1].lstrip("\n")
        new = block
        if pre:
            new = pre + "\n\n" + new
        if post.strip():
            new = new + "\n" + post
    else:
        new = existing.rstrip() + "\n\n" + block
    atomic_write_text(path, new)
    return backup


def install_for_opencode(
    *,
    url: str,
    api_key: str,
    scope: str = "user",
    home: Path | None = None,
    project_root: Path | None = None,
) -> InstallReport:
    """Idempotently install SpAIder into OpenCode.

    Writes two things (see :func:`opencode_paths`):
    1. An ``mcp.spaider`` entry in ``opencode.json`` (Streamable HTTP, Bearer
       auth), non-destructively merged so other servers survive.
    2. A SpAIder guidance block in ``AGENTS.md``, delimited by stable markers so
       re-running replaces it in place rather than duplicating.
    """
    paths = opencode_paths(scope=scope, home=home, project_root=project_root)

    existing = read_mcp_config(paths.mcp_config)
    merged = merge_opencode_server(existing, url=url, api_key=api_key)
    config_backup = backup_if_exists(paths.mcp_config)
    atomic_write_json(paths.mcp_config, merged)

    assert paths.skill_file is not None  # opencode always has an AGENTS.md slot
    guidance = (
        "# SpAIder memory\n\n"
        "SpAIder is wired in as the `spaider` MCP server. Use its tools for "
        "durable, queryable memory across sessions.\n\n"
        + read_packaged_skill("claude_code.md").rstrip()
    )
    skill_backup = upsert_marked_block(paths.skill_file, guidance)

    return InstallReport(
        config_path=paths.mcp_config,
        config_backup=config_backup,
        skill_path=paths.skill_file,
        skill_backup=skill_backup,
    )
