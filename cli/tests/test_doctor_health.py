"""`spaider doctor` must not say "All clear" while a service is broken."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from spaider_cli.commands import doctor


def _body(**services):
    return {"status": "degraded", "healthy": True, "services": services}


def test_a_service_that_is_down_is_reported_even_though_the_api_answers():
    body = _body(neo4j="ok", redis="ok", kafka="unavailable", vector_index="ok")

    with patch.object(doctor.api_client, "health_report", return_value=body):
        result = doctor.check_backend_health()

    assert result.status != "ok"
    assert "kafka" in result.detail


def test_a_missing_vector_index_is_reported():
    body = _body(neo4j="ok", redis="ok", kafka="ok", vector_index="unavailable")

    with patch.object(doctor.api_client, "health_report", return_value=body):
        result = doctor.check_backend_health()

    assert result.status != "ok"
    assert "vector_index" in result.detail


def test_services_that_are_switched_off_are_not_a_problem():
    body = {"status": "ok", "healthy": True, "services": {"neo4j": "ok", "kafka": "disabled", "vector_index": "ok"}}

    with patch.object(doctor.api_client, "health_report", return_value=body):
        result = doctor.check_backend_health()

    assert result.status == "ok"


def test_an_unreachable_api_is_still_a_failure():
    with patch.object(doctor.api_client, "health_report", return_value=None):
        result = doctor.check_backend_health()

    assert result.status == "fail"


@pytest.mark.parametrize("free, status", [(50, None), (0.5, "warn")])
def test_a_disk_that_is_almost_full_is_said_before_the_database_stops(monkeypatch, tmp_path, free, status):
    monkeypatch.setattr(doctor.shutil, "disk_usage", lambda _: SimpleNamespace(free=free * 1024**3))
    result = doctor.check_disk(tmp_path)
    assert (result and result.status) == status


def test_a_good_key_is_not_called_wrong_while_the_database_is_away(monkeypatch):
    monkeypatch.setattr(doctor.config_lib, "api_key", lambda: "sk-spaider-test")
    monkeypatch.setattr(doctor.config_lib, "api_base", lambda: "http://x/api/v1")
    monkeypatch.setattr(doctor, "client_headers", dict)
    answer = httpx.Response(503, json={"detail": "The database can't be reached."})
    monkeypatch.setattr(doctor.httpx, "get", lambda *a, **k: answer)
    result = doctor.check_login()
    assert result.status == "warn"
    assert "The database can't be reached." in result.detail
