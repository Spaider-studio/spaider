# ruff: noqa: E501, F811
"""A model describes an entity in its own words, so looking for the deleted sentence does not find its copies.

The extractor here never repeats the wording it was given. Each description has
to go with the text it came from, and stay when it came from another one.
"""
from __future__ import annotations

import json
import random

import pytest

from app.api.v1 import ingest as ingest_module
from app.core.jobs import drain_background
from app.models.schemas import Edge, GraphPayload, Node
from app.services import embedding_service, supersession
from app.services.entity_resolver import EntityResolver
from app.services.episode_store import EpisodeInput, EpisodeStore
from app.services.graph_service import get_graph_service
from app.services.knowledge_pr import KnowledgePRService
from app.services.query_service import QueryService
from tests.core.test_export_import import _export, _import
from tests.core.test_retired_facts import _delete, _recall, _rows, _settle, judge  # noqa: F401
from tests.core.test_reviews import reviewed  # noqa: F401

CASH = "Kestrel Bakery accepts only cash."
CARDS = "Kestrel Bakery takes every card."
STAFF = "Kestrel Bakery site has 40 staff."
HOURS = "Kestrel Bakery opens at seven."
LETTER = f"{CASH} Marta Quill runs the night shift. Deliveries arrive by rail."
REWORDED = ("no cards", "coins and notes", "cash_payments")

# text: (entity -> properties, relations). Nothing here repeats three words of its sentence.
_EXTRACTED = {
    CASH: (
        {"Kestrel Bakery": {"description": "Shop where no cards work", "source_text": "Pays in coins and notes", "policy": "cash_payments"},
         "Cash": {"description": "What the shop wants, coins and notes"}},
        [("Kestrel Bakery", "Cash", "ACCEPTS", "Settles in coins and notes")],
    ),
    CARDS: ({"Kestrel Bakery": {"description": "Shop with a card terminal"}, "Cards": {}}, [("Kestrel Bakery", "Cards", "ACCEPTS", "Has a terminal")]),
    STAFF: ({"Kestrel Bakery": {"description": "Employer of forty people", "headcount": 40}}, []),
    HOURS: ({"Kestrel Bakery": {"description": "An early opener"}}, []),
    LETTER: (
        {"Kestrel Bakery": {"description": "Shop where no cards work", "policy": "cash_payments"}, "Cash": {"description": "What the shop wants, coins and notes"},
         "Marta Quill": {"description": "Supervises after dark"}},
        [("Kestrel Bakery", "Cash", "ACCEPTS", "Settles in coins and notes"), ("Marta Quill", "Kestrel Bakery", "RUNS_SHIFT_AT", "Supervises after dark")],
    ),
}


class _Rewording:
    async def extract(self, text, context=None):
        entities, relations = _EXTRACTED[text]
        nodes = {label: Node(label=label, type="CONCEPT", properties=dict(properties)) for label, properties in entities.items()}
        edges = [
            Edge(source_id=nodes[a].id, target_id=nodes[b].id, relation=relation, properties={"source_text": said})
            for a, b, relation, said in relations
        ]
        return GraphPayload(nodes=list(nodes.values()), edges=edges)


class _Embeddings:
    seen: list[str] = []

    async def embed_batch(self, texts):
        self.seen.extend(texts)
        return [[random.Random(f"{text}{i}").random() - 0.5 for i in range(1536)] for text in texts]


@pytest.fixture
def rewording(monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _Rewording())
    # Since 0.7 a text in a model's own words is not stored. Older ones are still there and have to go as well.
    monkeypatch.setattr("app.services.ingest_pipeline.keep_what_was_said", lambda payload, text: None)
    monkeypatch.setattr(ingest_module, "_resolver", EntityResolver(_Embeddings()))
    monkeypatch.setattr(supersession.settings, "default_supersession", False)


async def _ingest(world, kb, text):
    response = await world.client.post("/api/v1/ingest/sync", json={"text": text, "agent_id": kb["id"]}, headers=world.headers(kb["api_key"]))
    assert response.status_code == 200, response.text
    await drain_background()
    await _settle(world)


