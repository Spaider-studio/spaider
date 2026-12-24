# ruff: noqa: E501, F811
"""An answer rests on what somebody said, not on what a model made of it."""
from __future__ import annotations

import json

import pytest

from app.api.v1 import ingest as ingest_module
from app.models.schemas import Edge, GraphPayload, Node
from app.services.evidence import (
    drop_invented_descriptions, keep_what_was_said, says, stream_without_invented_years, without_invented_years,
)
from tests.core.test_retired_facts import _Resolver, _rows
from tests.core.test_reviews import _settle

SIGNED = "Wayne Enterprises signed the contract with Vexa."
INVENTED = "a fictional company in the DC Comics universe"
SHIPS = "Atlas ships on June 28."


class _KnowsBetter:
    """gpt-4o-mini, on names that it recognises."""

    async def extract(self, text, context=None):
        nodes = [
            Node(id="wayne", label="Wayne Enterprises", type="ORGANIZATION", properties={
                "description": INVENTED, "aliases": ["WayneCorp", "Wayne"], "source_text": text, "temporal": "1939", "confidence": 1.0,
            }),
            Node(id="vexa", label="Vexa", type="ORGANIZATION", description="signed the contract", properties={"employees": 400}),
        ]
        return GraphPayload(nodes=nodes, edges=[Edge(source_id="wayne", target_id="vexa", relation="SIGNED", properties={
            "description": "Wayne Enterprises acquired Vexa", "source_text": "Wayne signed a deal in 2023", "temporal": "2023",
        })])


@pytest.fixture
async def kb(auth_world, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _KnowsBetter())
    monkeypatch.setattr(ingest_module, "_resolver", _Resolver())
    created = await auth_world.create_kb("memory")
    created["headers"] = auth_world.headers(auth_world.owner_key)
    return created


async def _say(world, kb, text):
    response = await world.client.post("/api/v1/ingest/sync", json={"agent_id": kb["id"], "text": text}, headers=kb["headers"])
    assert response.status_code == 200, response.text
    await _settle(world)


async def _ask(world, kb, question):
    response = await world.client.post("/api/v1/query", json={"agent_id": kb["id"], "question": question}, headers=kb["headers"])
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(("text", "claim", "said"), [
    ("Dana at Globex works in finance.", "Company involved in finance", False),
    ("Atlas moves the database.", "Database migration project", False),
    (SIGNED, INVENTED, False),
    (SHIPS, "June 28, 2023", False),
    (SHIPS, "June 28", True),
    ("Olivia (CTO) confirmed the review.", "CTO", True),
    ("Die Rechnungen prüft Jana Vogt.", "prüft Rechnungen", True),
])
def test_what_a_text_says(text, claim, said):
    assert says(text, claim) is said


async def test_an_extraction_keeps_only_what_the_text_says():
    payload = await _KnowsBetter().extract(SIGNED)
    keep_what_was_said(payload, SIGNED)
    wayne, vexa = payload.nodes
    assert wayne.properties == {"aliases": ["Wayne"], "source_text": SIGNED, "confidence": 1.0}
    assert vexa.description == "signed the contract" and vexa.properties == {}
    # A quote in the model's own words becomes the sentence it means.
    assert payload.edges[0].properties == {"source_text": SIGNED}


async def test_what_a_model_knows_about_a_name_is_not_stored_and_not_told(auth_world, kb, openai_stub):
    await _say(auth_world, kb, SIGNED)
    assert INVENTED not in str(await _rows(auth_world, "MATCH (n) WHERE n.agent_id = $kb RETURN properties(n) AS p", kb=kb["id"]))
    openai_stub.chat_calls.clear()
    await _ask(auth_world, kb, "Who is Wayne Enterprises?")
    asked = json.dumps(openai_stub.chat_calls)
    assert SIGNED in asked and "DC Comics" not in asked
    assert "whatever you know about it from elsewhere does not belong in the answer" in asked


