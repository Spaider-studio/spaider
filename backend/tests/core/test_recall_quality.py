"""What recall finds and what it leaves out, measured on invented statements and questions."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from app.api.v1 import mcp_server
from app.services.embedding_service import EmbeddingService
from app.services.graph_service import get_graph_service
from app.services.learning import record_exchange

CASES = yaml.safe_load((Path(__file__).parents[1] / "eval" / "recall_cases.yaml").read_text(encoding="utf-8"))
LIMIT = 5


@pytest.fixture
async def memory(auth_world, openai_stub):
    kb = await auth_world.create_kb()
    headers = auth_world.headers(auth_world.owner_key)
    for number, text in enumerate(CASES["facts"]):
        # Half of them arrive as quick notes, half as facts, as agents do it.
        if number % 2:
            body, path = {"agent_id": kb["id"], "text": text}, "/api/v1/ingest/sync"
        else:
            body, path = {"agent_id": kb["id"], "episodes": [{"content": text}]}, "/api/v1/episodes"
        response = await auth_world.client.post(path, json=body, headers=headers)
        assert response.status_code < 300, response.text
    async with auth_world.driver.session() as session:
        await session.run("CALL db.index.fulltext.awaitEventuallyConsistentIndexRefresh()")

    async def recall(query: str, **options) -> list[dict]:
        body = {"agent_id": kb["id"], "query": query, "limit": LIMIT, **options}
        response = await auth_world.client.post("/api/v1/recall", json=body, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()["results"]

    recall.kb, recall.world, recall.headers = kb["id"], auth_world, headers
    return recall


async def measure(recall) -> dict:
    missed, wrong, places = [], [], []
    for question, answer in CASES["asked"]:
        texts = [item["text"] for item in await recall(question)]
        found = [place for place, text in enumerate(texts) if answer in text]
        places += found[:1]
        if not found:
            missed.append(question)
    for question in CASES["unrelated"]:
        results = await recall(question)
        if results:
            wrong.append((question, results[0]["text"]))
    return {"missed": missed, "wrong": wrong, "first": sum(place == 0 for place in places)}


async def test_it_finds_what_fits_and_nothing_else(memory):
    """Before there was a floor, all 25 unrelated questions were answered with whatever was nearest."""
    result = await measure(memory)
    assert result == {"missed": [], "wrong": [], "first": len(CASES["asked"])}


async def test_a_longer_question_does_not_find_less(memory):
    """"Look it up in SpAIder" was weighed like the rest, and there was no hit."""
    [first, *_] = await memory("Which provider do we deploy the shop with? Look it up in SpAIder.", meaning=False)
    assert "Heroku" in first["text"]


async def test_a_caller_can_ask_for_the_nearest_however_far(memory):
    assert len(await memory(CASES["unrelated"][0], min_relevance=0)) == LIMIT


async def test_a_question_that_was_asked_is_not_knowledge(memory):
    """The question and its "I do not know" came back as the best hits for the same question."""
    await record_exchange(
        memory.world.driver, memory.kb, query_id="q1", question="Which visa do I need for Japan?",
        answer="I do not have any information about a visa for Japan.", retrieved=[], cited=[],
    )
    assert await memory("Which visa do I need for Japan?") == []
    asked = await memory("Which visa do I need for Japan?", kinds=["query", "answer"])
    assert {item["kind"] for item in asked} == {"query", "answer"}


async def test_a_statement_comes_once_with_what_is_known_about_it(memory):
    """Stored text is an episode and a fact, and both filled the list."""
    for question, answer in CASES["asked"]:
        texts = [item["text"].lower().removeprefix("fact:").strip(" .") for item in await memory(question)]
        assert len(texts) == len(set(texts)), question
    [hit] = [item for item in await memory("Where does the staging server run?") if "Frankfurt" in item["text"]]
    # A fact, whose id can be deleted or shared, with the time and place of the episode.
    assert (hit["type"], hit["kind"]) == ("node", "FACT") and hit["episode_id"] and hit["occurred_at"]


async def test_what_a_model_wrote_about_a_thing_is_never_returned(memory):
    async with memory.world.driver.session() as session:
        await session.run(
            """
            CREATE (:SpaiderNode {id: 'gloss', agent_id: $kb, type: 'PROJECT', label: 'Heroku', clearance_level: 1,
                                  description: 'A platform related to the shop', description_from: 'e1'})
            CREATE (:SpaiderNode {id: 'alone', agent_id: $kb, type: 'PERSON', label: 'Bruno Falk', clearance_level: 1,
                                  description: 'A person who builds boats', description_from: 'e2'})
            CREATE (:SpaiderNode {id: 'given', agent_id: $kb, type: 'ROOM', label: 'Room B204', clearance_level: 1,
                                  description: 'Has a projector and forty seats'})
            """,
            kb=memory.kb,
        )
        await session.run("CALL db.index.fulltext.awaitEventuallyConsistentIndexRefresh()")
    assert all("related to" not in item["text"] for item in await memory("How do we deploy the shop with Heroku?"))
    assert await memory("Who is Bruno Falk?") == []
    # Entered as it is, by a person or a connector, a description is a statement like any other.
    assert "given" in {item["id"] for item in await memory("What is in room B204?")}


async def test_meaning_helps_where_the_words_differ(memory, monkeypatch):
    calls = []

    class Meaning:
        """An embedding model for which a phone client is a mobile app."""

        async def embed(self, text):
            calls.append(text)
            return await EmbeddingService().embed("The mobile app uses Flutter." if "phone" in text else text)

    monkeypatch.setattr("app.api.v1.memory.EmbeddingService", Meaning)
    question = "Which framework is our phone client made with?"
    assert await memory(question, meaning=False) == [] and calls == []
    # By itself, where the words find nothing.
    assert "Flutter" in (await memory(question))[0]["text"] and calls == [question]
    # No request to the model if the words fit, unless asked for, and none of its trouble if it does not answer.
    calls.clear()
    staging = "Where does the staging server run?"
    assert "Frankfurt" in (await memory(staging))[0]["text"] and calls == []
    assert "Frankfurt" in (await memory(staging, meaning=True))[0]["text"] and calls == [staging]

    async def broken(self, text):
        raise RuntimeError("no answer")

    monkeypatch.setattr(Meaning, "embed", broken)
    assert await memory(question, meaning=True) == []

    async def another_size(self, text):
        return [0.1] * 7

    # A model whose vectors do not fit the index. That was a 500 instead of a search without it.
    monkeypatch.setattr(Meaning, "embed", another_size)
    assert await memory(question) == []


async def test_the_closest_comes_before_what_shares_only_a_name(auth_world, openai_stub, monkeypatch):
    """"When does Atlas ship?" found two sentences with "Atlas" in them, and not the date of the launch."""
    launch = "The launch target is June 15."

    class Meaning:
        async def embed(self, text):
            return await EmbeddingService().embed(launch if "ship" in text else text)

    monkeypatch.setattr("app.api.v1.memory.EmbeddingService", Meaning)
    kb, headers = await auth_world.create_kb(), auth_world.headers(auth_world.owner_key)
    for text in ("Priya owns the Atlas dashboards.", "Atlas has its own channel in the chat.", launch, "The canteen closes at 2 pm."):
        await auth_world.client.post("/api/v1/ingest/sync", json={"agent_id": kb["id"], "text": text}, headers=headers)
    async with auth_world.driver.session() as session:
        await session.run("CALL db.index.fulltext.awaitEventuallyConsistentIndexRefresh()")
    for options in ({}, {"meaning": True}):
        body = {"agent_id": kb["id"], "query": "When does Atlas ship?", **options}
        found = [hit["text"] for hit in (await auth_world.client.post("/api/v1/recall", json=body, headers=headers)).json()["results"]]
        assert "June 15" in found[0] and len(found) == 3 and not any("canteen" in text for text in found), found


@pytest.fixture
def mcp(memory, monkeypatch):
    async def call(tool: str, **arguments) -> str:
        monkeypatch.setattr(mcp_server, "_get_graph_service", get_graph_service)
        principal = await memory.world.identity.resolve_key(memory.world.owner_key)
        tokens = mcp_server._AGENT_ID.set(memory.kb), mcp_server._PRINCIPAL.set(principal)
        try:
            return (await mcp_server.call_tool(tool, arguments))[0].text
        finally:
            mcp_server._AGENT_ID.reset(tokens[0])
            mcp_server._PRINCIPAL.reset(tokens[1])

    return call


async def test_an_agent_is_told_that_nothing_fits(memory, mcp, openai_stub):
    assert "Nothing stored here fits" in await mcp("spaider.recall", query="How do penguins sleep in winter?")
    openai_stub.chat_calls.clear()
    answer = await mcp("spaider.query", question="How do penguins sleep in winter?")
    assert "Nothing stored here is about this." in answer and "Confidence: 0.00" in answer
    assert "Top supporting facts" not in answer and "Node IDs" not in answer
    # And no model was asked to make something of unrelated facts.
    assert openai_stub.chat_calls == []


async def test_an_agent_sees_the_nearest_where_nothing_clearly_fits(memory, mcp, monkeypatch):
    """A note that says the same in other words was as good as not there."""

    class Meaning:
        async def embed(self, text):
            return [0.1] * 1536

    async def far(self, query, embedding=None):
        if embedding is None:
            return []
        # Neo4j maps the cosine to 0..1, so this is 0.3: below what counts as fitting.
        return [{"id": "n1", "text": "The mobile app uses Flutter.", "score": 0.65, "type": "node", "agent_id": query.agent_id}]

    monkeypatch.setattr(mcp_server, "EmbeddingService", Meaning)
    monkeypatch.setattr("app.services.recall_service.RecallService._nodes", far)
    said = await mcp("spaider.recall", query="How do penguins sleep in winter?")
    assert said.startswith("Nothing stored here clearly fits this.") and "Flutter" in said
    monkeypatch.setattr(mcp_server, "_NEAREST_SIMILARITY", 0.35)
    assert (await mcp("spaider.recall", query="How do penguins sleep in winter?")).startswith("Nothing stored here fits this.")


async def test_a_right_fact_is_not_marked_down_for_what_was_never_stored(memory, mcp, openai_stub):
    """Agents answered a low confidence with `success: false`, which weakened the right fact."""

    def reply(messages):
        if "evidence sufficiency verifier" in messages[0]["content"]:
            assert "ALSO when that fact answers only a part" in messages[0]["content"]
            return json.dumps({
                "is_sufficient": False, "confidence": 0.95,
                "missing_information_categories": ["deployment steps"], "next_search_query": None,
            })
        return "You deploy it with Heroku."

    openai_stub.reply = reply
    answer = await mcp("spaider.query", question="How do we deploy the shop?")
    assert "Confidence: 0.95" in answer
    assert "Complete: no." in answer and "deployment steps" in answer and "does not make these facts wrong" in answer
    facts = answer.split("Top supporting facts:\n")[1].split("\n\n")[0].splitlines()
    assert "Heroku" in facts[0] and not any("Katze" in fact or "Frankfurt" in fact for fact in facts)

    # That one is a quick note, which no model has read yet. A stored fact works the same way.
    assert "Tom Beck owns" in await mcp("spaider.query", question="Who owns the payment service?")

    # The same from the cache, and in the API.
    body = {"agent_id": memory.kb, "question": "How do we deploy the shop?"}
    again = (await memory.world.client.post("/api/v1/query", json=body, headers=memory.headers)).json()
    assert (again["confidence_score"], again["complete"], again["verifier_feedback"]) == (0.95, False, ["deployment steps"])


async def test_what_the_tools_tell_an_agent():
    """These sentences decide what is written and what is weakened, so they do not change by accident."""
    tools = {tool.name: tool for tool in await mcp_server.list_tools()}
    feedback, ingest = tools["spaider.feedback"].description, tools["spaider.ingest_fact"].description
    assert "Something missing is not a failure" in feedback and "wrong, outdated or misleading" in feedback
    assert "Keep the user's words" in ingest and "local paths" in ingest and "SpAIder itself" in ingest
