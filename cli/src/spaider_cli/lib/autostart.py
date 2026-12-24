"""Starting without Docker at every login: a launchd agent on macOS, a systemd user unit on Linux.

Both only run ``spaider up --native --as-installed``, so that a login never becomes an update.
Nothing in them is a secret, and nothing needs administrator rights.
"""
from __future__ import annotations

import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from spaider_cli.lib import native

_NAME = "studio.spaider"
_UNIT = "spaider.service"
_START = ("up", "--native", "--as-installed")
# At login there is no shell that sets PATH.
_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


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


def _launchd(program: Path) -> bytes:
    log = str(native.home() / "logs" / "login.log")
    return plistlib.dumps({
        "Label": _NAME,
        "ProgramArguments": [str(program), *_START],
        "RunAtLoad": True,
        # The command ends once everything runs. Without this, launchd would end what it started, too.
        "AbandonProcessGroup": True,
        "EnvironmentVariables": {"PATH": _PATH},
        "StandardOutPath": log,
        "StandardErrorPath": log,
    })


def _systemd(program: Path) -> bytes:
    if set("'\"\\$\n") & set(str(program)):
        raise native.NativeError(f"systemd cannot start a command with such a name: {program}")
    quoted = '"' + str(program).replace("%", "%%") + '"'
    return f"""[Unit]
Description=SpAIder, the memory for AI agents

[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=600
Environment=PATH={_PATH}
ExecStart={quoted} {' '.join(_START)}
ExecStop={quoted} down --native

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


def enable() -> Path:
    content = (_launchd if sys.platform == "darwin" else _systemd)(_program())
    target, before = file(), file().read_bytes() if file().exists() else None
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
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
        return Path(line.split('"')[1].replace("%%", "%"))
    except (OSError, ValueError, KeyError, IndexError, StopIteration, plistlib.InvalidFileException):
        return None
