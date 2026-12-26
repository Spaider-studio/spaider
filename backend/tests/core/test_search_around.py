"""The notes written next to a hit come with it, and an exact name or number finds the notes that hold it."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.api.v1 import mcp_server
from app.services.graph_service import get_graph_service

PLAN = "I am going to add an endpoint for counting the rows of a table."
CHOICE = "I think I'll make it POST only, so that crawlers cannot fire expensive requests."
AFTER = "The design was tweaked a bit and looks different now."
QUESTION = "Should crawlers be able to fire expensive requests?"


@pytest.fixture
async def memory(auth_world, openai_stub):
    kb = await auth_world.create_kb()
    headers = auth_world.headers(auth_world.owner_key)

    async def write(*texts: str, **fields) -> list[str]:
        body = {"agent_id": kb["id"], "episodes": [{"content": text, **fields} for text in texts]}
        response = await auth_world.client.post("/api/v1/episodes", json=body, headers=headers)
        assert response.status_code == 201, response.text
        async with auth_world.driver.session() as session:
            await session.run("CALL db.index.fulltext.awaitEventuallyConsistentIndexRefresh()")
        return [row["id"] for row in response.json()["episodes"]]

    async def recall(query: str, key: str | None = None, **options) -> list[dict]:
        body = {"agent_id": kb["id"], "query": query, "meaning": False, **options}
        response = await auth_world.client.post(
            "/api/v1/recall", json=body, headers=auth_world.headers(key) if key else headers
        )
        assert response.status_code == 200, response.text
        return response.json()["results"]

    async def change(episode: str, **fields) -> None:
        async with auth_world.driver.session() as session:
            await session.run("MATCH (e:Episode {id: $id}) SET e += $fields", id=episode, fields=fields)

    write.recall, write.change, write.kb, write.world = recall, change, kb["id"], auth_world
    return write


def next_to(results: list[dict], text: str = CHOICE) -> list[tuple[str, str]]:
    [hit] = [row for row in results if row["text"] == text]
    return [(item["where"], item["text"]) for item in hit.get("next_to", [])]


async def test_a_hit_comes_with_what_was_written_before_and_after_it(memory):
    for text in (PLAN, CHOICE, AFTER):
        await memory(text)
    results = await memory.recall(QUESTION)
    assert next_to(results) == [("before", PLAN), ("after", AFTER)]
    assert [row["text"] for row in results] == [CHOICE], "a neighbour is not a hit"


async def test_one_import_keeps_its_order(memory):
    await memory(PLAN, CHOICE, AFTER)
    assert next_to(await memory.recall(QUESTION)) == [("before", PLAN), ("after", AFTER)]


@pytest.mark.parametrize("apart", [{"source": "another tool"}, {"session_id": "another session"}])
async def test_another_source_or_session_is_not_next_to_it(memory, apart):
    await memory(PLAN, **apart)
    await memory(CHOICE)
    assert next_to(await memory.recall(QUESTION)) == []


async def test_what_was_written_much_later_is_not_next_to_it(memory):
    [before] = await memory(PLAN)
    await memory(CHOICE)
    await memory.change(before, recorded_at=(datetime.now(timezone.utc) - timedelta(hours=2)).isoformat())
    assert next_to(await memory.recall(QUESTION)) == []


async def test_where_nothing_tells_the_order_there_are_no_neighbours(memory):
    ids = await memory(PLAN, CHOICE, AFTER)
    moment = datetime.now(timezone.utc).isoformat()
    for episode in ids:
        await memory.change(episode, recorded_at=moment, occurred_at=moment)
    assert next_to(await memory.recall(QUESTION)) == []


@pytest.mark.parametrize(
    "hidden", [{"clearance_level": 4}, {"unreviewed": True}, {"superseded": True}, {"status": "compacted"}]
)
async def test_a_neighbour_that_cannot_be_found_is_never_shown(memory, hidden):
    before, _, _ = await memory(PLAN, CHOICE, AFTER)
    await memory.change(before, **hidden)
    reader = await memory.world.member(memory.kb, "reader", clearance_level=1)
    results = await memory.recall(QUESTION, key=reader["api_key"])
    assert PLAN not in str(results)
    assert ("after", AFTER) in next_to(results)


@pytest.mark.parametrize("fact", [{"superseded": True}, {"clearance_level": 4}])
async def test_a_neighbour_whose_fact_is_replaced_or_restricted_is_never_shown(memory, fact):
    before, _, _ = await memory(PLAN, CHOICE, AFTER)
    async with memory.world.driver.session() as session:
        await session.run(
            "CREATE (n:SpaiderNode {id: 'f1', agent_id: $kb, type: 'FACT', episode_id: $episode}) SET n += $fact",
            kb=memory.kb, episode=before, fact=fact,
        )
    reader = await memory.world.member(memory.kb, "reader", clearance_level=1)
    assert PLAN not in str(await memory.recall(QUESTION, key=reader["api_key"]))


# Words of the question, so that they are found first. The note that is asked for shares nothing but the name.
CLOSER = [f"What was decided about counting rows: point {number} is still open." for number in range(60)]
NAMED = "Ticket #2914 needs a POST."


@pytest.mark.parametrize(
    "question",
    ["What was decided about counting rows in #2914?", "What was decided about counting rows in `2914`?"],
)
async def test_a_number_brings_the_notes_that_hold_it(memory, question):
    await memory(*CLOSER, source="notes")
    await memory(NAMED)
    assert NAMED in [row["text"] for row in await memory.recall(question, limit=5)]


async def test_a_rare_name_counts_more_than_the_common_words(memory):
    await memory(*[f"What was decided about counting rows: point {number}." for number in range(60)], source="notes")
    await memory("Hibiscus needs a POST.")
    results = await memory.recall("What was decided about counting rows for hibiscus?", limit=5)
    assert results[0]["text"] == "Hibiscus needs a POST."


async def test_a_name_that_is_nowhere_brings_nothing(memory):
    await memory(PLAN, CHOICE)
    assert await memory.recall("Which visa does `#4711` need for Japan?") == []


async def test_a_name_does_not_lift_the_clearance(memory):
    await memory(NAMED, clearance_level=4)
    reader = await memory.world.member(memory.kb, "reader", clearance_level=1)
    assert await memory.recall("What is #2914?", key=reader["api_key"]) == []


async def test_a_question_gets_the_notes_next_to_the_hit(memory, openai_stub):
    """``query`` hands its evidence to a model, which has to see the neighbours as well."""
    for text in (PLAN, CHOICE):
        await memory(text)
    response = await memory.world.client.post(
        "/api/v1/query", json={"agent_id": memory.kb, "question": QUESTION},
        headers=memory.world.headers(memory.world.owner_key),
    )
    assert response.status_code == 200, response.text
    assert PLAN in str(openai_stub.chat_calls)


async def test_an_agent_reads_the_neighbours_apart_from_the_facts(memory, monkeypatch):
    for text in (PLAN, CHOICE):
        await memory(text)
    monkeypatch.setattr(mcp_server, "_get_graph_service", get_graph_service)
    principal = await memory.world.identity.resolve_key(memory.world.owner_key)
    tokens = mcp_server._AGENT_ID.set(memory.kb), mcp_server._PRINCIPAL.set(principal)
    try:
        answer = (await mcp_server.call_tool("spaider.query", {"question": QUESTION}))[0].text
    finally:
        mcp_server._AGENT_ID.reset(tokens[0])
        mcp_server._PRINCIPAL.reset(tokens[1])
    facts, beside = answer.split("Written next to these")
    assert CHOICE in facts and f"- {PLAN}" not in facts and f"- {PLAN}" in beside
