"""`spaider model`, and what `spaider doctor` says about a model that ends."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from spaider_cli.commands import doctor, ops
from spaider_cli.commands import model as model_cmd
from spaider_cli.lib import env, llm, native, stack
from spaider_cli.main import app

ENDS = {"model": "gpt-4o", "on": "2999-01-14", "use": "gpt-6-luna"}
SETTINGS = "LLM_PROVIDER=openai\nLLM_MODEL=gpt-4o\nLLM_API_KEY=sk-secret\nLLM_BASE_URL=\nNEO4J_PASSWORD=p\n"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Installed without Docker, running, and the provider knows every model."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    native.home().mkdir(parents=True)
    native.env_file().write_text(SETTINGS)
    restarts: list[str] = []
    monkeypatch.setattr(native, "installed", lambda: True)
    monkeypatch.setattr(native, "running", lambda: True)
    monkeypatch.setattr(ops.client, "healthy", lambda *a: False)
    monkeypatch.setattr(native, "restart_api", lambda log: restarts.append("api"))
    monkeypatch.setattr(llm, "knows_model", lambda *a: True)
    monkeypatch.setattr(model_cmd.api, "health_report", lambda: {"model_ends": ENDS})
    return SimpleNamespace(restarts=restarts, settings=native.settings, path=tmp_path)


def _run(*arguments):
    result = CliRunner().invoke(app, ["model", *arguments])
    assert "sk-secret" not in result.output
    return result


def test_it_shows_the_model_and_that_it_ends(world):
    output = _run().output
    assert "gpt-4o" in output and "2999-01-14" in output and "spaider model gpt-6-luna" in output


def test_it_changes_the_model_and_nothing_else(world):
    before = world.settings()
    assert _run("gpt-6-luna").exit_code == 0
    after = world.settings()
    assert after.pop("LLM_MODEL") == "gpt-6-luna" and before.pop("LLM_MODEL") == "gpt-4o"
    assert {name: after[name] for name in before} == before
    assert world.restarts == ["api"]


def test_a_name_that_the_provider_does_not_know_changes_nothing(world, monkeypatch):
    monkeypatch.setattr(llm, "knows_model", lambda *a: False)
    result = _run("gpt-6-lunar")
    assert result.exit_code == 1 and world.settings()["LLM_MODEL"] == "gpt-4o" and world.restarts == []
    assert _run("gpt-6-lunar", "--force").exit_code == 0
    assert world.settings()["LLM_MODEL"] == "gpt-6-lunar"


def test_it_does_not_start_what_was_stopped(world, monkeypatch):
    monkeypatch.setattr(native, "running", lambda: False)
    result = _run("gpt-6-luna")
    assert result.exit_code == 0 and world.restarts == [] and "spaider up --native" in result.output


def test_in_docker_only_what_runs_is_started_again(world, monkeypatch):
    monkeypatch.setattr(native, "running", lambda: False)
    monkeypatch.setattr(native, "installed", lambda: False)
    (world.path / "docker-compose.yml").write_text("image: spaider-backend\n")
    (world.path / ".env").write_text(SETTINGS)
    calls = []

    def compose(root, *arguments, **options):
        calls.append(arguments)
        return SimpleNamespace(returncode=0, stdout="backend-lite\nneo4j\n")

    monkeypatch.setattr(stack, "compose", compose)
    assert _run("gpt-6-luna").exit_code == 0
    assert env.parse_env_text((world.path / ".env").read_text())["LLM_MODEL"] == "gpt-6-luna"
    assert calls[-1][0] == "up" and calls[-1][-2:] == ("backend-lite", "neo4j")


def test_when_docker_is_what_runs_the_stopped_one_is_left_alone(world, monkeypatch):
    monkeypatch.setattr(native, "running", lambda: False)
    monkeypatch.setattr(ops.client, "healthy", lambda *a: True)
    assert _run("gpt-6-luna").exit_code == 1  # no stack in Docker to be found here
    assert world.settings()["LLM_MODEL"] == "gpt-4o"


def test_the_stack_of_somebody_else_is_left_alone(world, monkeypatch):
    monkeypatch.setattr(native, "running", lambda: False)
    monkeypatch.setattr(native, "installed", lambda: False)
    (world.path / "docker-compose.yml").write_text("services: {shop: {image: shop}}\n")
    (world.path / ".env").write_text("SHOP=1\n")
    assert _run("gpt-6-luna").exit_code == 1
    assert _run("gpt-6-luna", "--dir", str(world.path)).exit_code == 1
    assert (world.path / ".env").read_text() == "SHOP=1\n"


def test_a_named_directory_counts_even_if_the_other_one_runs(world, monkeypatch):
    named = world.path / "docker"
    named.mkdir()
    (named / "docker-compose.yml").write_text("image: spaider-backend\n")
    (named / ".env").write_text(SETTINGS)
    monkeypatch.setattr(stack, "compose", lambda *a, **k: SimpleNamespace(returncode=0, stdout=""))
    assert _run("gpt-6-luna", "--dir", str(named)).exit_code == 0
    assert world.settings()["LLM_MODEL"] == "gpt-4o" and world.restarts == []
    assert env.parse_env_text((named / ".env").read_text())["LLM_MODEL"] == "gpt-6-luna"


def test_an_older_server_is_updated_first(world, monkeypatch):
    monkeypatch.setattr(model_cmd.api, "health_report", lambda: {"version": "0.8.0"})
    result = _run("gpt-6-luna")
    assert result.exit_code == 1 and "older" in result.output and world.settings()["LLM_MODEL"] == "gpt-4o"


def test_a_model_for_side_jobs_is_set_by_hand():
    assert "LLM_FAST_MODEL=gpt-6-luna" in model_cmd.how_to_change({**ENDS, "setting": "LLM_FAST_MODEL"})


def test_without_a_spaider_it_sets_nothing_up(world, monkeypatch):
    monkeypatch.setattr(native, "running", lambda: False)
    monkeypatch.setattr(native, "installed", lambda: False)
    result = _run("gpt-6-luna")
    assert result.exit_code == 1 and "spaider init" in result.output
    assert not stack.stack_home().exists()


@pytest.mark.parametrize(("day", "status"), [("2999-01-14", "warn"), ("2020-01-14", "fail")])
def test_the_doctor_names_the_day_and_the_command(monkeypatch, day, status):
    monkeypatch.setattr(doctor.api_client, "health_report", lambda: {"model_ends": {**ENDS, "on": day}})
    result = doctor.check_model()
    assert result.status == status and day in result.detail and "spaider model gpt-6-luna" in result.detail


@pytest.mark.parametrize("report", [None, {}, {"model_ends": None}])
def test_the_doctor_is_silent_for_a_model_that_stays_and_for_older_servers(monkeypatch, report):
    monkeypatch.setattr(doctor.api_client, "health_report", lambda: report)
    assert doctor.check_model() is None


@pytest.mark.parametrize(("day", "status"), [("2999-01-14", "warn"), ("2020-01-14", "fail")])
def test_the_doctor_names_a_trained_model_that_ends(monkeypatch, day, status):
    report = {"model_ends": None, "trained_model_ends": {"from": "gpt-4o-mini", "on": day}}
    monkeypatch.setattr(doctor.api_client, "health_report", lambda: report)
    result = doctor.check_trained_model()
    assert result.status == status and day in result.detail and "gpt-4o-mini" in result.detail
    assert "spaider finetune rollback" in result.detail
    assert doctor.check_model() is None


@pytest.mark.parametrize("report", [None, {}, {"trained_model_ends": None}])
def test_the_doctor_is_silent_without_a_trained_model_that_ends(monkeypatch, report):
    monkeypatch.setattr(doctor.api_client, "health_report", lambda: report)
    assert doctor.check_trained_model() is None
