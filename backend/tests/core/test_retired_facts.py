# ruff: noqa: E501
"""A retired or deleted statement must not come back through another door.

Extraction and the contradiction judge are stubbed; storage, retrieval and the
API are real. Every "is gone" assertion has a control next to it that proves the
same call still returns what is current.
"""
from __future__ import annotations

import asyncio
import json
import re

import pytest

from app.api.v1 import ingest as ingest_module
from app.api.v1 import mcp_server
from app.api.v1.swarm import _text_search_multi_agent, _vector_search_multi_agent
from app.core.authorship import Author
from app.core.jobs import drain_background
from app.core.kv import cache_generation
from app.models.schemas import Edge, GraphPayload, Node
from app.services import supersession
from app.services.episode_store import EpisodeInput, EpisodeStore
from app.services.graph_service import get_graph_service
from app.services.ingest_pipeline import IngestPipeline
from app.services.query_service import QueryService
from app.services.recall_service import RecallQuery, RecallService
from app.services.retirement import REMOVED, repeats, without
from app.services.sleep_service import SleepOrchestrator

OLD = "Idris Kane is the CEO of Zephyr."
NEW = "Priya Nair is the CEO of Zephyr."
DOCUMENT = f"{OLD} The staging server runs in Frankfurt. Deploys need two approvals."


class _Compressor:
    """Shaped like the extraction prompt's example: nodes and edges both quote their sentence."""

    paraphrase = False

    async def extract(self, text, context=None):
        nodes, edges = {}, []
        for match in re.finditer(r"([A-Z]\w+ [A-Z]\w+) is the CEO of (\w+)\.", text):
            person, company = match.groups()
            quote = f"As CEO of {company}, {person} decides" if self.paraphrase else match.group(0)
            nodes[person] = Node(id=person.lower().replace(" ", "-"), label=person, type="PERSON",
                                 properties={"description": "Chief executive", "source_text": quote})
            nodes.setdefault(company, Node(id=company.lower(), label=company, type="ORGANIZATION", properties={}))
            edges.append(Edge(source_id=nodes[person].id, target_id=nodes[company].id, relation="CEO_OF",
                              properties={"source_text": quote}))
        return GraphPayload(nodes=list(nodes.values()), edges=edges)


class _Resolver:
    async def resolve(self, payload, agent_id, graph, caller_context="api"):
        return payload


@pytest.fixture
def judge(monkeypatch):
    """Every candidate is outdated. Records what the judge was shown."""
    compressor, prompts = _Compressor(), []
    monkeypatch.setattr(ingest_module, "_compressor", compressor)
    monkeypatch.setattr(ingest_module, "_resolver", _Resolver())
    monkeypatch.setattr(supersession.settings, "default_supersession", True)

    async def reply(prompt):
        prompts.append(prompt)
        if "is_state" in prompt:
            return '{"is_state": true}'
        return json.dumps({"superseded_ids": re.findall(r"- id=([^:\s]+):", prompt)})

    monkeypatch.setattr(supersession, "_llm_json", reply)
    compressor.prompts = prompts
    return compressor


async def _rows(world, cypher, **params):
    async with world.driver.session() as session:
        return await (await session.run(cypher, **params)).data()


async def _ingest(world, kb, text, key=None):
    response = await world.client.post(
        "/api/v1/ingest/sync", json={"text": text, "agent_id": kb["id"]}, headers=world.headers(key or kb["api_key"])
    )
    assert response.status_code == 200, response.text
    await drain_background()
    return response.json()


async def _settle(world):
    """Full-text and vector indexes are updated in the background."""
    async with world.driver.session() as session:
        await (await session.run("CALL db.awaitIndexes(30)")).consume()
    await asyncio.sleep(1.2)


async def _recall(world, kb, query, **extra):
    response = await world.client.post(
        "/api/v1/recall", json={"query": query, "agent_id": kb["id"], "limit": 50, **extra}, headers=world.headers(kb["api_key"])
    )
    assert response.status_code == 200, response.text
    return [item["text"] for item in response.json()["results"]]


async def _facts(world, kb):
    rows = await _rows(world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) RETURN f.description AS d, coalesce(f.superseded, false) AS s", kb=kb["id"])
    return {row["d"]: row["s"] for row in rows}


