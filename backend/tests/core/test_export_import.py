# ruff: noqa: E501, F811
"""A knowledge base that is exported and imported believes what it believed before, no more and no less."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.config import settings
from tests.core.test_retired_facts import NEW, OLD, _facts, _ingest, _recall, _rows, _settle, judge  # noqa: F401


@pytest.fixture(autouse=True)
def _embeddings(openai_stub):
    """Every node an import adds is embedded, so there has to be something to ask."""


async def _export(world, kb, key=None, **params):
    response = await world.client.get(
        f"/api/v1/agents/{kb['id']}/export", params=params, headers=world.headers(key or world.owner_key)
    )
    assert response.status_code == 200, response.text
    return response.text


async def _import(world, text, expect=200, **params):
    response = await world.client.post(
        "/api/v1/agents/import", params=params, files={"file": ("kb.ndjson", text.encode())},
        headers=world.headers(world.owner_key),
    )
    assert response.status_code == expect, response.text
    return response.json()


async def _graph(world, kb, **params):
    response = await world.client.get(
        "/api/v1/graph", params={"agent_id": kb["id"], **params}, headers=world.headers(world.owner_key)
    )
    assert response.status_code == 200, response.text
    return response.text


@pytest.fixture
async def retired(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    between = datetime.now(timezone.utc).isoformat()
    await _ingest(auth_world, kb, NEW)
    await _settle(auth_world)
    return kb, between


async def test_a_retired_fact_stays_retired_in_the_copy(auth_world, retired):
    kb, between = retired
    copy = await auth_world.create_kb()
    result = await _import(auth_world, await _export(auth_world, kb), target_agent_id=copy["id"])
    assert result["episodes_restored"] == 2 and result["skipped"] == 0 and result["warnings"] == []

    for query in ("who is the CEO of Zephyr", OLD, NEW):
        found = str(await _recall(auth_world, copy, query))
        assert "Priya Nair" in found and "Idris Kane is the CEO" not in found
    assert "Idris Kane is the CEO" not in await _graph(auth_world, copy)
    # What used to be true can still be asked for.
    assert "Idris Kane is the CEO" in await _graph(auth_world, copy, as_of=between)


async def test_references_inside_the_copy_point_into_the_copy(auth_world, retired):
    kb, _ = retired
    copy = await auth_world.create_kb()
    await _import(auth_world, await _export(auth_world, kb), target_agent_id=copy["id"])
    rows = await _rows(
        auth_world, "MATCH ()-[r:RELATION {agent_id: $kb}]->() WHERE r.superseded_by IS NOT NULL "
        "OPTIONAL MATCH ()-[by:RELATION {id: r.superseded_by, agent_id: $kb}]->() "
        "OPTIONAL MATCH (e:Episode {agent_id: $kb}) WHERE e.id IN r.episode_ids "
        "RETURN by.id AS by, count(e) AS episodes", kb=copy["id"],
    )
    assert rows and all(row["by"] and row["episodes"] for row in rows)


async def test_importing_twice_adds_nothing(auth_world, retired):
    kb, _ = retired
    copy = await auth_world.create_kb()
    text = await _export(auth_world, kb)
    count = "MATCH (n {agent_id: $kb}) WHERE NOT n:AuditEvent OPTIONAL MATCH (n)-[r:RELATION]->() RETURN count(DISTINCT n) AS n, count(r) AS r"
    await _import(auth_world, text, target_agent_id=copy["id"])
    once = await _rows(auth_world, count, kb=copy["id"])
    again = await _import(auth_world, text, target_agent_id=copy["id"])
    assert await _rows(auth_world, count, kb=copy["id"]) == once
    assert again["nodes_restored"] == again["edges_restored"] == again["episodes_restored"] == 0 < again["unchanged"]


async def test_an_import_survives_an_unreachable_embedding_model(auth_world, retired, monkeypatch):
    async def refuse(*args):
        raise RuntimeError("no such model")

    monkeypatch.setattr("app.services.embedding_service.EmbeddingService.embed_batch", refuse)
    copy = await auth_world.create_kb()
    result = await _import(auth_world, await _export(auth_world, retired[0]), target_agent_id=copy["id"])
    assert result["nodes_restored"] == 5 and "5 entries could not be embedded" in result["warnings"][0]
    assert "Priya Nair" in str(await _facts(auth_world, copy))


async def test_an_older_backup_does_not_revive_what_was_retired_since(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    backup = await _export(auth_world, kb)
    await _ingest(auth_world, kb, NEW)
    await _settle(auth_world)
    await _import(auth_world, backup, merge=True)
    found = str(await _recall(auth_world, kb, "who is the CEO of Zephyr"))
    assert "Priya Nair" in found and "Idris Kane is the CEO" not in found


async def test_protected_content_stays_protected(auth_world, judge):
    kb = await auth_world.create_kb(clearance_level=5)
    await _ingest(auth_world, kb, OLD)
    await _rows(auth_world, "MATCH (n {agent_id: $kb}) WHERE n:SpaiderNode OR n:Episode SET n.clearance_level = 4", kb=kb["id"])
    copy = await auth_world.create_kb(clearance_level=5)
    await _import(auth_world, await _export(auth_world, kb), target_agent_id=copy["id"])
    low = await auth_world.member(copy["id"], "reader", clearance_level=1)
    high = await auth_world.member(copy["id"], "reader", clearance_level=5)
    for path in (f"/api/v1/graph?agent_id={copy['id']}", f"/api/v1/episodes?agent_id={copy['id']}"):
        assert "Idris Kane" not in (await auth_world.client.get(path, headers=auth_world.headers(low["api_key"]))).text
        assert "Idris Kane" in (await auth_world.client.get(path, headers=auth_world.headers(high["api_key"]))).text


async def test_a_low_clearance_export_leaves_out_past_answers(auth_world, judge):
    kb = await auth_world.create_kb(clearance_level=5)
    await _rows(
        auth_world, "CREATE (:InteractionNode {id: 'i1', agent_id: $kb, question: 'q', answer_summary: 'secret answer', timestamp: '2026'})",
        kb=kb["id"],
    )
    low = await auth_world.member(kb["id"], "steward", clearance_level=1)
    assert "secret answer" not in await _export(auth_world, kb, low["api_key"])
    assert "secret answer" in await _export(auth_world, kb)


async def test_a_deleted_knowledge_base_is_restored_with_its_settings(auth_world, retired):
    kb, _ = retired
    headers = auth_world.headers(auth_world.owner_key)
    await auth_world.client.put(f"/api/v1/reviews/mode?agent_id={kb['id']}", json={"mode": "everyone"}, headers=headers)
    text = await _export(auth_world, kb, include_embeddings=False)
    assert (await auth_world.client.delete(f"/api/v1/agents/{kb['id']}", headers=headers)).status_code == 200
    result = await _import(auth_world, text)
    assert result["agent_id"] == kb["id"] and result["new_api_key"]

    mode = await auth_world.client.get(f"/api/v1/reviews/mode?agent_id={kb['id']}", headers=headers)
    assert mode.json()["mode"] == "everyone"
    [settings_row] = await _rows(auth_world, "MATCH (a:SystemAgent {agent_id: $kb}) RETURN a.supersede AS supersede", kb=kb["id"])
    assert settings_row["supersede"] is True
    # Left out of the file, so they are computed again: without them nothing is found by meaning.
    rows = await _rows(auth_world, "MATCH (n:SpaiderNode {agent_id: $kb}) RETURN size(n.embedding) AS size", kb=kb["id"])
    assert rows and all(row["size"] == settings.embedding_dimensions for row in rows)
    restored = {**kb, "api_key": result["new_api_key"]}
    assert "Priya Nair" in str(await _recall(auth_world, restored, "who is the CEO of Zephyr"))


async def test_a_file_from_an_older_version_says_what_it_cannot_say(auth_world):
    kb = await auth_world.create_kb()
    lines = [
        {"type": "metadata", "data": {"format_version": "1.0", "agent_id": "old", "agent_name": "Old"}},
        {"type": "node", "data": {"id": "a", "label": "Zephyr", "type": "ORGANIZATION", "properties": '{"description": "A company"}', "agent_id": "old", "clearance_level": 3}},
        {"type": "node", "data": {"id": "b", "label": "Idris Kane", "type": "PERSON", "properties": "{}", "agent_id": "old", "clearance_level": 1}},
        {"type": "edge", "data": {"id": "e", "source_id": "b", "target_id": "a", "relation": "CEO_OF", "properties": "{}", "utility_weight": 1.5}},
        {"type": "interaction", "data": {"id": "i"}},
    ]
    result = await _import(auth_world, "\n".join(map(json.dumps, lines)), target_agent_id=kb["id"])
    assert (result["nodes_restored"], result["edges_restored"], result["skipped"]) == (2, 1, 1)
    assert "retired" in result["warnings"][0]
    [row] = await _rows(auth_world, "MATCH (n:SpaiderNode {agent_id: $kb, label: 'Zephyr'})<-[r:RELATION]-() RETURN n.clearance_level AS level, n.description AS text, r.valid_from IS NOT NULL AS dated, r.utility_weight AS weight", kb=kb["id"])
    assert row == {"level": 3, "text": "A company", "dated": True, "weight": 1.5}


async def test_a_file_cannot_write_into_another_knowledge_base(auth_world, judge):
    victim = await auth_world.create_kb()
    await _ingest(auth_world, victim, OLD)
    before = await _facts(auth_world, victim)
    [node] = await _rows(auth_world, "MATCH (n:SpaiderNode {agent_id: $kb, type: 'FACT'}) RETURN n.id AS id", kb=victim["id"])
    target = await auth_world.create_kb()
    lines = [
        {"type": "metadata", "data": {"format_version": "1.1", "agent_id": "x"}},
        {"type": "node", "data": {"id": node["id"], "agent_id": victim["id"], "label": "Injected", "type": "FACT", "description": "Injected", "properties": "{}", "bad key`": 1, "nested": {"a": 1}}},
        {"type": "episode", "data": {"id": "e", "agent_id": victim["id"], "content": "Injected"}},
        "not json",
        {"type": "node", "data": {"label": "no id"}},
    ]
    result = await _import(auth_world, "\n".join(line if isinstance(line, str) else json.dumps(line) for line in lines), target_agent_id=target["id"])
    assert result["nodes_restored"] == 1 and result["skipped"] == 2
    assert await _facts(auth_world, victim) == before
    assert await _rows(auth_world, "MATCH (n {agent_id: $kb}) WHERE n.label = 'Injected' OR n.content = 'Injected' RETURN n", kb=victim["id"]) == []


async def test_a_place_survives(auth_world):
    kb, copy = await auth_world.create_kb(), await auth_world.create_kb()
    headers = auth_world.headers(auth_world.owner_key)
    body = {"agent_id": kb["id"], "episodes": [{"content": "Pump 7 leaks", "location": {"latitude": 52.5, "longitude": 13.4}}]}
    assert (await auth_world.client.post("/api/v1/episodes", json=body, headers=headers)).status_code < 300
    await _import(auth_world, await _export(auth_world, kb), target_agent_id=copy["id"])
    near = {"agent_id": copy["id"], "query": "", "near": {"latitude": 52.5001, "longitude": 13.4}, "radius": 100}
    response = await auth_world.client.post("/api/v1/recall", json=near, headers=headers)
    assert "Pump 7 leaks" in response.text


