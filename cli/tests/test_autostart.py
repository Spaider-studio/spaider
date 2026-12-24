"""Starting at login. What is written is checked here; CI and the machine of a person run the real thing."""
from __future__ import annotations

import json
import plistlib
import shlex
import subprocess
import sys
from pathlib import Path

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
    assert written["ProgramArguments"] == [str(machine), "up", "--native", "--as-installed"]
    assert written["RunAtLoad"] is True and written["AbandonProcessGroup"] is True
    assert runner.invoke(app, ["up", "--native", "--no-at-login"]).exit_code == 0
    assert not autostart.enabled()


def test_linux_starts_it_at_login_and_no_longer(machine, systemctl):
    assert runner.invoke(app, ["up", "--native", "--at-login"]).exit_code == 0
    unit = dict(line.split("=", 1) for line in autostart.file().read_text().splitlines() if "=" in line)
    assert shlex.split(unit["ExecStart"]) == [str(machine), "up", "--native", "--as-installed"]
    assert shlex.split(unit["ExecStop"]) == [str(machine), "down", "--native"]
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


def test_a_login_never_becomes_an_update(monkeypatch):
    started = []
    monkeypatch.setattr(native, "install", lambda *_: pytest.fail("installed something"))
    monkeypatch.setattr(native, "_build_studio", lambda *_: pytest.fail("built something"))
    monkeypatch.setattr(native, "_start_neo4j", lambda log: None)
    monkeypatch.setattr(native, "_start_api", lambda log, checkout: started.append(checkout))
    assert "not installed completely" in runner.invoke(app, ["up", "--native", "--as-installed"]).output
    native.home().mkdir(parents=True)
    for server in ("release:0.0.1", "checkout:/srv/a:b:0123456789abcdef"):
        (native.home() / "installed.json").write_text(json.dumps({"server": server, "neo4j": "5"}))
        assert runner.invoke(app, ["up", "--native", "--as-installed"]).exit_code == 0
    assert started == [None, Path("/srv/a:b")]


def test_it_can_be_ended_although_nothing_can_be_started(systemctl, monkeypatch):
    autostart.enable()
    monkeypatch.setattr(native, "start", lambda *_: pytest.fail("started something"))
    assert runner.invoke(app, ["up", "--native", "--no-at-login"]).exit_code == 0
    assert not autostart.enabled()


def test_a_name_that_systemd_cannot_run_is_said_and_a_percent_sign_is_fine(machine, systemctl, monkeypatch):
    odd = machine.parent / "50% off" / "spaider"
    odd.parent.mkdir()
    odd.touch()
    monkeypatch.setattr(sys, "argv", [str(odd)])
    autostart.enable()
    assert autostart.command() == odd
    monkeypatch.setattr(autostart, "_program", lambda: machine.parent / "Mia's" / "spaider")
    with pytest.raises(native.NativeError, match="Mia's"):
        autostart.enable()


def test_it_is_only_for_the_one_without_docker():
    result = runner.invoke(app, ["up", "--at-login"])
    assert result.exit_code == 1 and "--native" in result.output


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_doctor_notices_a_command_that_has_moved(platform, machine, systemctl, monkeypatch):
    monkeypatch.setattr(sys, "platform", platform)
    assert doctor.check_login_start() is None
    autostart.enable()
    assert doctor.check_login_start().status == "ok"
    machine.unlink()
    assert doctor.check_login_start().status == "fail"
    autostart.file().write_text("rubbish")
    assert doctor.check_login_start().status == "fail"
