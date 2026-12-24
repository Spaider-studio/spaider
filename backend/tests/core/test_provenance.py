# ruff: noqa: E501, F811
"""Every result says when it was written, by whom, and whether a person approved it. And: is it still true?"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.api.v1 import ingest as ingest_module
from app.api.v1 import mcp_server
from app.services.wording import conflicts
from tests.core.test_automatic_replacement import _FindsNothing
from tests.core.test_retired_facts import _facts, _rows, _settle, judge  # noqa: F401
from tests.core.test_reviews import reviewed  # noqa: F401

HEROKU, FLY = "We deploy the shop with Heroku.", "We deploy the shop with Fly.io instead of Heroku."


@pytest.fixture
def plain(monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _FindsNothing())


async def _recall(kb, query, who="reader"):
    await _settle(kb.world)
    body = {"agent_id": kb.kb["id"], "query": query}
    return (await kb.world.client.post("/api/v1/recall", json=body, headers=kb.world.headers(kb.keys[who]))).json()["results"]


async def test_a_result_says_who_wrote_it_and_who_approved_it(reviewed, plain):
    await reviewed.ingest(HEROKU, who="editor", expect=200)
    proposal = await reviewed.propose(FLY)
    await reviewed.decide(proposal, "accept", replaces=[HEROKU])
    # The replaced one is never beside the new one.
    [hit] = await _recall(reviewed, "How do we deploy the shop?")
    assert hit["text"] == FLY and hit["written_at"][:10] == datetime.now(timezone.utc).date().isoformat()
    assert hit["written_by"] and hit["approved_by"] and hit["approved_by"] != hit["written_by"] and hit["approved_at"]
    # Undone, it was never approved.
    await reviewed.decide(proposal, "revert")
    [hit] = await _recall(reviewed, "How do we deploy the shop?")
    assert hit["text"] == HEROKU and hit["approved_at"] is None and hit["written_by"]


async def test_an_agent_and_an_answer_get_the_same(reviewed, plain, openai_stub, monkeypatch):
    await reviewed.decide(await reviewed.propose(HEROKU), "accept")
    await _settle(reviewed.world)
    openai_stub.reply = lambda messages: '{"is_sufficient": true, "confidence": 0.9}' if "is_sufficient" in str(messages) else "With Heroku [n1]."
    tokens = mcp_server._AGENT_ID.set(reviewed.kb["id"]), mcp_server._PRINCIPAL.set(await reviewed.world.identity.resolve_key(reviewed.keys["reader"]))
    try:
        found = json.loads((await mcp_server.call_tool("spaider.recall", {"query": "How do we deploy the shop?"}))[0].text)
        answer = (await mcp_server.call_tool("spaider.query", {"question": "How do we deploy the shop?"}))[0].text
    finally:
        mcp_server._AGENT_ID.reset(tokens[0])
        mcp_server._PRINCIPAL.reset(tokens[1])
    assert found[0]["approved_by"] and found[0]["written_at"]
    assert f"- {HEROKU} [written {found[0]['written_at'][:10]} by {found[0]['written_by']}, approved by {found[0]['approved_by']}]" in answer
    response = await reviewed.world.client.post("/api/v1/query", json={"agent_id": reviewed.kb["id"], "question": "How do we deploy the shop?"}, headers=reviewed.world.headers(reviewed.keys["reader"]))
    [cited] = response.json()["citations"]
    assert cited["approved_by"] == found[0]["approved_by"] and cited["written_at"]


async def test_another_knowledge_base_does_not_tell_names(reviewed, plain):
    world = reviewed.world
    await reviewed.ingest(HEROKU, who="editor", expect=200)
    other = await world.create_kb("other")
    owner = world.headers(world.owner_key)
    grant = (await world.client.post("/api/v1/federation/grants", json={"source_kb": reviewed.kb["id"], "target_kb": other["id"]}, headers=owner)).json()
    await world.client.post(f"/api/v1/federation/grants/{grant['id']}/approve", json={}, headers=owner)
    await _settle(world)
    body = {"agent_id": other["id"], "query": "How do we deploy the shop?", "federated": True}
    hits = (await world.client.post("/api/v1/recall", json=body, headers=owner)).json()["results"]
    [hit] = [item for item in hits if item["type"] == "node"]
    assert hit["written_at"] and hit["written_by"] is None and hit["source"] is None


# ── A proposal that contradicts something ─────────────────────────────────


@pytest.mark.parametrize(("new", "old", "expected"), [
    (FLY, HEROKU, True), ("Shipping takes 5 days.", "Shipping takes 14 days.", True),
    ("The owner of the billing service is Team Heron.", "The owner of the billing service is Team Falcon.", True),
    ("Das Büro ist in Berlin.", "Das Büro ist in Bonn.", True),
    ("Sara merged PR 231 into the shop.", "Sara merged PR 216 into the shop.", False),
    ("The search index supports Polish.", "The search index supports German.", False),
    ("The shop has a dark theme.", HEROKU, False), (HEROKU, HEROKU, False),
])
def test_what_can_hardly_both_be_true(new, old, expected):
    assert conflicts(new, old) is expected


async def test_a_proposal_that_contradicts_something_current_is_marked(reviewed, plain):
    await reviewed.ingest("Shipping takes 14 days.", who="editor", expect=200)
    await _settle(reviewed.world)
    marked = await reviewed.propose("Shipping takes 5 days.")
    unmarked = await reviewed.propose("The canteen is on the second floor.")
    await _settle(reviewed.world)
    listed = {item["id"]: item["conflicts"] for item in await reviewed.open()}
    assert listed == {marked: 1, unmarked: None}
    view = (await reviewed.call("GET", f"/reviews/{marked}", "steward")).json()
    assert view["related"][0]["conflicts"] is True and view["related"][0]["written_by"] and view["related"][0]["written_at"]
    assert view["created_by_name"] and "source" in view


# ── Still true? ───────────────────────────────────────────────────────────


async def _age(kb, text, days, **more):
    at = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    await _rows(kb.world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT', description: $text}) SET f.created_at = $at, f += $more", kb=kb.kb["id"], text=text, at=at, more=more)


async def _asked(kb, who="steward", **params):
    response = await kb.call("GET", "/reviews/still-true", who, agent_id=kb.kb["id"], **params)
    assert response.status_code == 200, response.text
    return response.json()


async def _say(kb, fact_id, holds, who="steward", expect=200):
    response = await kb.world.client.post(f"/api/v1/reviews/still-true/{fact_id}", params={"agent_id": kb.kb["id"]}, json={"still_true": holds}, headers=kb.world.headers(kb.keys[who]))
    assert response.status_code == expect, response.text
    return response.json()


@pytest.fixture
async def old(reviewed, plain):
    for text in ("The canteen is on the second floor.", HEROKU, "The office is in Bonn."):
        await reviewed.ingest(text, who="editor", expect=200)
    await _age(reviewed, "The canteen is on the second floor.", 400)
    await _age(reviewed, HEROKU, 300)
    # Old, but used last week.
    await _age(reviewed, "The office is in Bonn.", 500, last_activation=(datetime.now(timezone.utc) - timedelta(days=7)).isoformat())
    return reviewed


async def test_it_lists_what_nobody_touched_oldest_first(old):
    found = await _asked(old)
    assert [item["text"] for item in found["facts"]] == ["The canteen is on the second floor.", HEROKU]
    assert (found["after_days"], found["total"], found["may_decide"]) == (180, 2, True) and found["facts"][0]["written_by"]
    assert (await _asked(old, limit=1))["total"] == 2
    assert (await _asked(old, "reader"))["may_decide"] is False
    # Nothing has happened to them.
    assert not any((await _facts(old.world, old.kb)).values())


async def test_keeping_one_can_be_undone(old):
    fact = (await _asked(old))["facts"][0]
    before = await old.snapshot()
    decision = await _say(old, fact["id"], True)
    assert decision["kind"] == "check" and decision["result"] == {"kept": [fact["text"]]} and decision["actions"] == ["revert", "erase"]
    assert [item["text"] for item in (await _asked(old))["facts"]] == [HEROKU]
    await old.decide(decision["id"], "revert")
    assert len((await _asked(old))["facts"]) == 2 and await old.snapshot() == before


async def test_retiring_one_can_be_undone(old):
    fact = (await _asked(old))["facts"][1]
    before = await old.snapshot()
    decision = await _say(old, fact["id"], False)
    assert (await _facts(old.world, old.kb))[HEROKU] is True
    assert HEROKU not in [hit["text"] for hit in await _recall(old, "How do we deploy the shop?")]
    assert decision["id"] in [item["id"] for item in await old.open(status="decided")]
    view = await old.decide(decision["id"], "revert")
    assert view["result"]["restored"] == [HEROKU]
    assert await old.snapshot() == before
    await _say(old, "nobody", False, expect=404)


async def test_who_may_say_so(old):
    fact = (await _asked(old))["facts"][0]["id"]
    for who in ("reader", "contributor", "agent", "editor-agent"):
        await _say(old, fact, True, who, expect=403)
    await _say(old, fact, True, "editor")


async def test_every_knowledge_base_can_have_its_own_span(old):
    async def change(days, who="steward"):
        return (await old.world.client.put("/api/v1/reviews/still-true", params={"agent_id": old.kb["id"]}, json={"after_days": days}, headers=old.world.headers(old.keys[who]))).status_code

    assert await change(365, "editor") == 403 and await change(-1) == 422
    assert await change(365) == 200
    assert [item["text"] for item in (await _asked(old))["facts"]] == ["The canteen is on the second floor."]
    assert await change(0) == 200
    assert (await _asked(old))["facts"] == [] and (await _asked(old))["after_days"] == 0


async def test_facts_above_the_clearance_are_not_counted(old):
    await _rows(old.world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) SET f.clearance_level = 5", kb=old.kb["id"])
    assert (await _asked(old, "editor"))["total"] == 0


@pytest.mark.parametrize(("mode", "says"), [("off", False), ("contributors", False), ("everyone", True)])
async def test_a_missing_approval_is_only_mentioned_where_one_is_needed(reviewed, plain, openai_stub, mode, says):
    """Agents told people with every answer that nobody had approved it, where nobody has to."""
    await reviewed.ingest(HEROKU, who="editor", expect=200)
    await _settle(reviewed.world)
    await reviewed.call("PUT", f"/reviews/mode?agent_id={reviewed.kb['id']}", "steward", mode=mode)
    openai_stub.reply = lambda messages: '{"is_sufficient": true, "confidence": 0.9}' if "is_sufficient" in str(messages) else "With Heroku [n1]."
    tokens = mcp_server._AGENT_ID.set(reviewed.kb["id"]), mcp_server._PRINCIPAL.set(await reviewed.world.identity.resolve_key(reviewed.keys["reader"]))
    try:
        found = (await mcp_server.call_tool("spaider.recall", {"query": "How do we deploy the shop?"}))[0].text
        answer = (await mcp_server.call_tool("spaider.query", {"question": "How do we deploy the shop?"}))[0].text
    finally:
        mcp_server._AGENT_ID.reset(tokens[0])
        mcp_server._PRINCIPAL.reset(tokens[1])
    assert "Heroku" in found and "written_at" in found and "null" not in found.split("written_at")[1]
    assert ("approv" in found, "approv" in answer) == (says, says)
    assert "approv" not in mcp_server.SERVER_INSTRUCTIONS