async def _fact(world, kb, text):
    return (await _rows(world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) WHERE f.description = $d RETURN f.id AS id", kb=kb["id"], d=text))[0]["id"]


async def _entity(world, kb, label="Kestrel Bakery"):
    rows = await _rows(world, "MATCH (n:SpaiderNode {agent_id: $kb, label: $label}) RETURN properties(n) AS p", kb=kb["id"], label=label)
    return rows[0]["p"] if rows else None


async def _served(world, kb, question="How can I pay at Kestrel Bakery, cash or cards?"):
    """What people and models get to see."""
    headers = world.headers(world.owner_key)
    pages = [str(await _recall(world, kb, question))]
    for path in (f"/api/v1/graph?agent_id={kb['id']}", f"/api/v1/agents/{kb['id']}/export"):
        response = await world.client.get(path, headers=headers)
        assert response.status_code == 200, response.text
        pages.append(response.text)
    pages.append((await QueryService(get_graph_service()).retrieve_swarm_context_v2(kb["id"], question))[0])
    return pages


def _still(pages, words=REWORDED):
    return [word for word in words for page in pages if word in page]


async def _everything(world):
    rows = await _rows(world, "MATCH (n) RETURN properties(n) AS p") + await _rows(world, "MATCH ()-[r]->() RETURN properties(r) AS p")
    return json.dumps(rows, default=str, ensure_ascii=False)


# ── Deleting ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("order", [(CASH, STAFF), (STAFF, CASH), (STAFF, CASH, HOURS)])
async def test_deleting_a_fact_takes_its_reworded_copies_along(auth_world, rewording, order):
    kb = await auth_world.create_kb()
    for text in order:
        await _ingest(auth_world, kb, text)
    assert _still(await _served(auth_world, kb))  # the check below can fail

    body = await _delete(auth_world, kb, await _fact(auth_world, kb, CASH))
    await _settle(auth_world)
    assert body["remaining_mentions"] == 0
    assert _still(await _served(auth_world, kb)) == []
    assert _still([await _everything(auth_world)]) == []

    # What the other text says about the same entity is still there, and served.
    bakery = await _entity(auth_world, kb)
    assert bakery["description"] == "Employer of forty people" and json.loads(bakery["properties"])["headcount"] == 40
    assert "Employer of forty people" in "".join(await _served(auth_world, kb, "Who works at Kestrel Bakery?"))


async def test_an_entity_nobody_can_place_loses_its_description(auth_world, rewording):
    """Written by 0.5, where nothing says which text a description came from."""
    kb = await auth_world.create_kb()
    for text in (CASH, STAFF):
        await _ingest(auth_world, kb, text)
    await _rows(auth_world, "MATCH (n:SpaiderNode {agent_id: $kb}) REMOVE n.description_from, n.source_text_from, n.properties_from, n.episode_id, n.author_id", kb=kb["id"])
    await _rows(auth_world, "MATCH ()-[r:RELATION {agent_id: $kb}]->() REMOVE r.episode_ids, r.author_id", kb=kb["id"])
    await _delete(auth_world, kb, await _fact(auth_world, kb, CASH))
    await _settle(auth_world)
    assert _still(await _served(auth_world, kb), REWORDED[:2]) == []
    assert "description" not in await _entity(auth_world, kb)
    assert await _entity(auth_world, kb, "Cash") is None  # only this text ever named it
    assert (await _rows(auth_world, "MATCH ()-[r:RELATION {agent_id: $kb, relation: 'ACCEPTS'}]->() RETURN r.id", kb=kb["id"])) == []


async def test_deleting_leaves_no_trace_in_the_vector(auth_world, rewording, monkeypatch):
    monkeypatch.setattr(embedding_service.EmbeddingService, "embed_batch", _Embeddings().embed_batch)
    kb = await auth_world.create_kb()
    for text in (CASH, STAFF):
        await _ingest(auth_world, kb, text)
    before = (await _entity(auth_world, kb))["embedding"]
    _Embeddings.seen.clear()
    await _delete(auth_world, kb, await _fact(auth_world, kb, CASH))
    await drain_background()
    after = (await _entity(auth_world, kb))["embedding"]
    assert after != before and _Embeddings.seen == ["Kestrel Bakery: Employer of forty people"]


async def test_an_answer_that_cited_the_entity_goes_too(auth_world, rewording):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, STAFF)
    store, bakery = EpisodeStore(auth_world.driver), (await _entity(auth_world, kb))["id"]
    await store.write_batch(kb["id"], [EpisodeInput(content="Forty people work there.", kind="answer", metadata={"cited": [{"id": bakery}]})])
    await _ingest(auth_world, kb, CASH)
    await store.write_batch(kb["id"], [EpisodeInput(content="Bring paper money.", kind="answer", metadata={"cited": [{"id": bakery}]})])
    await _rows(auth_world, "MATCH (n:SpaiderNode {agent_id: $kb, id: $id}) CREATE (:InteractionNode {id: 'i1', agent_id: $kb, question: 'How to pay?', answer_summary: 'Bring paper money.'})-[:INFORMED_BY]->(n)", kb=kb["id"], id=bakery)
    await _delete(auth_world, kb, await _fact(auth_world, kb, CASH))
    left = await _everything(auth_world)
    assert "Bring paper money." not in left
    assert "Forty people work there." in left  # older than the deleted fact


async def test_remaining_mentions_counts_entities(auth_world, rewording):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, CASH)
    await _rows(auth_world, "CREATE (:SpaiderNode {id: 'typed-in', agent_id: $kb, type: 'CONCEPT', label: 'Till', description: $d, properties: '{}'})", kb=kb["id"], d=f"Note: {CASH}")
    assert (await _delete(auth_world, kb, await _fact(auth_world, kb, CASH)))["remaining_mentions"] == 1


# ── Replacing ─────────────────────────────────────────────────────────────