async def _describe(world, kb, description, **more):
    """As 0.6 stored it."""
    await _rows(world, "MATCH (n:SpaiderNode {agent_id: $kb, label: 'Wayne Enterprises'}) SET n.description = $text, n.properties = $props, n += $more",
                kb=kb["id"], text=description, props=json.dumps({"description": description, "employees": 90000}), more=more)


@pytest.mark.parametrize("known_origin", [True, False])
async def test_a_description_that_exists_already_is_no_evidence(auth_world, kb, openai_stub, known_origin):
    await _say(auth_world, kb, SIGNED)
    if known_origin:
        await _describe(auth_world, kb, INVENTED)
    else:
        await _describe(auth_world, kb, INVENTED, description_from=None, properties_from=None)
    await auth_world.client.post("/api/v1/episodes", json={"agent_id": kb["id"], "episodes": [{"content": "Wayne Enterprises pays late."}]}, headers=kb["headers"])
    openai_stub.chat_calls.clear()
    await _ask(auth_world, kb, "Who is Wayne Enterprises?")
    asked = json.dumps(openai_stub.chat_calls)
    assert SIGNED in asked and "DC Comics" not in asked and "90000" not in asked
    body = {"agent_id": kb["id"], "query": "fictional company in the DC Comics universe"}
    assert (await auth_world.client.post("/api/v1/recall", json=body, headers=kb["headers"])).json()["results"] == []


async def test_a_description_that_somebody_gave_is_evidence(auth_world, kb, openai_stub):
    """Sent as it is, by a person or a connector, also if a stored sentence names the thing later."""
    payload = {"agent_id": kb["id"], "nodes": [{"id": "wayne", "label": "Wayne Enterprises", "type": "ORGANIZATION", "description": "Our printing company in Leeds", "properties": {}}], "edges": []}
    response = await auth_world.client.post("/api/v1/ingest/graph", json=payload, headers=kb["headers"])
    assert response.status_code in (200, 201), response.text
    await _say(auth_world, kb, SIGNED)
    openai_stub.chat_calls.clear()
    await _ask(auth_world, kb, "Who is Wayne Enterprises?")
    asked = json.dumps(openai_stub.chat_calls)
    assert "Our printing company in Leeds" in asked and "DC Comics" not in asked
    body = {"agent_id": kb["id"], "query": "printing company in Leeds"}
    [hit] = (await auth_world.client.post("/api/v1/recall", json=body, headers=kb["headers"])).json()["results"]
    assert hit["text"] == "Wayne Enterprises: Our printing company in Leeds"


async def test_the_upgrade_removes_descriptions_that_their_text_does_not_support(auth_world, kb):
    await _say(auth_world, kb, SIGNED)
    await _describe(auth_world, kb, INVENTED)
    await _rows(auth_world, "MATCH (e:Episode {agent_id: $kb}) MATCH (n:SpaiderNode {agent_id: $kb, label: 'Wayne Enterprises'}) SET n.description_from = e.id, n.properties_from = null", kb=kb["id"])
    assert await drop_invented_descriptions(auth_world.driver) == 1
    left = {row["label"]: (row["description"], json.loads(row["properties"])) for row in await _rows(auth_world, "MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.type <> 'FACT' RETURN n.label AS label, n.description AS description, n.properties AS properties", kb=kb["id"])}
    assert left["Wayne Enterprises"] == (None, {"employees": 90000})
    assert left["Vexa"][0] == "signed the contract"  # that one is in the text
    assert await drop_invented_descriptions(auth_world.driver) == 0


async def test_an_older_description_of_unknown_origin_is_kept(auth_world, kb):
    await _say(auth_world, kb, SIGNED)
    await _describe(auth_world, kb, INVENTED, description_from=None, properties_from=None)
    assert await drop_invented_descriptions(auth_world.driver) == 0


# ── Dates ─────────────────────────────────────────────────────────────────

