# ruff: noqa: E501
"""Credentials do not get into the memory, whichever way they come."""
from __future__ import annotations

import json
import logging

import pytest

from app.config import settings
from app.core.secret_guard import find_secret
from app.services.learning import record_exchange
from tests.core.test_retired_facts import _rows, judge  # noqa: F401
from tests.core.test_reviews import reviewed  # noqa: F401
from tests.core.test_usage import _mcp

# Put together here, so that no scanner takes this file for a leak.
KEY = "sk-" + "proj-uynch5eOcLDdelznxJ7nm0UUyzEVM3L"
SECRETS = [
    f"Our OpenAI key is {KEY}.", "Deploy with AKIA" + "Q3EGR7ZK5NXW2MPL.", "The token is ghp_" + "a1B2c3D4e5F6" * 3,
    "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA", "The database password is xK9!mPq2zR7w.",
    "DB: postgres://app:s3cr3t" + "pw@db.example/shop", "api_key=9f86d081884c7d659a2feaa0c55ad015",
    "Das Passwort lautet hT7-kL2mn9Qz4", "NEO4J_PASSWORD=f2810b39f9314bbd8f6e409a52901b6f3073",
    "Authorization: Bearer 8f3b1c2d4e5f6a7b8c9d0e1f",
]
KNOWLEDGE = [
    "The password rule asks for 12 characters.", "The API key is stored in 1Password under shop-production.",
    "We rotate the token every 90 days.", "Use sk-your-key-here-replace-me as an example.", "Das Passwort steht im Passwortmanager.",
    "Commit 657f849e740b8b883d2b68c5f00060a9f53296af fixed it.", "The token expires at 2026-12-31T23:59:59Z.",
    "The secret key is documented in docs/operations.md#signing-in-to-the-studio", "The password is in vault/secret/data/shop-prod.",
    "The auth token header is X-Spaider-Ticket-2.", "Open http://localhost:8000/api/v1/mcp.", "The id is 3b3427c2-d7f9-5c36-ac39-c64daeec38cd.",
]


@pytest.mark.parametrize("text", SECRETS)
def test_a_credential_is_recognised(text):
    assert find_secret(text)


@pytest.mark.parametrize("text", KNOWLEDGE)
def test_talking_about_one_is_knowledge(text):
    assert find_secret(text) is None


async def _stored(world) -> str:
    return json.dumps(await _rows(world, "MATCH (n) RETURN properties(n) AS p"), default=str)


async def test_every_way_in_refuses_it(auth_world, judge, openai_stub, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    kb, headers = await auth_world.create_kb(), auth_world.headers(auth_world.owner_key)
    said = SECRETS[0]
    node = {"id": "n", "label": "OpenAI", "type": "CONCEPT", "description": said, "properties": {}}
    ways = [
        ("/ingest", {"text": said}), ("/ingest/sync", {"text": said}), ("/ingest/stream", {"text": said}),
        ("/episodes", {"episodes": [{"content": "Fine."}, {"content": said}]}),
        ("/ingest/graph", {"nodes": [node], "edges": []}),
        ("/ingest/graph/batch", {"payloads": [{"nodes": [node], "edges": []}]}),
    ]
    for path, body in ways:
        response = await auth_world.client.post(f"/api/v1{path}", json={"agent_id": kb["id"], **body}, headers=headers)
        assert response.status_code == 422, (path, response.status_code, response.text)
        assert "what looks like an API key" in response.text and KEY not in response.text, path
    upload = await auth_world.client.post("/api/v1/ingest/file", data={"agent_id": kb["id"]}, files={"file": ("a.txt", said.encode())}, headers=headers)
    assert upload.status_code == 422 and KEY not in upload.text
    for tool, name in (("spaider.remember", "content"), ("spaider.ingest_fact", "text")):
        with pytest.raises(ValueError, match="what looks like an API key") as refused:
            await _mcp(auth_world, kb, tool, kb["api_key"], **{name: said})
        assert KEY not in str(refused.value)
    assert KEY not in await _stored(auth_world) and KEY not in caplog.text
    assert not openai_stub.chat_calls and not judge.prompts


async def test_it_is_not_held_for_review_either(reviewed):  # noqa: F811
    response = await reviewed.ingest(SECRETS[0], expect=422)
    assert KEY not in str(response) and await reviewed.open() == []
    assert KEY not in await _stored(reviewed.world)


async def test_a_question_with_one_is_not_remembered(auth_world):
    kb = await auth_world.create_kb()
    for number, question in enumerate((SECRETS[0], "What is stored?")):
        await record_exchange(auth_world.driver, kb["id"], query_id=str(number), question=question, answer="-", retrieved=[], cited=[])
    stored = await _stored(auth_world)
    assert KEY not in stored and "What is stored?" in stored


async def test_it_can_be_switched_off(auth_world, judge, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "refuse_secrets", False)
    kb = await auth_world.create_kb()
    body = {"agent_id": kb["id"], "text": SECRETS[6]}
    assert (await auth_world.client.post("/api/v1/ingest/sync", json=body, headers=auth_world.headers(kb["api_key"]))).status_code == 200