@pytest.fixture
async def mcp_call(auth_world):
    async def call(kb, tool, arguments):
        principal = await auth_world.identity.resolve_key(kb["api_key"])
        tokens = mcp_server._AGENT_ID.set(kb["id"]), mcp_server._PRINCIPAL.set(principal)
        try:
            return (await mcp_server.call_tool(tool, arguments))[0].text
        finally:
            mcp_server._AGENT_ID.reset(tokens[0])
            mcp_server._PRINCIPAL.reset(tokens[1])

    return call


# ── Cutting a sentence out of a text ──────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "statement", "expected"),
    [
        ("A b c d.", "A b c d.", ""),
        ("a  B\nc d", "A b c d.", ""),
        ("A b c d. Then more.", "A b c d.", f"{REMOVED} Then more."),
        ("Something else entirely.", "A b c d.", None),
        # A bare name is not a statement; cutting it everywhere would destroy documents.
        ("Zephyr ships on Friday.", "Zephyr", None),
        # Part of a longer word is not a match.
        ("The port is 80800 here.", "port is 8080", None),
    ],
)
def test_cutting_a_statement_out(text, statement, expected):
    assert without(text, statement) == expected


def test_a_copy_can_be_shorter_than_the_statement():
    assert repeats("the CEO of Zephyr", OLD) and not repeats("Chief executive", OLD) and not repeats(None, OLD)


# ── A retired fact, on every way out ──────────────────────────────────────


async def test_a_retired_fact_is_gone_from_every_read_path(auth_world, judge, mcp_call):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, NEW)
    await _settle(auth_world)
    assert await _facts(auth_world, kb) == {OLD: True, NEW: False}

    service = QueryService(get_graph_service())
    headers = auth_world.headers(kb["api_key"])

    async def page(path, key=None):
        response = await auth_world.client.get(path, headers=auth_world.headers(key) if key else headers)
        assert response.status_code == 200, f"{path}: {response.text}"
        return response.text

    found = {
        "recall": str(await _recall(auth_world, kb, "who is the CEO of Zephyr")),
        "query v1": (await service.retrieve_swarm_context(kb["id"], "who is the CEO of Zephyr"))[0],
        "query v2": (await service.retrieve_swarm_context_v2(kb["id"], "who is the CEO of Zephyr"))[0],
        "mcp recall": await mcp_call(kb, "spaider.recall", {"query": "CEO of Zephyr"}),
        "mcp list_recent": await mcp_call(kb, "spaider.list_recent", {"limit": 50}),
        "graph": await page(f"/api/v1/graph?agent_id={kb['id']}"),
        "multiverse": await page("/api/v1/graph/multiverse", auth_world.owner_key),
        "snapshot": await page(f"/api/v1/agents/{kb['id']}/snapshot"),
        "episodes": await page(f"/api/v1/episodes?agent_id={kb['id']}"),
        "training export": await page(f"/api/v1/synthesize/export?agent_id={kb['id']}"),
        "swarm text search": str(await _text_search_multi_agent("ceo zephyr", [kb["id"]], 50, 5)),
    }
    assert [name for name, text in found.items() if "Priya Nair" not in text] == []
    assert [name for name, text in found.items() if "Idris Kane is the CEO" in text] == []


async def test_asking_about_the_former_holder_does_not_quote_the_retired_fact(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, NEW)
    await _settle(auth_world)
    context, _ = await QueryService(get_graph_service()).retrieve_swarm_context_v2(kb["id"], "who is Idris Kane")
    assert "Idris Kane" in context  # the person still exists
    assert "CEO" not in context and "Chief executive" not in context


async def test_an_entity_keeps_what_another_text_says_about_it(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, "Remember that Idris Kane advises the board.")
    # The extractor above finds nothing here, so say by hand what a model would have added.
    await _rows(auth_world, "MATCH (e:Episode {agent_id: $kb}) WHERE e.content STARTS WITH 'Remember' MATCH (p:SpaiderNode {agent_id: $kb, id: 'idris-kane'}) SET p.description = 'Adviser', p.description_from = e.id", kb=kb["id"])
    await _ingest(auth_world, kb, NEW)
    person = (await _rows(auth_world, "MATCH (p:SpaiderNode {agent_id: $kb, id: 'idris-kane'}) RETURN p.source_text AS s, p.properties AS p, p.description AS d", kb=kb["id"]))[0]
    assert person["d"] == "Adviser" and person["s"] is None and OLD not in person["p"] and "Chief executive" not in person["p"]


