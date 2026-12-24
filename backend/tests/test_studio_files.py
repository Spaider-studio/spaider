"""The Studio as plain files on the API's own address."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import studio_files


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name, text in {
        "index.html": "start", "404.html": "nothing here", "studio.html": "the studio", "studio/data.txt": "data", "_next/static/a.js": "1",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    monkeypatch.setattr(studio_files, "FILES", tmp_path)
    app = FastAPI()

    @app.get("/api/v1/thing")
    def thing():
        return {"thing": 1}

    studio_files.mount(app)
    return TestClient(app)


def test_pages_have_their_own_address(client):
    assert client.get("/").text == "start"
    assert client.get("/studio", follow_redirects=False).text == "the studio"
    assert client.get("/studio/data.txt").text == "data"
    missing = client.get("/nothing")
    assert (missing.status_code, missing.text) == (404, "nothing here")


def test_the_api_stays_the_api(client):
    assert client.get("/api/v1/thing").json() == {"thing": 1}
    unknown = client.get("/api/v1/other")
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "Not Found"})


def test_the_api_still_corrects_a_slash(client):
    """As a mount at "/", the Studio answered these with 404, among them the MCP address that every editor has."""
    assert client.get("/api/v1/thing/", follow_redirects=False).headers["location"].endswith("/api/v1/thing")


def test_a_new_version_is_seen_at_once_and_unchanged_files_are_kept(client):
    assert client.get("/studio").headers["cache-control"] == "no-cache"
    assert "immutable" in client.get("/_next/static/a.js").headers["cache-control"]
    assert "frame-ancestors 'none'" in client.get("/studio").headers["content-security-policy"]


def test_files_outside_are_not_served(client, tmp_path):
    (tmp_path.parent / "secret").write_text("secret")
    assert client.get("/../secret").status_code == client.get("/%2e%2e/secret").status_code == 404
    (tmp_path.parent / "page.html").write_text("secret")
    assert client.get("/%2e%2e/page").status_code == 404


def test_without_the_files_the_api_is_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(studio_files, "FILES", tmp_path / "none")
    app = FastAPI()
    studio_files.mount(app)
    assert not studio_files.included()
    assert TestClient(app).get("/").json() == {"detail": "Not Found"}
