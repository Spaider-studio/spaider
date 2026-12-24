# ruff: noqa: E501
"""How often a knowledge base is used, and by whom. Counts only."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.api.v1 import mcp_server
from app.core.jobs import drain_background
from app.services.audit_store import AuditStore
from tests.core.test_retired_facts import _rows, judge  # noqa: F401

SECRET = "The charger is in bay four."


@pytest.fixture
async def kb(auth_world, judge, openai_stub):  # noqa: F811
    created = await auth_world.create_kb("memory")
    created["editor"] = await auth_world.member(created["id"], "editor")
    return created


async def _mcp(world, kb, tool, key, **arguments):
    tokens = mcp_server._AGENT_ID.set(kb["id"]), mcp_server._PRINCIPAL.set(await world.identity.resolve_key(key))
    try:
        await mcp_server.call_tool(tool, arguments)
    finally:
        mcp_server._AGENT_ID.reset(tokens[0])
        mcp_server._PRINCIPAL.reset(tokens[1])
    await drain_background()


async def _usage(world, kb, key=None, expect=200, **params):
    response = await world.client.get("/api/v1/analytics/usage", params={"agent_id": kb["id"], **params}, headers=world.headers(key or world.owner_key))
    assert response.status_code == expect, response.text
    return response.json()


async def test_what_agents_do_is_in_the_audit_log_without_what_they_said(auth_world, kb):
    """Until 0.6 only the REST API was recorded, so the main way of using SpAIder left no trace."""
    key = kb["api_key"]
    await _mcp(auth_world, kb, "spaider.remember", key, content=SECRET)
    await _mcp(auth_world, kb, "spaider.recall", key, query="Where is the charger?")
    await _mcp(auth_world, kb, "spaider.query", key, question="Where is the charger?")
    rows = await _rows(auth_world, "MATCH (e:AuditEvent {agent_id: $kb}) RETURN e.event_type AS type, e.payload AS payload, e.workflow_id AS run", kb=kb["id"])
    assert {row["type"] for row in rows} == {"note_stored", "memory_searched", "query_received", "query_answered"}
    assert not any("charger" in row["payload"].lower() for row in rows)
    assert len({row["run"] for row in rows if row["type"].startswith("query_")}) == 1


async def test_usage_counts_by_day_and_by_person(auth_world, kb):
    await _mcp(auth_world, kb, "spaider.remember", kb["api_key"], content=SECRET)
    for _ in range(2):
        await _mcp(auth_world, kb, "spaider.recall", kb["editor"]["api_key"], query="Where is the charger?")
    store = AuditStore(auth_world.driver)
    await store.record_event("old", kb["id"], "query_received", {"actor_id": kb["editor"]["id"]})
    await _rows(auth_world, "MATCH (e:AuditEvent {workflow_id: 'old'}) SET e.timestamp = '2020-01-01T00:00:00+00:00'")

    found = await _usage(auth_world, kb, days=7)
    assert len(found["days"]) == 7 and found["complete"] is True
    assert found["days"][-1] == {"day": datetime.now(timezone.utc).date().isoformat(), "written": 1, "asked": 2}
    assert not any(day["written"] or day["asked"] for day in found["days"][:-1])
    assert [(item["written"], item["asked"]) for item in found["people"]] == [(0, 2), (1, 0)]
    assert found["people"][0]["id"] == kb["editor"]["id"] and found["people"][0]["name"]
    assert "charger" not in str(found)


async def test_who_may_see_the_usage(auth_world, kb):
    auditor = await auth_world.member(kb["id"], "auditor")
    await _usage(auth_world, kb, auditor["api_key"])
    await _usage(auth_world, kb, kb["editor"]["api_key"], expect=403)