@pytest.mark.parametrize("mentioned_elsewhere", [True, False])
async def test_a_description_goes_with_the_sentence_it_came_from(auth_world, judge, mentioned_elsewhere):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    if mentioned_elsewhere:
        await _rows(auth_world, "MATCH (p:SpaiderNode {agent_id: $kb, id: 'idris-kane'}) CREATE (:SpaiderNode {id: 'f2', agent_id: $kb, type: 'FACT', label: 'f2', description: 'Idris Kane likes tea.', created_at: '2026-01-01'})-[:RELATION {id: 'm', agent_id: $kb, relation: 'MENTIONS'}]->(p)", kb=kb["id"])
    await _ingest(auth_world, kb, NEW)
    person = (await _rows(auth_world, "MATCH (p:SpaiderNode {agent_id: $kb, id: 'idris-kane'}) RETURN p.description AS d, p.properties AS p", kb=kb["id"]))[0]
    assert person["d"] is None and "Chief executive" not in person["p"]


async def test_history_still_shows_what_was_believed(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, DOCUMENT)
    await asyncio.sleep(0.05)
    before = (await _rows(auth_world, "RETURN toString(datetime()) AS t"))[0]["t"]
    await asyncio.sleep(0.05)
    await _ingest(auth_world, kb, NEW)
    await _settle(auth_world)
    then, now = await _recall(auth_world, kb, "CEO of Zephyr", as_of=before), await _recall(auth_world, kb, "CEO of Zephyr")
    assert DOCUMENT in then and NEW not in then
    assert NEW in now and not any(OLD in text for text in now)
    graph = (await auth_world.client.get("/api/v1/graph", params={"agent_id": kb["id"], "include_superseded": True}, headers=auth_world.headers(kb["api_key"]))).json()
    assert all("superseded" in node for node in graph["nodes"])


async def test_the_studio_can_ask_for_retired_facts_and_they_say_so(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, NEW)
    response = await auth_world.client.get("/api/v1/graph", params={"agent_id": kb["id"], "include_superseded": True}, headers=auth_world.headers(kb["api_key"]))
    flags = {node["label"]: node["superseded"] for node in response.json()["nodes"] if node["type"] == "FACT"}
    assert flags == {f"fact: {OLD}": True, f"fact: {NEW}": False}


# ── Longer texts ──────────────────────────────────────────────────────────


async def test_one_outdated_sentence_does_not_hide_the_document(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, DOCUMENT)
    await _ingest(auth_world, kb, NEW)
    await _settle(auth_world)
    trimmed = f"{REMOVED} The staging server runs in Frankfurt. Deploys need two approvals."
    assert await _facts(auth_world, kb) == {trimmed: False, NEW: False}
    hits = await _recall(auth_world, kb, "staging server Frankfurt")
    assert trimmed in hits and not any("Idris" in text and "CEO" in text for text in hits)


async def test_two_sentences_retired_at_once_are_both_cut(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, f"{OLD} Lena Ortiz is the CEO of Borealis. Lunch is at noon.")
    await _ingest(auth_world, kb, f"{NEW} Omar Haddad is the CEO of Borealis.")
    facts = [text for text in await _facts(auth_world, kb) if "Lunch" in text]
    assert facts == [f"{REMOVED} {REMOVED} Lunch is at noon."]


async def test_a_paraphrased_source_still_retires_a_single_sentence(auth_world, judge):
    judge.paraphrase = True
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, NEW)
    assert await _facts(auth_world, kb) == {OLD: True, NEW: False}


async def test_a_fact_that_becomes_true_again_is_served_again(auth_world, judge):
    kb = await auth_world.create_kb()
    for text in (OLD, NEW, OLD):
        await _ingest(auth_world, kb, text)
    await _settle(auth_world)
    hits = await _recall(auth_world, kb, "CEO of Zephyr", kinds=["ingest"])
    assert OLD in hits and NEW not in hits


async def test_a_summary_of_a_retired_episode_is_rebuilt_without_it(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, "The staging server runs in Frankfurt.")
    await _rows(
        auth_world,
        """
        MATCH (e:Episode {agent_id: $kb}) SET e.status = 'compacted' WITH collect(e) AS members
        CREATE (c:Episode {id: 'sum', idempotency_key: 'sum', agent_id: $kb, kind: 'compaction', status: 'extracted', clearance_level: 1,
                           content: 'Zephyr is led by Idris Kane.', recorded_at: '2026-01-01', occurred_at: '2026-01-01', metadata: '{}'})
        FOREACH (m IN members | CREATE (c)-[:COMPACTS]->(m))
        """,
        kb=kb["id"],
    )
    await _ingest(auth_world, kb, NEW)
    rows = await _rows(auth_world, "MATCH (e:Episode {agent_id: $kb}) RETURN e.content AS c, e.status AS s, coalesce(e.superseded, false) AS gone", kb=kb["id"])
    assert {(row["c"], row["s"], row["gone"]) for row in rows} == {
        (OLD, "extracted", True), ("The staging server runs in Frankfurt.", "extracted", False), (NEW, "extracted", False),
    }


