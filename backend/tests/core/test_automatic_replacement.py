# ruff: noqa: E501, F811
"""What SpAIder may replace on its own, and how a person takes that back.

The judge here calls everything outdated, like a small model on a bad day. Only
the wording rules stand between it and the memory.
"""
from __future__ import annotations

import re

import pytest

from app.api.v1 import ingest as ingest_module
from app.models.schemas import Edge, GraphPayload, Node
from app.services import supersession
from app.services.supersession import leaves_no_doubt
from tests.core.test_retired_facts import NEW, OLD, _facts, _recall, _rows, _settle, judge  # noqa: F401
from tests.core.test_reviews import reviewed  # noqa: F401

# (what stood there, what arrives, what both are about)
_LISTS = [
    ("Tarnok supports English.", "Tarnok supports Polish.", "Tarnok"),
    ("Tarnok supports English.", "Tarnok now supports Polish.", "Tarnok"),
    ("Brelanda has an office in Rome.", "Brelanda has an office in Oslo.", "Brelanda"),
    ("Dario speaks Italian.", "Dario speaks Danish.", "Dario"),
    ("Tarnok unterstützt Englisch.", "Tarnok unterstützt jetzt auch Polnisch.", "Tarnok"),
    ("Payments run on Postgres.", "Payments run on Redis.", "Payments"),
    # One person can lead two companies, and one team can own two services.
    ("Priya Nair is the CEO of Zephyr.", "Priya Nair is the CEO of Borealis.", "Priya Nair"),
    ("The owner of the billing service is Team Falcon.", "The owner of the search service is Team Falcon.", "Team Falcon"),
    ("Zephyr is headquartered in Lisbon.", "Borealis is headquartered in Lisbon.", "Lisbon"),
    ("Priya Nair is the CEO of Zephyr.", "Lena Ortiz is also a CEO of Zephyr.", "Zephyr"),
]
_UPDATES = [
    (OLD, NEW, "Zephyr"),
    ("Zephyr's CEO is Idris Kane.", "The CEO of Zephyr is Priya Nair.", "Zephyr"),
    ("The owner of the billing service is Team Falcon.", "The owner of the billing service is Team Heron.", "billing service"),
    ("The status of Project Umbra is active.", "The status of Project Umbra is cancelled.", "Project Umbra"),
    ("Zephyr is headquartered in Lisbon.", "Zephyr is headquartered in Berlin.", "Zephyr"),
    ("Payments run on Postgres.", "Payments now run on MySQL.", "Payments"),
    ("Dana works at Zephyr.", "Dana moved to Borealis.", "Dana"),
    ("Der Status von Projekt Umbra ist aktiv.", "Der Status von Projekt Umbra ist beendet.", "Projekt Umbra"),
    ("Das Team nutzt Jenkins.", "Das Team nutzt Jenkins nicht mehr.", "Team"),
]


@pytest.mark.parametrize(("old", "new", "about"), _LISTS)
def test_what_may_be_a_list_needs_a_person(old, new, about):
    assert not leaves_no_doubt(new, old, [about])


@pytest.mark.parametrize(("old", "new", "about"), _UPDATES)
def test_a_clear_update_does_not(old, new, about):
    assert leaves_no_doubt(new, old, [about])


async def test_a_plainly_stated_attribute_needs_no_model_to_be_recognised(monkeypatch):
    async def refuse(prompt):
        raise AssertionError("asked the model")

    monkeypatch.setattr(supersession, "_llm_json", refuse)
    for _, new, _ in _UPDATES[:5]:
        assert await supersession._is_state_update(new), new


class _Pairs:
    """``<Name> <verb> … <Name>.``: one relation per sentence, quoting it."""

    async def extract(self, text, context=None):
        nodes, edges = {}, []
        for match in re.finditer(r"([A-Z]\w+) (supports|speaks) ([A-Z]\w+)\.", text):
            who, verb, what = match.groups()
            for label in (who, what):
                nodes[label] = Node(id=label.lower(), label=label, type="CONCEPT", properties={})
            edges.append(Edge(source_id=who.lower(), target_id=what.lower(), relation=verb.upper(), properties={"source_text": match.group(0)}))
        return GraphPayload(nodes=list(nodes.values()), edges=edges)


