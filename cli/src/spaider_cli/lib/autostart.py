"""Starting without Docker at every login: a launchd agent on macOS, a systemd user unit on Linux.

Both only run ``spaider up --native``. Nothing in them is a secret, and nothing needs administrator rights.
"""
from __future__ import annotations

import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from spaider_cli.lib import native

_NAME = "studio.spaider"
_UNIT = "spaider.service"


def file() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / f"{_NAME}.plist"
    return Path.home() / ".config" / "systemd" / "user" / _UNIT


def enabled() -> bool:
    return file().exists()


def _program() -> Path:
    """This command, by the path it was called with: the one it links to changes with every update."""
    called = Path(sys.argv[0]).absolute()
    if called.name == "spaider" and called.is_file():
        return called
    if found := shutil.which("spaider"):
        return Path(found).absolute()
    raise native.NativeError("The command spaider is not in your PATH, so nothing could start it at login.")


def _path(program: Path) -> str:
    """At login there is no shell that sets PATH, and an update needs uv, or npm in a checkout."""
    found = [program, *(Path(tool) for tool in map(shutil.which, ("uv", "npm", "node")) if tool)]
    system = ["/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return ":".join(dict.fromkeys([*(str(tool.absolute().parent) for tool in found), *system]))


def _launchd(command: list[str], path: str) -> bytes:
    log = str(native.home() / "logs" / "login.log")
    return plistlib.dumps({
        "Label": _NAME,
        "ProgramArguments": command,
        "RunAtLoad": True,
        # The command ends once everything runs. Without this, launchd would end what it started, too.
        "AbandonProcessGroup": True,
        "EnvironmentVariables": {"PATH": path},
        "StandardOutPath": log,
        "StandardErrorPath": log,
    })


def _systemd(command: list[str], path: str) -> bytes:
    def quoted(words: list[str]) -> str:
        return " ".join(shlex.quote(word).replace("%", "%%") for word in words)

    return f"""[Unit]
Description=SpAIder, the memory for AI agents

[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=900
Environment={quoted([f"PATH={path}"])}
ExecStart={quoted(command)}
ExecStop={quoted([command[0], "down"])}

[Install]
WantedBy=default.target
""".encode()


def _systemctl(*arguments: str) -> None:
    try:
        result = subprocess.run(["systemctl", "--user", *arguments], capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise native.NativeError("Starting at login needs systemd, which is not here.") from exc
    if result.returncode:
        raise native.NativeError(f"systemctl --user {' '.join(arguments)} failed: {result.stderr.strip()}")


def enable(checkout: Optional[Path]) -> Path:
    program = _program()
    command = [str(program), "up", "--native", *(["--dir", str(checkout)] if checkout else [])]
    make = _launchd if sys.platform == "darwin" else _systemd
    target, before = file(), file().read_bytes() if file().exists() else None
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(make(command, _path(program)))
    if sys.platform != "darwin":
        try:
            _systemctl("daemon-reload")
            _systemctl("enable", _UNIT)
        except native.NativeError:
            # Not half done: the file alone would say that it starts at login.
            target.unlink() if before is None else target.write_bytes(before)
            raise
    return target


def disable() -> bool:
    """False if there was nothing to undo."""
    if not enabled():
        return False
    if sys.platform != "darwin":
        _systemctl("disable", _UNIT)
    file().unlink(missing_ok=True)
    return True


def command() -> Optional[Path]:
    """What is started at login, or None if the file cannot be read."""
    try:
        if sys.platform == "darwin":
            return Path(plistlib.loads(file().read_bytes())["ProgramArguments"][0])
        line = next(line for line in file().read_text().splitlines() if line.startswith("ExecStart="))
        return Path(shlex.split(line.removeprefix("ExecStart="))[0])
    except (OSError, ValueError, KeyError, IndexError, StopIteration, plistlib.InvalidFileException):
        return None