_KNOWN = "Atlas ships on June 28. The pilot started in 2026."
_ANSWERS = [
    ("Atlas ships on June 28, 2023 [n1].", "Atlas ships on June 28 [n1]."),
    ("June 28, 2023", "June 28"),
    ("Es wird am 28. Juni 2023 ausgeliefert.", "Es wird am 28. Juni ausgeliefert."),
    ("Am 28.06.2023.", "Am 28.06."),
    ("It is planned for 2023-06-28 [n1].", "It is planned for 06-28 [n1]."),
    ("It ships in June 2023, after the pilot.", "It ships in June, after the pilot."),
    ("It ships in 2023 [n1].", "It ships [n1]."),
    # Said, or no year at all.
    ("The pilot started in 2026.", "The pilot started in 2026."),
    ("It costs 2000 euros in May.", "It costs 2000 euros in May."),
    ("Nothing stored says when. You may ask Dana.", "Nothing stored says when. You may ask Dana."),
]


@pytest.mark.parametrize(("answer", "expected"), _ANSWERS)
async def test_a_year_that_nobody_mentioned_is_taken_out(answer, expected):
    assert without_invented_years(answer, _KNOWN) == expected
    for size in (1, 2, 3, 5, 8, 200):
        async def tokens(size=size):
            for start in range(0, len(answer), size):
                yield answer[start:start + size]

        assert "".join([part async for part in stream_without_invented_years(tokens(), _KNOWN)]) == expected, size


async def test_an_answer_does_not_complete_a_date(auth_world, kb, openai_stub):
    openai_stub.reply = lambda messages: (
        '{"is_sufficient": true, "confidence": 0.9}' if "is_sufficient" in str(messages) else "Atlas ships on June 28, 2023."
    )
    # A quick note carries the date on which it was written, and that is not the year it speaks of.
    await auth_world.client.post("/api/v1/episodes", json={"agent_id": kb["id"], "episodes": [{"content": SHIPS, "occurred_at": "2023-02-01T10:00:00Z"}]}, headers=kb["headers"])
    assert (await _ask(auth_world, kb, "When does Atlas ship?"))["answer"] == "Atlas ships on June 28."
    async with auth_world.client.stream("POST", "/api/v1/query/stream", json={"agent_id": kb["id"], "question": "When will Atlas ship?"}, headers=kb["headers"]) as response:
        text = "".join([part async for part in response.aiter_text()])
    said = "".join(line.removeprefix("data: ") for line in text.splitlines() if line.startswith("data: ") and "query_id" not in line)
    assert "June 28" in said and "2023" not in said


async def test_what_is_known_only_by_its_relations_can_be_asked_for(auth_world, kb, openai_stub):
    """An imported graph may hold names and relations and no sentence at all."""
    payload = {
        "agent_id": kb["id"],
        "nodes": [{"id": "dana", "label": "Dana Reyes", "type": "PERSON", "properties": {}}, {"id": "atlas", "label": "Atlas", "type": "PROJECT", "properties": {}}],
        "edges": [{"source_id": "dana", "target_id": "atlas", "relation": "LEADS"}],
    }
    assert (await auth_world.client.post("/api/v1/ingest/graph", json=payload, headers=kb["headers"])).status_code in (200, 201)
    await _settle(auth_world)
    openai_stub.chat_calls.clear()
    assert (await _ask(auth_world, kb, "Who leads Atlas?"))["answer"] != "Nothing stored here is about this."
    assert "LEADS" in json.dumps(openai_stub.chat_calls)
    # Recall returns statements, and a name is none.
    body = {"agent_id": kb["id"], "query": "Atlas"}
    assert (await auth_world.client.post("/api/v1/recall", json=body, headers=kb["headers"])).json()["results"] == []


async def test_the_upgrade_ends_whatever_the_database_answers():
    """With a database that kept returning the same rows, it ran for ever and filled the memory."""
    class Same:
        rows = [{"key": "4:x:1", "description": INVENTED, "properties": "{}", "origins": None, "text": SIGNED}]
        asked = 0

        def session(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def run(self, cypher, **params):
            if "last" in params:
                Same.asked += 1
                self.answer = [row for row in self.rows if row["key"] > params["last"]]
            return self

        async def data(self):
            return self.answer

        async def consume(self):
            return None

    assert await drop_invented_descriptions(Same()) == 1 and Same.asked == 2