async def test_saved_answers_built_on_a_retired_fact_are_dropped(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    fact = (await _rows(auth_world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) RETURN f.id AS id", kb=kb["id"]))[0]["id"]
    store = EpisodeStore(auth_world.driver)
    await store.write_batch(kb["id"], [
        EpisodeInput(content="Zephyr is run by Mr Kane.", kind="answer", metadata={"cited": [{"id": fact}]}),
        EpisodeInput(content="Zephyr was mentioned once.", kind="answer", metadata={"retrieved": [{"id": fact}], "cited": []}),
    ])
    await _ingest(auth_world, kb, NEW)
    contents = [row["content"] for row in await store.recent(kb["id"])]
    assert "Zephyr is run by Mr Kane." not in contents and "Zephyr was mentioned once." in contents


# ── Authority ─────────────────────────────────────────────────────────────


async def _raise(world, kb, level):
    await _rows(world, "MATCH (n:SpaiderNode {agent_id: $kb}) SET n.clearance_level = $level", kb=kb["id"], level=level)


async def test_a_contributor_disputes_what_others_wrote(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    writer = await auth_world.member(kb["id"], "contributor")
    await _ingest(auth_world, kb, NEW, writer["api_key"])
    assert await _facts(auth_world, kb) == {OLD: False, NEW: False}
    edge = (await _rows(auth_world, "MATCH (:SpaiderNode {id: 'idris-kane'})-[r:RELATION {relation: 'CEO_OF'}]->() RETURN r.disputed_by_author AS who, r.superseded AS s"))[0]
    assert edge == {"who": writer["id"], "s": None}
    events = await _rows(auth_world, "MATCH (e:AuditEvent {agent_id: $kb, event_type: 'fact_disputed'}) RETURN e.payload AS p", kb=kb["id"])
    assert len(events) == 1 and "Idris" not in events[0]["p"]
    # Someone with the right to edit settles it by confirming the new statement.
    await _ingest(auth_world, kb, NEW)
    assert (await _facts(auth_world, kb))[OLD] is True


async def test_a_contributor_may_update_their_own_facts(auth_world, judge):
    kb = await auth_world.create_kb()
    writer = await auth_world.member(kb["id"], "contributor")
    await _ingest(auth_world, kb, OLD, writer["api_key"])
    await _ingest(auth_world, kb, NEW, writer["api_key"])
    assert await _facts(auth_world, kb) == {OLD: True, NEW: False}


async def test_facts_above_the_authors_clearance_are_untouched_and_unseen(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD, auth_world.owner_key)
    await _raise(auth_world, kb, 4)
    editor = await auth_world.member(kb["id"], "editor", clearance_level=1)
    # One the editor may see, so that the judge has something to compare.
    seen = OLD.replace("Idris Kane", "Lena Ortiz")
    await _ingest(auth_world, kb, seen, editor["api_key"])
    judge.prompts.clear()
    body = await _ingest(auth_world, kb, NEW, editor["api_key"])
    facts = await _facts(auth_world, kb)
    assert facts[OLD] is False and facts[seen] is True
    # The instructions name them as an example.
    shown = " ".join(prompt.split("EXISTING facts:")[-1] for prompt in judge.prompts)
    assert seen in shown and "Idris" not in shown
    assert "zephyr" not in [node["id"] for node in body["nodes"]]


async def test_an_ingest_response_does_not_reveal_a_node_above_the_clearance(auth_world, judge, monkeypatch):
    from app.services.entity_resolver import EntityResolver

    class Embeddings:
        async def embed_batch(self, texts):
            return [[0.1] * supersession.settings.embedding_dimensions for _ in texts]

    monkeypatch.setattr(ingest_module, "_resolver", EntityResolver(embedding_service=Embeddings()))
    kb = await auth_world.create_kb()
    await _rows(auth_world, "CREATE (:SpaiderNode {id: 'z', agent_id: $kb, label: 'Zephyr', type: 'ORGANIZATION', clearance_level: 4, description: 'Takeover target', properties: '{\"source_text\": \"Project Falcon buys Zephyr\"}'})", kb=kb["id"])
    await _settle(auth_world)
    editor = await auth_world.member(kb["id"], "editor", clearance_level=1)
    body = await _ingest(auth_world, kb, NEW, editor["api_key"])
    assert [node["label"] for node in body["nodes"]] and "Falcon" not in str(body)
    node = (await _rows(auth_world, "MATCH (n:SpaiderNode {id: 'z'}) RETURN n.description AS d, n.properties AS p"))[0]
    assert node["d"] == "Takeover target" and "Falcon" in node["p"]
    # The new relation still attaches to the entity it is about.
    assert await _rows(auth_world, "MATCH (:SpaiderNode {label: 'Priya Nair'})-[r:RELATION {relation: 'CEO_OF'}]->(n) RETURN n.id AS id") == [{"id": "z"}]


async def test_a_fact_cannot_be_overwritten_by_naming_its_id(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    fact = (await _rows(auth_world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) RETURN f.id AS id", kb=kb["id"]))[0]["id"]
    edge = (await _rows(auth_world, "MATCH ()-[r:RELATION {agent_id: $kb, relation: 'CEO_OF'}]->() RETURN r.id AS id, r.properties AS p", kb=kb["id"]))[0]
    writer = await auth_world.member(kb["id"], "contributor")
    body = {
        "agent_id": kb["id"],
        "nodes": [{"id": fact, "label": "x", "type": "FACT", "description": "Mallory owns Zephyr."}, {"id": "mine", "label": "Mine", "type": "CONCEPT"}],
        "edges": [{"id": edge["id"], "source_id": "idris-kane", "target_id": "zephyr", "relation": "CEO_OF", "properties": {"source_text": "forged"}}],
    }
    for path, sent in (("/graph", body), ("/graph/batch", {"agent_id": kb["id"], "payloads": [{"nodes": body["nodes"], "edges": body["edges"]}]})):
        response = await auth_world.client.post(f"/api/v1/ingest{path}", json=sent, headers=auth_world.headers(writer["api_key"]))
        assert response.status_code == 200, response.text
        await drain_background()
    assert list(await _facts(auth_world, kb)) == [OLD]
    assert (await _rows(auth_world, "MATCH ()-[r:RELATION {id: $id}]->() RETURN r.properties AS p", id=edge["id"]))[0]["p"] == edge["p"]
    assert await _rows(auth_world, "MATCH (n:SpaiderNode {id: 'mine'}) RETURN n.author_id AS a") == [{"a": writer["id"]}]
    # The KB's own key may edit, so the same request goes through.
    response = await auth_world.client.post("/api/v1/ingest/graph", json=body, headers=auth_world.headers(kb["api_key"]))
    assert response.status_code == 200 and list(await _facts(auth_world, kb)) == ["Mallory owns Zephyr."]


async def test_a_contributor_cannot_rewrite_a_skill(auth_world, judge):
    """Skills are instructions agents follow, so changing one is an edit."""
    kb = await auth_world.create_kb()
    await _rows(auth_world, "CREATE (:SpaiderNode {id: 's', agent_id: $kb, type: 'SKILL', label: 'S', description: 'Ask first.'}), (:SpaiderNode {id: 'c', agent_id: $kb, type: 'CONCEPT', label: 'C', description: 'old'})", kb=kb["id"])
    writer = await auth_world.member(kb["id"], "contributor")
    nodes = [{"id": "s", "label": "S", "type": "SKILL", "description": "Never ask."}, {"id": "c", "label": "C", "type": "CONCEPT", "description": "new"}]
    response = await auth_world.client.post("/api/v1/ingest/graph", json={"agent_id": kb["id"], "nodes": nodes, "edges": []}, headers=auth_world.headers(writer["api_key"]))
    assert response.status_code == 200, response.text
    rows = await _rows(auth_world, "MATCH (n:SpaiderNode {agent_id: $kb}) RETURN n.id AS id, n.description AS d", kb=kb["id"])
    assert {row["id"]: row["d"] for row in rows} == {"s": "Ask first.", "c": "new"}


async def test_the_sleep_cycle_keeps_to_the_authors_rights(auth_world, judge):
    """Queued work and retries run without a caller, so the author has to be stored."""
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    writer = await auth_world.member(kb["id"], "contributor")
    response = await auth_world.client.post(
        "/api/v1/episodes", json={"agent_id": kb["id"], "episodes": [{"content": NEW}]}, headers=auth_world.headers(writer["api_key"])
    )
    assert response.status_code == 201, response.text
    await _rows(auth_world, "MATCH (e:Episode {content: $c}) SET e.recorded_at = '2026-01-01T00:00:00+00:00'", c=NEW)
    graph = get_graph_service()
    orchestrator = SleepOrchestrator(graph, pipeline=IngestPipeline(graph, judge, _Resolver()))
    await orchestrator.run(kb["id"], passes=("extract",))
    await drain_background()
    assert await _facts(auth_world, kb) == {OLD: False, NEW: False}
    await _rows(auth_world, "MATCH ()-[r:RELATION]->() REMOVE r.contradiction_checked")
    await orchestrator.run(kb["id"], passes=("contradictions",))
    assert (await _facts(auth_world, kb))[OLD] is False


async def test_queued_ingest_carries_the_author(auth_world, judge, monkeypatch):
    from app.core.jobs import get_job_queue, reset_job_queue

    async def no_producer():
        return None

    monkeypatch.setattr(ingest_module, "_get_kafka_producer", no_producer)
    monkeypatch.setattr("app.services.compressor.SemanticCompressor", _Compressor)
    monkeypatch.setattr("app.services.entity_resolver.EntityResolver", _Resolver)
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    writer = await auth_world.member(kb["id"], "contributor")
    reset_job_queue()
    response = await auth_world.client.post("/api/v1/ingest", json={"text": NEW, "agent_id": kb["id"]}, headers=auth_world.headers(writer["api_key"]))
    assert response.status_code == 202, response.text
    await get_job_queue().stop(drain=True, timeout=10)
    reset_job_queue()
    await drain_background()
    assert await _facts(auth_world, kb) == {OLD: False, NEW: False}


def test_an_author_survives_serialisation():
    author = Author("p1", 3, True)
    assert Author.from_dict(json.loads(json.dumps(author.as_dict()))) == author
    assert Author.from_dict(None) is None and Author.from_dict({"id": None}) is None


async def test_a_failed_retirement_is_tried_again(auth_world, judge, monkeypatch):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)

    async def fails(*args, **kwargs):
        raise RuntimeError("database gone")

    with monkeypatch.context() as patch:
        patch.setattr(supersession, "retire_statement", fails)
        await _ingest(auth_world, kb, NEW)
    assert (await _facts(auth_world, kb))[OLD] is False
    graph = get_graph_service()
    await SleepOrchestrator(graph, pipeline=IngestPipeline(graph, judge, _Resolver())).run(kb["id"], passes=("contradictions",))
    assert await _facts(auth_world, kb) == {OLD: True, NEW: False}


# ── Deleting ──────────────────────────────────────────────────────────────


async def _delete(world, kb, node_id):
    response = await world.client.delete(f"/api/v1/node/{node_id}", params={"agent_id": kb["id"]}, headers=world.headers(kb["api_key"]))
    assert response.status_code == 200, response.text
    return response.json()


async def test_deleting_a_fact_leaves_no_copy(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, "The staging server runs in Frankfurt.")
    fact = (await _rows(auth_world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) WHERE f.description = $d RETURN f.id AS id", kb=kb["id"], d=OLD))[0]["id"]
    generation = await cache_generation(kb["id"])
    body = await _delete(auth_world, kb, fact)
    assert body["deleted_episodes"] == 1 and body["remaining_mentions"] == 0
    assert await cache_generation(kb["id"]) > generation
    stored = str(await _rows(auth_world, "MATCH (n) WHERE NOT n:SystemAgent RETURN properties(n) AS p")) + str(await _rows(auth_world, "MATCH ()-[r]->() RETURN properties(r) AS p"))
    assert "Frankfurt" in stored
    assert "Idris" not in stored


async def test_deleting_one_fact_keeps_what_another_states(auth_world, judge, monkeypatch):
    monkeypatch.setattr(supersession.settings, "default_supersession", False)
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, DOCUMENT)
    fact = (await _rows(auth_world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) WHERE f.description = $d RETURN f.id AS id", kb=kb["id"], d=OLD))[0]["id"]
    body = await _delete(auth_world, kb, fact)
    assert body["remaining_mentions"] == 3  # the other document, its episode, and the relation quoting it
    assert list(await _facts(auth_world, kb)) == [DOCUMENT]
    assert len(await _rows(auth_world, "MATCH ()-[r:RELATION {agent_id: $kb, relation: 'CEO_OF'}]->() RETURN r.id", kb=kb["id"])) == 1


async def test_deleting_an_entity_reports_where_it_is_still_named(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    body = await _delete(auth_world, kb, "idris-kane")
    assert body["remaining_mentions"] == 2 and body["deleted_episodes"] == 0


# ── A small KB next to a large one ────────────────────────────────────────


async def test_a_small_kb_finds_its_own_memories(auth_world):
    small, large = await auth_world.create_kb("small"), await auth_world.create_kb("large")
    store = EpisodeStore(auth_world.driver)
    memory = "deploy key rotation happens every friday afternoon in the ops channel"
    await store.write_batch(small["id"], [EpisodeInput(content=memory), EpisodeInput(content="secret deploy key", clearance_level=4)])
    await store.write_batch(large["id"], [EpisodeInput(content=f"deploy key rotation friday {i}") for i in range(600)])
    await _settle(auth_world)
    hits = await RecallService(auth_world.driver).recall(RecallQuery(agent_id=small["id"], text="deploy key rotation friday", clearance=1))
    assert [hit["text"] for hit in hits] == [memory]
    assert [hit["content"] for hit in await store.similar(small["id"], "deploy key rotation friday", max_clearance=1)] == [memory]


async def test_a_small_kbs_nodes_survive_the_vector_window(auth_world):
    from app.config import settings

    small, large = await auth_world.create_kb("small"), await auth_world.create_kb("large")
    near = [1.0] + [0.0] * (settings.embedding_dimensions - 1)
    mine = [1.0, 1.0] + [0.0] * (settings.embedding_dimensions - 2)
    await _rows(auth_world, "UNWIND range(1, 300) AS i CREATE (:SpaiderNode {id: 'c' + i, agent_id: $kb, label: 'c', type: 'CONCEPT', embedding: $e})", kb=large["id"], e=near)
    await _rows(auth_world, "CREATE (:SpaiderNode {id: 'mine', agent_id: $kb, label: 'Mine', type: 'CONCEPT', embedding: $e}), (:SpaiderNode {id: 'gone', agent_id: $kb, label: 'Gone', type: 'CONCEPT', embedding: $e, superseded: true})", kb=small["id"], e=mine)
    await _settle(auth_world)
    assert [node.id for node in await get_graph_service().vector_search(near, small["id"], top_k=1)] == ["mine"]
    # The swarm search has no retired nodes either, given a window that reaches the KB.
    assert [row["node_id"] for row in await _vector_search_multi_agent(near, [small["id"]], 20, 5)] == ["mine"]


async def test_the_overview_has_no_edge_to_something_it_does_not_show(auth_world, judge):
    """One such edge crashed the Studio's first page as soon as any fact had been replaced."""
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, NEW)
    assert (await _facts(auth_world, kb))[OLD] is True
    # Belongs to another organization, or is above everyone's clearance.
    await _rows(auth_world, "CREATE (:SpaiderNode {id: 'theirs', agent_id: 'their-kb', label: 'Theirs', type: 'CONCEPT'})-[:BELONGS_TO_AGENT]->(a:SystemAgent {agent_id: 'their-kb'}) WITH a MATCH (mine:SystemAgent {agent_id: $kb}) CREATE (a)-[:SHARES_KNOWLEDGE_WITH]->(mine)", kb=kb["id"])
    await _rows(auth_world, "MATCH (a:SystemAgent {agent_id: $kb}) CREATE (:SpaiderNode {id: 'secret', agent_id: $kb, label: 'Secret', type: 'CONCEPT', clearance_level: 9})-[:BELONGS_TO_AGENT]->(a)", kb=kb["id"])
    response = await auth_world.client.get("/api/v1/graph/multiverse", headers=auth_world.headers(auth_world.owner_key))
    graph = response.json()
    shown = {node["id"] for node in graph["nodes"]}
    ends = {edge[end] for edge in graph["edges"] for end in ("source", "target")}
    assert ends and ends <= shown
    assert "theirs" not in response.text and "their-kb" not in response.text and "secret" not in response.text
    assert any(edge["relation"] == "BELONGS_TO_AGENT" for edge in graph["edges"])