@pytest.fixture
async def direct(reviewed, monkeypatch):
    """Reviews are off: everyone who may write, writes."""
    await reviewed.call("PUT", f"/reviews/mode?agent_id={reviewed.kb['id']}", "steward", mode="off")
    return reviewed


async def test_a_wrong_judge_cannot_hide_a_true_fact(direct, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _Pairs())
    for text in ("Tarnok supports English.", "Tarnok supports Polish."):
        await direct.ingest(text, who="editor", expect=200)
    await _settle(direct.world)
    found = "\n".join(await direct.recall("What does Tarnok support?"))
    assert "Tarnok supports English." in found and "Tarnok supports Polish." in found
    (waiting,) = await direct.open()
    assert waiting["statements"] == ["Tarnok supports Polish."] and waiting["against"] == ["Tarnok supports English."]
    # Whoever wrote it could have replaced the old one, so they may also say what they meant.
    await direct.decide(waiting["id"], "keep-both", who="editor")
    assert await direct.open() == []


async def test_where_everyone_waits_the_author_does_not_settle_it_alone(direct, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _Pairs())
    for text in ("Tarnok supports English.", "Tarnok supports Polish."):
        await direct.ingest(text, who="editor", expect=200)
    (waiting,) = await direct.open()
    await direct.call("PUT", f"/reviews/mode?agent_id={direct.kb['id']}", "steward", mode="everyone")
    await direct.decide(waiting["id"], "accept", who="editor", expect=403)
    await direct.decide(waiting["id"], "accept", who="steward")


async def test_an_automatic_replacement_can_be_taken_back(direct):
    await direct.ingest(OLD, who="editor", expect=200)
    before = await direct.snapshot()
    await direct.ingest(NEW, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {OLD: True, NEW: False}
    assert await direct.open() == []
    (done,) = await direct.open(status="automatic")
    assert done["statements"] == [NEW] and done["against"] == [OLD] and done["decided_by"] is None

    view = await direct.decide(done["id"], "revert")
    assert view["status"] == "open" and view["result"]["restored"] == [OLD]
    assert await _facts(direct.world, direct.kb) == {OLD: False, NEW: False}
    after = await direct.snapshot()
    assert [item for item in before if "disputed" not in item and item not in after] == [
        item for item in before if '"relation": "CEO_OF"' in item  # the old relation is marked as disputed again
    ]
    # From here on it is a normal dispute.
    await direct.decide(done["id"], "reject")
    assert await _facts(direct.world, direct.kb) == {OLD: False, NEW: True}


async def test_approving_says_what_it_may_contradict(reviewed, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _Pairs())
    await reviewed.ingest("Tarnok supports English.", who="editor", expect=200)
    view = await reviewed.decide(await reviewed.propose("Tarnok supports Polish."), "accept")
    (waiting,) = await reviewed.open()
    assert view["result"]["replaced"] == [] and view["result"]["disputes"] == [waiting["id"]]


async def test_taking_back_a_chain_of_replacements(direct):
    third = "Olaf Berg is the CEO of Zephyr."
    for text in (OLD, NEW, third):
        await direct.ingest(text, who="editor", expect=200)
    by_new = {item["statements"][0] if item["statements"] else None: item["id"] for item in await direct.open(status="automatic")}
    first = next(item for item in await direct.open(status="automatic") if OLD in item["against"])
    # The first one has been replaced itself, so the oldest stays out until that is taken back too.
    view = await direct.decide(first["id"], "revert")
    assert await _facts(direct.world, direct.kb) == {OLD: True, NEW: True, third: False}, view
    await direct.decide(by_new[third], "revert")
    assert await _facts(direct.world, direct.kb) == {OLD: False, NEW: False, third: False}


async def test_deleting_a_fact_leaves_the_record_without_its_text(direct):
    for text in (OLD, NEW):
        await direct.ingest(text, who="editor", expect=200)
    fact = (await _rows(direct.world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT', superseded: true}) RETURN f.id AS id", kb=direct.kb["id"]))[0]["id"]
    assert (await direct.call("DELETE", f"/node/{fact}", agent_id=direct.kb["id"])).status_code == 200
    proposals = str(await _rows(direct.world, "MATCH (p:Proposal {agent_id: $kb}) RETURN properties(p) AS p", kb=direct.kb["id"]))
    assert "Idris" not in proposals and "automatic" in proposals
