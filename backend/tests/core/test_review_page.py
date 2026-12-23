# ruff: noqa: E501, F811
"""What a page for reviews relies on: it shows what is waiting, and offers exactly what the server allows."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.api.v1 import ingest as ingest_module
from app.core.jobs import drain_background
from app.services import review_service
from app.services.review_service import ReviewService
from tests.core.test_automatic_replacement import _Pairs
from tests.core.test_retired_facts import NEW, OLD, _facts, _rows, judge  # noqa: F401
from tests.core.test_reviews import no_judge, reviewed  # noqa: F401

VERBS = ("accept", "reject", "keep-both", "revert", "erase")


async def _mode(kb, mode):
    await _rows(kb.world, "MATCH (a:SystemAgent {agent_id: $kb}) SET a.review_mode = $mode", kb=kb.kb["id"], mode=mode)


async def _set(kb, proposal, **fields):
    await _rows(kb.world, "MATCH (p:Proposal {id: $id}) SET p += $fields", id=proposal, fields=fields)


@pytest.fixture
async def everything(reviewed, monkeypatch):
    """One entry in every state, and more people than usual."""
    kb = reviewed
    for name, role, clearance in (("auditor", "auditor", 5), ("public-steward", "steward", 1)):
        kb.keys[name] = (await kb.world.member(kb.kb["id"], role, clearance_level=clearance))["api_key"]
    entries = {}
    for state in ("open", "accepted", "rejected", "reverted", "outdated", "erased", "applying", "cut off", "secret"):
        entries[state] = await kb.propose(f"The {state} server runs in Frankfurt.")
    await kb.decide(entries["accepted"], "accept")
    await kb.decide(entries["rejected"], "reject")
    await kb.decide(entries["reverted"], "accept")
    await kb.decide(entries["reverted"], "revert")
    await kb.decide(entries["erased"], "reject")
    assert (await kb.call("DELETE", f"/reviews/{entries['erased']}/text")).status_code == 204
    await _set(kb, entries["outdated"], status="outdated")
    await _set(kb, entries["secret"], clearance=3)
    now = datetime.now(timezone.utc)
    await _set(kb, entries["applying"], status="applying", claimed_at=now.isoformat())
    await _set(kb, entries["cut off"], status="applying", claimed_at=(now - timedelta(minutes=11)).isoformat())
    await _mode(kb, "everyone")
    entries["an editor's own"] = await kb.propose("The spare server runs in Rome.", who="editor")

    await _mode(kb, "off")
    monkeypatch.setattr(ingest_module, "_compressor", _Pairs())
    for name, what in (("dispute", "Tarnok"), ("kept", "Vexa"), ("dispute cut off", "Orla")):
        await kb.ingest(f"{what} supports English.", who="editor", expect=200)
        await kb.ingest(f"{what} supports Polish.", who="contributor", expect=200)
        entries[name] = (await kb.open("contributor"))[0]["id"]
    await kb.decide(entries["kept"], "keep-both")
    await _set(kb, entries["dispute cut off"], status="applying", claimed_at=(now - timedelta(minutes=11)).isoformat())
    for text in ("Brelanda supports English.", "Brelanda supports Polish."):
        await kb.ingest(text, who="editor", expect=200)
    entries["an editor's own dispute"] = (await kb.open())[0]["id"]
    entries["automatic"] = await _copy(kb, entries["dispute"], status="automatic")
    kb.entries = entries
    return kb


async def _copy(kb, proposal, **fields):
    await _rows(kb.world, "MATCH (p:Proposal {id: $id}) CREATE (c:Proposal {id: $new}) SET c += p {.*, id: $new}, c += $fields", id=proposal, new="c0c0c0c0c0", fields=fields)
    return "c0c0c0c0c0"


async def test_exactly_what_is_offered_is_allowed(everything, monkeypatch):
    """For everyone, every state and every setting, each route is called and its answer compared with the offer."""
    kb = everything

    async def stops_here(self, proposal, expected, fields):
        rows = await _rows(kb.world, "MATCH (p:Proposal {id: $id}) RETURN p.status AS status, p.claimed_at AS at", id=proposal["id"])
        stale = rows[0]["status"] == "applying" and rows[0]["at"] < (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        raise HTTPException(418 if rows[0]["status"] in expected or fields.get("status") == "applying" and stale else 409)

    monkeypatch.setattr(ReviewService, "_move", stops_here)
    monkeypatch.setattr(review_service, "ERASE_PROPOSAL", "")
    offered_somewhere = set()

    async def allowed(who, proposal, verb):
        if verb == "erase":
            return (await kb.call("DELETE", f"/reviews/{proposal}/text", who)).status_code == 204
        response = await kb.call("POST", f"/reviews/{proposal}/{verb}", who)
        assert response.status_code in (403, 409, 418, 422), response.text
        return response.status_code == 418

    for mode in ("off", "everyone"):
        await _mode(kb, mode)
        for who in ("agent", "contributor", "editor", "steward", "public-steward", "owner", "reader", "auditor", "editor-agent"):
            response = await kb.call("GET", "/reviews", who, agent_id=kb.kb["id"], status="all")
            shown = {item["id"]: item["actions"] for item in response.json().get("reviews", [])}
            for state, proposal in kb.entries.items():
                offer = shown.get(proposal, [])
                really = [verb for verb in VERBS if await allowed(who, proposal, verb)]
                if state == "erased":
                    really.remove("erase") if "erase" in really else None  # harmless, and pointless to offer
                assert sorted(offer) == sorted(really), (mode, who, state)
                offered_somewhere |= {(state, verb) for verb in offer}
                if proposal in shown:
                    assert (await kb.call("GET", f"/reviews/{proposal}", who)).json()["actions"] == offer
    assert {verb for _, verb in offered_somewhere} == set(VERBS)
    assert ("cut off", "accept") in offered_somewhere and ("applying", "accept") not in offered_somewhere


async def test_the_count_is_what_waits_for_me(everything):
    kb = everything
    for mode in ("off", "everyone"):
        await _mode(kb, mode)
        for who in ("agent", "contributor", "editor", "steward", "public-steward", "owner", "reader", "auditor", "editor-agent"):
            page = (await kb.call("GET", "/reviews", who, agent_id=kb.kb["id"], limit=500)).json()
            mine = sum(1 for item in page.get("reviews", []) if item["actions"])
            counted = (await kb.call("GET", "/reviews/count", who)).json()
            assert counted == {"waiting": mine, "knowledge_bases": [{"agent_id": kb.kb["id"], "waiting": mine}] if mine else []}, (mode, who)
    # In another knowledge base, where only the owner has a say.
    before = {who: (await kb.call("GET", "/reviews/count", who)).json()["waiting"] for who in ("steward", "owner")}
    second = await kb.world.create_kb("second")
    await _rows(kb.world, "MATCH (p:Proposal {id: $id}) CREATE (c:Proposal {id: 'second'}) SET c += p {.*, id: 'second', agent_id: $kb}", id=kb.entries["open"], kb=second["id"])
    assert (await kb.call("GET", "/reviews/count", "steward")).json()["waiting"] == before["steward"] > 0
    counted = (await kb.call("GET", "/reviews/count", "owner")).json()
    assert counted["waiting"] == before["owner"] + 1 and {"agent_id": second["id"], "waiting": 1} in counted["knowledge_bases"]


async def test_a_dispute_that_is_over_is_not_counted(everything):
    kb = everything

    async def count():
        return (await kb.call("GET", "/reviews/count", "owner")).json()["waiting"]

    before = await count()
    await _rows(kb.world, "MATCH ()-[r:RELATION {agent_id: $kb}]->() WHERE r.properties CONTAINS 'Tarnok supports English' SET r.superseded = true", kb=kb.kb["id"])
    # Counting changes nothing, reading the list closes them. Both agree.
    after = await count()
    assert after < before and after == sum(bool(item["actions"]) for item in await kb.open("owner")) == await count()


async def test_going_through_the_pages_shows_each_entry_once(reviewed):
    proposals = [await reviewed.propose(f"Server {i} runs in Frankfurt.") for i in range(7)]
    # Written in the same instant.
    for proposal in proposals[2:5]:
        await _set(reviewed, proposal, created_at="2026-01-01T00:00:00+00:00")
    seen, last = [], {}
    for _ in range(10):
        page = (await reviewed.call("GET", "/reviews", agent_id=reviewed.kb["id"], limit=2, **last)).json()
        seen += [item["id"] for item in page["reviews"]]
        if len(seen) == 2:
            await reviewed.propose("This one arrives in between.")
        if not page["more"]:
            break
        last = {"before": seen[-1]}
    assert len(seen) == 7 and set(seen) == set(proposals)
    page = (await reviewed.call("GET", "/reviews", agent_id=reviewed.kb["id"], before="nonsense")).json()
    assert page["reviews"] == [] and page["more"] is False


async def test_decided_ones_are_listed_together(everything):
    listed = {item["status"] for item in await everything.open(status="decided")}
    assert listed == {"accepted", "rejected", "reverted", "kept_both", "outdated"}


async def test_accepting_without_waiting_for_the_model(reviewed, no_judge, monkeypatch):
    kb, go = reviewed, asyncio.Event()
    extract = ingest_module._compressor.extract

    async def slow(*args, **kwargs):
        await go.wait()
        return await extract(*args, **kwargs)

    proposal = await kb.propose(NEW)
    monkeypatch.setattr(ingest_module._compressor, "extract", slow)
    # What can be refused is refused at once.
    await kb.decide(proposal, "accept", expect=409, wait=False, replaces=["Nobody said that."])
    response = await kb.call("POST", f"/reviews/{proposal}/accept", wait=False)
    assert response.status_code == 202 and response.json()["status"] == "applying" and response.json()["actions"] == []
    assert (await kb.open())[0]["status"] == "applying"
    assert (await kb.call("POST", f"/reviews/{proposal}/accept", "steward", wait=False)).status_code == 409
    go.set()
    await drain_background()
    view = (await kb.call("GET", f"/reviews/{proposal}")).json()
    assert view["status"] == "accepted" and "revert" in view["actions"] and view["decided_by_name"]
    assert await _facts(kb.world, kb.kb) == {NEW: False}


async def test_a_failure_in_the_background_is_shown(reviewed, no_judge, monkeypatch):
    async def broken(*args, **kwargs):
        raise ConnectionError("model at http://key@host is down")

    before = await reviewed.snapshot()
    proposal = await reviewed.propose(NEW)
    with monkeypatch.context() as patch:
        patch.setattr(ingest_module._compressor, "extract", broken)
        await reviewed.decide(proposal, "accept", expect=202, wait=False)
    (item,) = await reviewed.open()
    assert item["status"] == "open" and item["error"] == "ConnectionError" and "accept" in item["actions"]
    assert await reviewed.snapshot() == before
    # The old error is not shown while the next attempt runs.
    assert (await reviewed.call("POST", f"/reviews/{proposal}/accept", wait=False)).json()["error"] is None
    await drain_background()


async def test_a_slow_approval_is_not_taken_for_an_interrupted_one(reviewed, no_judge, monkeypatch):
    monkeypatch.setattr(review_service, "_CLAIM_EXPIRES", timedelta(seconds=0.5))
    monkeypatch.setattr(review_service, "_CLAIM_RENEWED_EVERY", 0.1)
    extract = ingest_module._compressor.extract

    async def slow(*args, **kwargs):
        await asyncio.sleep(1.5)
        return await extract(*args, **kwargs)

    monkeypatch.setattr(ingest_module._compressor, "extract", slow)
    proposal = await reviewed.propose(NEW)
    assert (await reviewed.call("POST", f"/reviews/{proposal}/accept", wait=False)).status_code == 202
    await asyncio.sleep(1)
    for verb in ("accept", "revert"):
        assert (await reviewed.call("POST", f"/reviews/{proposal}/{verb}", "steward")).status_code == 409
    await drain_background()
    assert (await reviewed.call("GET", f"/reviews/{proposal}")).json()["status"] == "accepted"
    rows = await _rows(reviewed.world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) RETURN f.id AS id", kb=reviewed.kb["id"])
    assert len(rows) == 1


async def test_who_wrote_the_older_statement_and_when(reviewed):
    await _mode(reviewed, "off")
    await reviewed.ingest(OLD, who="editor", expect=200)
    await reviewed.ingest(NEW, who="contributor", expect=200)
    (dispute,) = await reviewed.open()
    editor = (await reviewed.call("GET", "/auth/whoami")).json()

    async def written(who="steward"):
        view = (await reviewed.call("GET", f"/reviews/{dispute['id']}", who)).json()
        assert view["against"] == [OLD]
        return view.get("against_written")

    (old,) = await written()
    assert old["by"] == editor["id"] and old["by_name"] == editor["name"] and old["at"] < dispute["created_at"]
    assert await written("contributor") is None  # names are for those who decide
    assert (await reviewed.decide(dispute["id"], "accept"))["against_written"] == [old]
    assert await written() == [old]
    # Before 0.6 nobody noted who wrote something.
    await _rows(reviewed.world, "MATCH ()-[r:RELATION {agent_id: $kb}]->() REMOVE r.author_id", kb=reviewed.kb["id"])
    assert (await written())[0]["by_name"] is None


async def test_the_page_knows_who_may_change_the_setting(reviewed):
    for who, may in (("steward", True), ("owner", True), ("editor", False), ("reader", False)):
        answer = (await reviewed.call("GET", "/reviews/mode", who, agent_id=reviewed.kb["id"])).json()
        assert answer["may_change"] is may, who
    assert (await reviewed.call("GET", "/reviews", "editor", agent_id=reviewed.kb["id"])).json()["may_decide"] is True
    assert (await reviewed.call("GET", "/reviews", "agent", agent_id=reviewed.kb["id"])).json()["may_decide"] is False
