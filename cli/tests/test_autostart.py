"""Starting at login. What is written is checked here; CI and the machine of a person run the real thing."""
from __future__ import annotations

import plistlib
import shlex
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from spaider_cli.commands import doctor
from spaider_cli.lib import autostart, client, native
from spaider_cli.main import app

runner = CliRunner(env={"COLUMNS": "200"})


@pytest.fixture(autouse=True)
def machine(tmp_path, monkeypatch):
    home = tmp_path / "a home"
    program = home / ".local" / "bin" / "spaider"
    program.parent.mkdir(parents=True)
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SPAIDER_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(sys, "argv", [str(program)])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(native, "start", lambda checkout, log: None)
    monkeypatch.setattr(client, "accepts", lambda key: True)
    return program


class Systemctl:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.fails = False

    def __call__(self, command, **_):
        self.calls.append(command[2:])
        return subprocess.CompletedProcess(command, int(self.fails), "", "no bus")


@pytest.fixture
def systemctl(monkeypatch):
    fake = Systemctl()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(autostart.subprocess, "run", fake)
    monkeypatch.setattr(native, "running", lambda: False)
    return fake


def test_macos_starts_it_at_login_and_no_longer(machine, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert runner.invoke(app, ["up", "--native", "--at-login"]).exit_code == 0
    written = plistlib.loads(autostart.file().read_bytes())
    assert written["ProgramArguments"] == [str(machine), "up", "--native"]
    assert written["RunAtLoad"] is True and written["AbandonProcessGroup"] is True
    assert str(machine.parent) in written["EnvironmentVariables"]["PATH"].split(":")
    assert runner.invoke(app, ["up", "--native", "--no-at-login"]).exit_code == 0
    assert not autostart.enabled()


def test_linux_starts_it_at_login_and_no_longer(machine, systemctl):
    assert runner.invoke(app, ["up", "--native", "--at-login"]).exit_code == 0
    unit = dict(line.split("=", 1) for line in autostart.file().read_text().splitlines() if "=" in line)
    assert shlex.split(unit["ExecStart"]) == [str(machine), "up", "--native"]
    assert shlex.split(unit["ExecStop"]) == [str(machine), "down"]
    # Without these two, systemd ends what the command has started.
    assert (unit["Type"], unit["RemainAfterExit"]) == ("oneshot", "yes")
    assert runner.invoke(app, ["up", "--native", "--no-at-login"]).exit_code == 0
    assert systemctl.calls == [["daemon-reload"], ["enable", "spaider.service"], ["disable", "spaider.service"]]
    assert not autostart.enabled()


def test_without_systemd_nothing_is_left_behind(systemctl):
    systemctl.fails = True
    result = runner.invoke(app, ["up", "--native", "--at-login"])
    assert result.exit_code == 1 and "no bus" in result.output
    assert not autostart.enabled()


def test_a_checkout_is_named_because_a_login_has_no_directory(machine, systemctl, tmp_path):
    for path in ("backend/pyproject.toml", "docker-compose.yml"):
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).touch()
    autostart.enable(tmp_path)
    start = next(line for line in autostart.file().read_text().splitlines() if line.startswith("ExecStart="))
    assert shlex.split(start.removeprefix("ExecStart="))[-2:] == ["--dir", str(tmp_path)]


def test_it_is_only_for_the_one_without_docker():
    result = runner.invoke(app, ["up", "--at-login"])
    assert result.exit_code == 1 and "--native" in result.output


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_doctor_notices_a_command_that_has_moved(platform, machine, systemctl, monkeypatch):
    monkeypatch.setattr(sys, "platform", platform)
    assert doctor.check_login_start() is None
    autostart.enable(None)
    assert doctor.check_login_start().status == "ok"
    machine.unlink()
    assert doctor.check_login_start().status == "fail"
    autostart.file().write_text("rubbish")
    assert doctor.check_login_start().status == "fail"