@pytest.fixture
async def desk(reviewed, rewording):
    response = await reviewed.call("POST", f"/agents/{reviewed.kb['id']}/supersession", supersede=False)
    assert response.status_code == 200
    return reviewed


async def _say(desk, text):
    await desk.ingest(text, who="editor", expect=200)
    await _settle(desk.world)


@pytest.mark.parametrize("earlier", [(CASH,), (STAFF, CASH), (CASH, STAFF)])
async def test_replacing_a_fact_takes_its_reworded_copies_along(desk, earlier):
    kb = {**desk.kb, "api_key": desk.keys["kb"]}
    for text in earlier:
        await _say(desk, text)
    before = await desk.snapshot()
    proposal = await desk.propose(CARDS)
    view = await desk.decide(proposal, "accept", replaces=[CASH])
    assert view["result"]["replaced"] == [CASH]
    await _settle(desk.world)
    bakery = await _entity(desk.world, kb)
    assert _still([json.dumps(bakery)]) == []
    context = (await QueryService(get_graph_service()).retrieve_swarm_context_v2(kb["id"], "How can I pay at Kestrel Bakery?"))[0]
    assert _still([context, str(await desk.recall("How can I pay at Kestrel Bakery?"))]) == []
    current = await _rows(desk.world, "MATCH (:SpaiderNode {agent_id: $kb})-[r:RELATION {relation: 'ACCEPTS'}]->(b) WHERE NOT coalesce(r.superseded, false) RETURN b.label AS b", kb=kb["id"])
    assert current == [{"b": "Cards"}]  # the relation is worded differently too
    assert bakery["description"] in ("Shop with a card terminal", "Employer of forty people")

    await desk.decide(proposal, "revert")
    assert await desk.snapshot() == before


async def test_replacing_one_sentence_keeps_what_the_rest_of_the_letter_says(desk):
    await _say(desk, LETTER)
    await desk.decide(await desk.propose(CARDS), "accept", replaces=[CASH])
    kb = desk.kb
    assert _still([json.dumps(await _entity(desk.world, kb))]) == []
    assert (await _entity(desk.world, kb, "Marta Quill"))["description"] == "Supervises after dark"


async def test_a_later_undo_does_not_bring_deleted_words_back(desk):
    await _say(desk, CASH)
    await _say(desk, STAFF)
    proposal = await desk.propose(HOURS)
    await desk.decide(proposal, "accept")
    kb = {**desk.kb, "api_key": desk.keys["kb"]}
    await _delete(desk.world, kb, await _fact(desk.world, kb, CASH))
    assert _still([await _everything(desk.world)]) == []
    await desk.decide(proposal, "revert")
    assert _still([await _everything(desk.world)]) == []
    assert (await _entity(desk.world, kb))["description"] == "Employer of forty people"


# ── Copies ────────────────────────────────────────────────────────────────


async def test_an_imported_copy_still_knows_where_its_texts_came_from(auth_world, rewording, monkeypatch):
    kb = await auth_world.create_kb()
    for text in (CASH, STAFF):
        await _ingest(auth_world, kb, text)
    monkeypatch.setattr(embedding_service.EmbeddingService, "embed_batch", _Embeddings().embed_batch)
    copy = await auth_world.create_kb("copy")
    await _import(auth_world, await _export(auth_world, kb), target_agent_id=copy["id"])
    await _delete(auth_world, copy, await _fact(auth_world, copy, CASH))
    assert (await _entity(auth_world, copy))["description"] == "Employer of forty people"
    assert _still([json.dumps(await _entity(auth_world, copy))]) == []
    assert _still([json.dumps(await _entity(auth_world, kb))])  # the original is another knowledge base


async def test_a_summary_goes_with_the_quote_it_was_made_from(auth_world, rewording):
    kb = await auth_world.create_kb()
    for text in (STAFF, CASH):
        await _ingest(auth_world, kb, text)
    bakery = (await _entity(auth_world, kb))["id"]
    await get_graph_service().set_node_description(bakery, "They want coins and notes there.", agent_id=kb["id"])
    await _delete(auth_world, kb, await _fact(auth_world, kb, CASH))
    assert "coins" not in json.dumps(await _entity(auth_world, kb))


async def test_text_from_another_knowledge_base_belongs_to_no_episode_here(auth_world, rewording):
    source, target = await auth_world.create_kb("source"), await auth_world.create_kb("target")
    await _ingest(auth_world, source, STAFF)
    await _ingest(auth_world, target, CASH)
    service, owner = KnowledgePRService(auth_world.driver), await auth_world.identity.resolve_key(auth_world.owner_key)
    kpr = await service.create(owner, source["id"], target["id"], [(await _entity(auth_world, source))["id"]], "staff")
    await service.approve(owner, kpr["id"])
    bakery = await _entity(auth_world, target)
    # From a model over there, so it is no evidence here either, but no episode of this one stands behind it.
    assert bakery["description"] == "Employer of forty people" and bakery["description_from"] == f"kpr:{kpr['id']}"
    assert "properties_from" not in bakery
