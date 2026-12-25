"""The lite stack without Docker: Neo4j and the API as ordinary processes of the current user.

Everything is below ``~/.spaider/native``: programs, settings, data and logs.
Nothing is installed system-wide. It starts at login only if asked to, see ``autostart``.

* Neo4j is the archive its vendor publishes, checked against a fixed checksum.
* The API is installed into a virtual environment of its own, from the release
  that matches this command or from a checkout.
* With it come exactly the versions of its libraries that were tested, checked
  against the checksums in its lock, and Java from the ``jdk4py`` package.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from importlib import resources
from pathlib import Path
from typing import Callable, Optional

import httpx

from spaider_cli.lib import env as env_lib

# The release of the API this command installs. Kept equal to backend/pyproject.toml by a test.
SERVER_VERSION = "0.10.0"
# The package of a release carries the Studio.
_SERVER_PACKAGE = (
    "https://github.com/Spaider-studio/spaider/releases/download/v{version}/spaider_backend-{version}-py3-none-any.whl"
)
NEO4J_VERSION = "5.23.0"
NEO4J_URL = f"https://dist.neo4j.org/neo4j-community-{NEO4J_VERSION}-unix.tar.gz"
# The checksum the vendor's own Docker image for this version verifies.
NEO4J_SHA256 = "ba71776c80ff5882524e6a535c942776249cffdcd0036baf9e1a1a257722285f"
# Reads the lock of a checkout, if there is no uv on this machine.
UV_PACKAGE = "uv==0.13.17"

API_PORT = 8000
BOLT_PORT = 7687
HTTP_PORT = 7474
_MAX_LOG = 10_000_000
_COPIES = 3

Log = Callable[[str], None]


class NativeError(Exception):
    pass


def home() -> Path:
    return Path.home() / ".spaider" / "native"


def env_file() -> Path:
    return home() / ".env"


def installed() -> bool:
    return (home() / "installed.json").exists()


def obstacle() -> Optional[str]:
    """Why this machine needs Docker, if it does."""
    if sys.platform not in ("linux", "darwin"):
        return "Starting without Docker works on Linux and macOS. On Windows, use Docker or WSL."
    if sys.platform == "darwin" and platform.machine() == "x86_64":
        return (
            "On a Mac with an Intel processor, SpAIder needs Docker: the cryptography library is no longer offered for "
            "it. If yours has an Apple processor, this Python was made for Intel. Use one for Apple silicon."
        )
    return None


def supported() -> None:
    if reason := obstacle():
        raise NativeError(reason)


# Settings


def write_settings(overrides: Optional[dict[str, str]] = None) -> None:
    """Create or update ``.env``. A secret that already exists is never replaced: the database was made with it."""
    root = home()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    target = env_file()
    existing = env_lib.parse_env_text(target.read_text(encoding="utf-8")) if target.exists() else {}
    secrets = {
        "SPAIDER_BOOTSTRAP_TOKEN": env_lib.generate_bootstrap_token,
        "CONNECTOR_SECRET_KEY": env_lib.generate_connector_key,
        "NEO4J_PASSWORD": env_lib.generate_neo4j_password,
    }
    values = {name: existing.get(name, "").strip() or make() for name, make in secrets.items()}
    if not existing:
        # The example is written for containers, which reach this machine by another name.
        text = (resources.files("spaider_cli") / "stack" / ".env.example").read_text(encoding="utf-8")
        for name, value in env_lib.parse_env_text(text).items():
            if "host.docker.internal" in value:
                values[name] = value.replace("host.docker.internal", "localhost")
    with resources.as_file(resources.files("spaider_cli") / "stack" / ".env.example") as example:
        backup = env_lib.write_env_file(target=target, example=example, overrides={**values, **(overrides or {})})
    for path in (target, backup):
        if path is not None:
            os.chmod(path, 0o600)


def settings() -> dict[str, str]:
    return env_lib.parse_env_text(env_file().read_text(encoding="utf-8")) if env_file().exists() else {}


# Installing


def _run(command: list[str], what: str, **options) -> str:
    result = subprocess.run(command, capture_output=True, text=True, check=False, **options)
    if result.returncode:
        lines = (result.stderr.strip() or result.stdout.strip()).splitlines()
        raise NativeError(f"{what} failed:\n" + "\n".join(lines[-15:]))
    return result.stdout


def _python() -> Path:
    return home() / "venv" / "bin" / "python"


def _server_name(checkout: Optional[Path]) -> str:
    """A name for what is installed, which changes when it has to be installed again."""
    if checkout is None:
        return f"release:{SERVER_VERSION}"
    lock = hashlib.sha256((checkout / "backend" / "uv.lock").read_bytes()).hexdigest()
    return f"checkout:{checkout}:{lock[:16]}"


def find_checkout(directory: Optional[Path]) -> Optional[Path]:
    root = (directory or Path.cwd()).resolve()
    if (root / "backend" / "pyproject.toml").exists() and (root / "docker-compose.yml").exists():
        return root
    if directory is not None:
        raise NativeError(f"{root} is not a checkout of SpAIder.")
    return None


def _installer() -> list[str]:
    uv = shutil.which("uv")
    return [uv, "pip", "install", "--python", str(_python())] if uv else [str(_python()), "-m", "pip", "install"]


def _create_environment() -> None:
    venv, uv = home() / "venv", shutil.which("uv")
    if _python().exists():
        return
    shutil.rmtree(venv, ignore_errors=True)
    if uv:
        _run([uv, "venv", "--python", sys.executable, str(venv)], "Creating the Python environment")
    else:
        _run([sys.executable, "-m", "venv", str(venv)], "Creating the Python environment (python3-venv installed?)")


def _lock_of_checkout(checkout: Path, target: Path) -> None:
    """What scripts/export_lock.py writes into a release."""
    uv = shutil.which("uv")
    if not uv:
        _run([*_installer(), UV_PACKAGE], "Installing uv, which reads the lock")
        uv = str(_python().with_name("uv"))
    _run(
        [uv, "export", "--quiet", "--frozen", "--no-dev", "--no-emit-project", "--no-annotate", "--no-header",
         "--extra", "native", "--project", str(checkout / "backend"), "--output-file", str(target)],
        "Reading backend/uv.lock",
    )


def _lock_of_package(package: Path, target: Path) -> None:
    with zipfile.ZipFile(package) as content:
        target.write_bytes(content.read("app/locked.txt"))


def _install_python(checkout: Optional[Path], log: Log) -> None:
    log("Installing the API and Java (a few hundred MB the first time)")
    _create_environment()
    with tempfile.TemporaryDirectory(dir=home()) as scratch:
        locked = Path(scratch) / "locked.txt"
        if checkout is not None:
            _lock_of_checkout(checkout, locked)
            server = ["-e", str(checkout / "backend")]
        else:
            url = _SERVER_PACKAGE.format(version=SERVER_VERSION)
            package = Path(scratch) / url.rsplit("/", 1)[1]
            _download(url, None, package)
            _lock_of_package(package, locked)
            server = [str(package)]
        # Nothing but what was tested, and nothing that would first have to be built on this machine.
        libraries = ["--require-hashes", "--only-binary", ":all:", "-r", str(locked)]
        _run([*_installer(), *libraries], "Installing the libraries of the API")
        _run([*_installer(), "--no-deps", *server], "Installing the API")


def _download(url: str, sha256: Optional[str], target: Path) -> None:
    digest = hashlib.sha256()
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=60) as response, target.open("wb") as handle:
            response.raise_for_status()
            for chunk in response.iter_bytes(1 << 20):
                digest.update(chunk)
                handle.write(chunk)
    except httpx.HTTPError as exc:
        raise NativeError(f"Could not download {url}: {exc}") from exc
    if sha256 is not None and digest.hexdigest() != sha256:
        raise NativeError(f"{url} does not have the expected checksum. Nothing was installed.")


def _neo4j() -> Path:
    return home() / f"neo4j-community-{NEO4J_VERSION}"


def _install_neo4j(log: Log) -> None:
    if _neo4j().exists():
        return
    log(f"Downloading Neo4j {NEO4J_VERSION}")
    with tempfile.TemporaryDirectory(dir=home()) as scratch:
        archive = Path(scratch) / "neo4j.tar.gz"
        _download(NEO4J_URL, NEO4J_SHA256, archive)
        with tarfile.open(archive) as bundle:
            bundle.extractall(scratch, filter="data")
        # Last, so that an interrupted run leaves nothing that looks complete.
        (Path(scratch) / _neo4j().name).rename(_neo4j())


def _configure_neo4j() -> None:
    """Settings and data stay outside the program folder, so a newer Neo4j can replace it."""
    root, program = home(), _neo4j()
    for name in ("conf", "plugins", "logs", "run", "data/neo4j", "data/api"):
        (root / name).mkdir(parents=True, exist_ok=True)
    for source in (program / "conf").iterdir():
        if source.is_file():
            shutil.copyfile(source, root / "conf" / source.name)
    ours = {
        "server.directories.data": root / "data" / "neo4j",
        "server.directories.logs": root / "logs",
        "server.directories.plugins": root / "plugins",
        "server.directories.run": root / "run",
        "server.default_listen_address": "127.0.0.1",
        "server.bolt.listen_address": f"127.0.0.1:{BOLT_PORT}",
        "server.http.listen_address": f"127.0.0.1:{HTTP_PORT}",
        "dbms.security.procedures.unrestricted": "apoc.*",
        "dbms.security.procedures.allowlist": "apoc.*",
        # Neo4j would send anonymous usage data to its vendor.
        "dbms.usage_report.enabled": "false",
    }
    original = (program / "conf" / "neo4j.conf").read_text(encoding="utf-8").splitlines()
    kept = [line for line in original if line.split("=", 1)[0].strip() not in ours]
    lines = [*kept, "", "# Set by spaider", *(f"{name}={value}" for name, value in ours.items()), ""]
    (root / "conf" / "neo4j.conf").write_text("\n".join(lines), encoding="utf-8")
    for stale in (root / "plugins").glob("apoc-*.jar"):
        stale.unlink()
    for plugin in (program / "labs").glob("apoc-*-core.jar"):
        shutil.copyfile(plugin, root / "plugins" / plugin.name)


def _neo4j_env() -> dict[str, str]:
    java = _run([str(_python()), "-c", "import jdk4py; print(jdk4py.JAVA_HOME)"], "Finding Java").strip()
    root = home()
    return {**os.environ, "JAVA_HOME": java, "NEO4J_HOME": str(_neo4j()), "NEO4J_CONF": str(root / "conf")}


def install(checkout: Optional[Path], log: Log) -> None:
    supported()
    wanted = {"server": _server_name(checkout), "neo4j": NEO4J_VERSION}
    marker = home() / "installed.json"
    try:
        present = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        present = None
    if present == wanted and _python().exists() and _neo4j().exists():
        return
    if running():
        raise NativeError("Another version is running. Stop it first: spaider down")
    # Left by an update that was interrupted. Nothing has run since, so its copy is still the right one, unless
    # something is installed: then an older command has gone back in the meantime, and the data moved on.
    copied = home() / "copied-for-update"
    if present or not copied.exists():
        _copy_data(str((present or {}).get("server", "unknown")), log)
        copied.touch()
    marker.unlink(missing_ok=True)
    _install_neo4j(log)
    _install_python(checkout, log)
    _configure_neo4j()
    marker.write_text(json.dumps(wanted), encoding="utf-8")
    copied.unlink(missing_ok=True)


# A copy before an update


def copies() -> list[Path]:
    """Oldest first. Only folders that ``_copy_data`` has finished."""
    return sorted(path for path in (home() / "copies").glob("????-??-??T??????-*") if path.is_dir())


def _copy_data(version: str, log: Log) -> None:
    """Keep the data as the version before left it. Called while nothing runs: a copy of a database in use is broken."""
    data = home() / "data"
    if not (data / "neo4j" / "databases").exists():
        return
    needed = sum(
        os.path.getsize(os.path.join(folder, name))
        for folder, _, names in os.walk(data, followlinks=True)
        for name in names
    )
    if shutil.disk_usage(home()).free < needed * 1.1:
        raise NativeError(
            f"There is no room for a copy of your data before the update ({needed / 1e6:.0f} MB). Nothing was changed."
        )
    kept = version.removeprefix("release:") if version.startswith("release:") else version.split(":", 1)[0]
    target = home() / "copies" / f"{time.strftime('%Y-%m-%dT%H%M%S')}-{kept}"
    log(f"Copying your data before the update, to {target}")
    target.parent.mkdir(mode=0o700, exist_ok=True)
    for left in target.parent.glob("unfinished-*"):
        if time.time() - left.stat().st_mtime > 86_400:
            shutil.rmtree(left, ignore_errors=True)
    # Under another name until it is complete, so that a half copy is never taken for a whole one.
    unfinished = Path(tempfile.mkdtemp(prefix="unfinished-", dir=target.parent))
    try:
        # On macOS, and with Btrfs or XFS on Linux, this takes no time and no room until one of the two changes.
        # Links are followed: the data may be on another disk. By its path, because another cp may come first in PATH.
        copy = ["/bin/cp", "-cRLp"] if sys.platform == "darwin" else ["/bin/cp", "-aL"]
        _run([*copy, str(data), str(unfinished / "data")], "Copying")
        shutil.copy2(env_file(), unfinished / ".env")
        unfinished.rename(target)
    except (OSError, NativeError) as exc:
        shutil.rmtree(unfinished, ignore_errors=True)
        raise NativeError(f"Your data could not be copied before the update: {exc}. Nothing was changed.") from exc
    # Not by date alone: after the clock was set back, the new one would be the oldest.
    for old in [copy for copy in copies() if copy != target][:-(_COPIES - 1)]:
        shutil.rmtree(old, ignore_errors=True)


# Running


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _pid(name: str, marker: str) -> Optional[int]:
    """The process in a pid file, if it still is the one we started: numbers are used again."""
    try:
        pid = int((home() / "run" / f"{name}.pid").read_text())
    except (OSError, ValueError):
        return None
    found = subprocess.run(["ps", "-ww", "-p", str(pid), "-o", "args="], capture_output=True, text=True, check=False)
    return pid if marker in found.stdout else None


def _api_pid() -> Optional[int]:
    return _pid("api", "app.main:app")


def _neo4j_pid() -> Optional[int]:
    return _pid("neo4j", str(home()))


def running() -> bool:
    return bool(_api_pid() or _neo4j_pid())


def _wait(ready: Callable[[], bool], alive: Callable[[], Optional[int]], seconds: float, name: str) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ready():
            return
        if not alive():
            break
        time.sleep(0.5)
    path = home() / "logs" / f"{name}.log"
    tail = path.read_text(encoding="utf-8", errors="replace").splitlines()[-15:] if path.exists() else []
    raise NativeError(f"{name} did not start. Its log, {path}, ends with:\n" + "\n".join(tail))


def _set_password(password: str, environment: dict[str, str]) -> None:
    # Everyone on the machine can read the arguments of a process, so this one
    # reads them from a file that only its owner can. The "--" is for a password
    # that starts with a dash, which would be taken for an option.
    quoted = password.replace("\\", "\\\\").replace('"', '\\"')
    with tempfile.NamedTemporaryFile("w", dir=home(), encoding="utf-8") as arguments:
        arguments.write(f'--\n"{quoted}"')
        arguments.flush()
        command = [str(_neo4j() / "bin" / "neo4j-admin"), "dbms", "set-initial-password", f"@{arguments.name}"]
        _run(command, "Setting the Neo4j password", env=environment)


def _start_neo4j(log: Log) -> None:
    if _neo4j_pid():
        return
    for port in (BOLT_PORT, HTTP_PORT):
        if _listening(port):
            raise NativeError(f"Port {port} is in use. Is another Neo4j or the Docker stack running?")
    log("Starting Neo4j")
    environment = _neo4j_env()
    if not (home() / "data" / "neo4j" / "databases").exists():
        _set_password(settings()["NEO4J_PASSWORD"], environment)
    _run([str(_neo4j() / "bin" / "neo4j"), "start"], "Starting Neo4j", env=environment)
    _wait(lambda: _listening(BOLT_PORT) and _listening(HTTP_PORT), _neo4j_pid, 120, "neo4j")


def _healthy() -> bool:
    try:
        return httpx.get(f"http://127.0.0.1:{API_PORT}/health", timeout=5).status_code == 200
    except httpx.HTTPError:
        return False


def _studio_of(checkout: Path) -> Path:
    return checkout / "backend" / "app" / "studio" / "index.html"


def _build_studio(checkout: Path, log: Log) -> None:
    """A release carries the Studio. A checkout builds it, if Node is there; without it, only the pages are missing."""
    if not shutil.which("npm"):
        if not _studio_of(checkout).exists():
            log("Without the Studio: building it from a checkout needs Node (https://nodejs.org)")
        return
    if not _studio_of(checkout).exists():
        log("Building the Studio (a few minutes the first time)")
    _run([sys.executable, str(checkout / "scripts" / "build_studio.py")], "Building the Studio")


def _state(checkout: Optional[Path]) -> str:
    """Changes when a running API has to be started again to see new settings or a new Studio."""
    digest = hashlib.sha256(env_file().read_bytes())
    if checkout is not None and _studio_of(checkout).exists():
        digest.update(_studio_of(checkout).read_bytes())
    return digest.hexdigest()


def _start_api(log: Log, checkout: Optional[Path] = None) -> None:
    started_with = home() / "run" / "api.settings"
    if _api_pid():
        if started_with.exists() and started_with.read_text() == _state(checkout):
            return
        log("The settings or the Studio changed")
        _stop_api(log)
    if _listening(API_PORT):
        raise NativeError(f"Port {API_PORT} is in use. Is the Docker stack running?")
    log("Starting the API")
    root = home()
    path = root / "logs" / "api.log"
    if path.exists() and path.stat().st_size > _MAX_LOG:
        path.replace(path.with_suffix(".log.1"))
    environment = {
        **os.environ,
        **settings(),
        "NEO4J_URI": f"bolt://127.0.0.1:{BOLT_PORT}",
        "DATA_DIR": str(root / "data" / "api"),
        # Empty means: use the built-in replacements, as the lite profile does.
        "REDIS_URL": "", "KAFKA_BOOTSTRAP_SERVERS": "", "CLICKHOUSE_HOST": "", "POSTGRES_URL": "",
    }
    command = [str(_python()), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(API_PORT)]
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as output:
        process = subprocess.Popen(
            command, cwd=root, env=environment, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
            start_new_session=True,
        )
    (root / "run" / "api.pid").write_text(str(process.pid))
    started_with.write_text(_state(checkout))
    _wait(_healthy, _api_pid, 120, "api")


def _installed_from() -> Optional[Path]:
    """The checkout that is installed, or None for a release."""
    try:
        name = json.loads((home() / "installed.json").read_text(encoding="utf-8"))["server"]
    except (OSError, ValueError, KeyError) as exc:
        raise NativeError("It is not installed completely. Run: spaider up --native") from exc
    return Path(name.removeprefix("checkout:").rsplit(":", 1)[0]) if name.startswith("checkout:") else None


def start_as_installed(log: Log) -> None:
    """Start what is there, also if this command belongs to a newer version. Nothing is downloaded or built."""
    checkout = _installed_from()
    _start_neo4j(log)
    _start_api(log, checkout)


def start(checkout: Optional[Path], log: Log) -> None:
    supported()
    if not env_file().exists():
        write_settings()
    install(checkout, log)
    if checkout is not None:
        _build_studio(checkout, log)
    _start_neo4j(log)
    _start_api(log, checkout)


def restart_api(log: Log) -> None:
    """So that it reads its settings again. The same version, and the database keeps running."""
    checkout = _installed_from()
    _stop_api(log)
    _start_neo4j(log)
    _start_api(log, checkout)


def _stop_api(log: Log) -> None:
    pid = _api_pid()
    if pid:
        log("Stopping the API")
        os.kill(pid, signal.SIGTERM)
        for _ in range(60):
            if not _api_pid():
                break
            time.sleep(0.5)
        else:
            os.kill(pid, signal.SIGKILL)
    (home() / "run" / "api.pid").unlink(missing_ok=True)


def stop(log: Log) -> None:
    _stop_api(log)
    pid = _neo4j_pid()
    if pid:
        log("Stopping Neo4j")
        # What `neo4j stop` does. That one waits for the number of the process to be free, which it never is in a
        # container where nothing clears away what has ended.
        os.kill(pid, signal.SIGTERM)
        for _ in range(240):
            if not _neo4j_pid():
                break
            time.sleep(0.5)
        else:
            # Never by force: it is writing data.
            raise NativeError(f"Neo4j is still stopping (process {pid}). Try again in a minute: spaider down")
    (home() / "run" / "neo4j.pid").unlink(missing_ok=True)


def log_files(service: Optional[str]) -> list[Path]:
    names = [service] if service else ["api", "neo4j"]
    return [path for path in (home() / "logs" / f"{name}.log" for name in names) if path.exists()]
