"""Starting without Docker. Downloads and processes are replaced; CI runs the real thing."""
from __future__ import annotations

import hashlib
import io
import os
import re
import socket
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from spaider_cli.lib import native, stack
from spaider_cli.lib.env import parse_env_text
from spaider_cli.main import app

runner = CliRunner(env={"COLUMNS": "200"})


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SPAIDER_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(sys, "platform", "linux")
    (tmp_path / "empty").mkdir()
    monkeypatch.chdir(tmp_path / "empty")


@pytest.fixture
def archive(monkeypatch):
    """A tiny stand-in for the Neo4j archive, served by a fake download."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        for name, text in {
            "conf/neo4j.conf": "server.bolt.listen_address=0.0.0.0:7687\nserver.jvm.additional=-XX:+UseG1GC\n",
            "conf/user-logs.xml": "<x/>",
            "labs/apoc-5.23.0-core.jar": "jar",
        }.items():
            info = tarfile.TarInfo(f"neo4j-community-{native.NEO4J_VERSION}/{name}")
            info.size = len(text)
            bundle.addfile(info, io.BytesIO(text.encode()))
    content = buffer.getvalue()
    monkeypatch.setattr(native, "NEO4J_SHA256", hashlib.sha256(content).hexdigest())
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=content))
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: httpx.Client(transport=transport).stream(a[0], a[1]))
    monkeypatch.setattr(native, "_install_python", lambda source, log: _fake_python(source))
    return content


INSTALLED: list = []


def _fake_python(source):
    INSTALLED.append(source)
    native._python().parent.mkdir(parents=True, exist_ok=True)
    native._python().touch()


def test_the_installed_server_is_the_one_released_with_this_command():
    root = Path(__file__).resolve().parents[2]
    version = re.search(r'^version = "(.+)"', (root / "backend/pyproject.toml").read_text(), re.MULTILINE)
    assert native.SERVER_VERSION == version.group(1)


def test_secrets_are_private_and_survive_a_second_run():
    native.write_settings({"LLM_API_KEY": "sk-one"})
    first = parse_env_text(native.env_file().read_text())
    native.write_settings({"LLM_API_KEY": "sk-two"})
    second = parse_env_text(native.env_file().read_text())
    assert second["LLM_API_KEY"] == "sk-two"
    for name in ("NEO4J_PASSWORD", "SPAIDER_BOOTSTRAP_TOKEN", "CONNECTOR_SECRET_KEY"):
        assert first[name] and first[name] == second[name]
    assert first["NEO4J_PASSWORD"] != "spaider-dev-2024"
    assert stat.S_IMODE(native.home().stat().st_mode) == 0o700
    for path in native.home().glob(".env*"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_neo4j_is_local_only_and_keeps_its_data_apart(archive):
    native.write_settings()
    native.install(None, lambda line: None)
    text = (native.home() / "conf/neo4j.conf").read_text()
    assert "0.0.0.0" not in text and "server.bolt.listen_address=127.0.0.1:7687" in text
    assert f"server.directories.data={native.home()}/data/neo4j" in text and "UseG1GC" in text
    assert (native.home() / "plugins/apoc-5.23.0-core.jar").exists()


def test_a_download_that_was_tampered_with_installs_nothing(archive, monkeypatch):
    monkeypatch.setattr(native, "NEO4J_SHA256", "0" * 64)
    native.write_settings()
    with pytest.raises(native.NativeError, match="checksum"):
        native.install(None, lambda line: None)
    assert not native._neo4j().exists() and not native.installed()


def test_it_installs_once_and_again_for_another_source(archive, tmp_path):
    INSTALLED.clear()
    native.write_settings()
    native.install(None, lambda line: None)
    native.install(None, lambda line: None)
    version = native.SERVER_VERSION
    assert len(INSTALLED) == 1 and INSTALLED[0][0].endswith(f"/v{version}/spaider_backend-{version}-py3-none-any.whl")
    (tmp_path / "src/backend").mkdir(parents=True)
    (tmp_path / "src/backend/pyproject.toml").touch()
    (tmp_path / "src/docker-compose.yml").touch()
    native.install(native.find_checkout(tmp_path / "src"), lambda line: None)
    assert INSTALLED[1] == ["-e", str(tmp_path / "src/backend")]
    # It can build the Studio, so a release and a checkout differ in where it comes from, not in having one.
    with pytest.raises(native.NativeError, match="not a checkout"):
        native.find_checkout(tmp_path / "empty")


def test_a_reused_process_number_is_not_ours():
    """After a reboot the number in the pid file can belong to anything."""
    (native.home() / "run").mkdir(parents=True)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        for name in ("api", "neo4j"):
            (native.home() / "run" / f"{name}.pid").write_text(str(other.pid))
        assert not native.running()
        native.stop(lambda line: None)
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_a_busy_port_is_named(monkeypatch):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        monkeypatch.setattr(native, "BOLT_PORT", busy.getsockname()[1])
        with pytest.raises(native.NativeError, match=f"Port {native.BOLT_PORT} is in use"):
            native._start_neo4j(lambda line: None)


def test_windows_is_told_what_to_do(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    result = runner.invoke(app, ["up", "--native"])
    assert result.exit_code == 1 and "WSL" in result.output
    assert not native.home().exists()


def test_down_stops_what_is_running(monkeypatch):
    calls = []
    monkeypatch.setattr(native, "stop", lambda log: calls.append("native"))
    monkeypatch.setattr(stack, "locate", lambda directory: Path("."))
    monkeypatch.setattr(stack, "compose", lambda *a, **k: calls.append("docker") or subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(native, "running", lambda: True)
    assert runner.invoke(app, ["down"]).exit_code == 0
    monkeypatch.setattr(native, "running", lambda: False)
    assert runner.invoke(app, ["down"]).exit_code == 0
    assert calls == ["native", "docker"]


def test_a_stopped_one_is_not_mistaken_for_docker(monkeypatch):
    native.write_settings()
    (native.home() / "installed.json").write_text("{}")
    (native.home() / "logs").mkdir(exist_ok=True)
    (native.home() / "logs/api.log").write_text("the last words")
    docker, tails = [], []
    monkeypatch.setattr(stack, "compose", lambda *a, **k: docker.append(a) or subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(native, "running", lambda: False)
    monkeypatch.setattr("spaider_cli.lib.client.healthy", lambda base=None: False)
    result = runner.invoke(app, ["down"])
    assert result.exit_code == 0 and "Already stopped" in result.output and docker == []
    monkeypatch.setattr(subprocess, "run", lambda c, **k: tails.append(c) or subprocess.CompletedProcess(c, 0))
    assert runner.invoke(app, ["logs", "api"]).exit_code == 0
    assert tails[0][-1].endswith("logs/api.log") and docker == []

    # Something answers, and it is not this one: that is the stack in Docker.
    monkeypatch.setattr("spaider_cli.lib.client.healthy", lambda base=None: True)
    assert runner.invoke(app, ["down"]).exit_code == 0 and len(docker) == 1
    # So is a directory someone names.
    monkeypatch.setattr("spaider_cli.lib.client.healthy", lambda base=None: False)
    assert runner.invoke(app, ["down", "--dir", "."]).exit_code == 0 and len(docker) == 2


def test_the_password_is_not_in_the_arguments_of_a_process(monkeypatch):
    native.write_settings({"NEO4J_PASSWORD": 'a "quoted" \\ password #1'})
    seen = {}

    def run(command, what, **options):
        if "set-initial-password" in command:
            path = Path(command[-1].removeprefix("@"))
            seen.update(command=command, text=path.read_text(), mode=stat.S_IMODE(path.stat().st_mode), path=path)
        return "/java"

    monkeypatch.setattr(native, "_run", run)
    monkeypatch.setattr(native, "_listening", lambda port: bool(seen))
    native._start_neo4j(lambda line: None)
    password = native.settings()["NEO4J_PASSWORD"]
    assert password not in " ".join(seen["command"]) and seen["mode"] == 0o600 and not seen["path"].exists()
    # After "--", a password that starts with a dash is not taken for an option.
    assert seen["text"] == '--\n"' + password.replace("\\", "\\\\").replace('"', '\\"') + '"'


def test_changed_settings_restart_the_api_and_nothing_else(monkeypatch):
    native.write_settings({"LLM_MODEL": "one"})
    (native.home() / "run").mkdir()
    (native.home() / "run/api.settings").write_text(native._state(None))
    monkeypatch.setattr(native, "_api_pid", lambda: os.getpid())
    stopped = []

    def stop(log):
        stopped.append(True)
        raise native.NativeError("far enough")

    monkeypatch.setattr(native, "_stop_api", stop)
    native._start_api(lambda line: None)
    assert stopped == []
    native.write_settings({"LLM_MODEL": "two"})
    with pytest.raises(native.NativeError, match="far enough"):
        native._start_api(lambda line: None)


def test_the_example_settings_point_at_this_machine():
    native.write_settings()
    values = parse_env_text(native.env_file().read_text())
    assert values["LLM_BASE_URL"] == "http://localhost:11434"
    # A value someone chose later is left alone.
    native.write_settings({"LLM_BASE_URL": "http://gpu.example:11434"})
    native.write_settings()
    assert parse_env_text(native.env_file().read_text())["LLM_BASE_URL"] == "http://gpu.example:11434"


def test_doctor_does_not_ask_for_docker(monkeypatch):
    native.write_settings()
    (native.home() / "installed.json").write_text("{}")
    output = runner.invoke(app, ["doctor"]).output
    assert "spaider up --native" in output and "docker daemon" not in output and "not needed for Ollama" in output
