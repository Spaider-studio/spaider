# ruff: noqa: E501, F811
"""What SpAIder may replace on its own, and how a person takes that back.

The judge here calls everything outdated, like a small model on a bad day. Only
the wording rules stand between it and the memory.
"""
from __future__ import annotations

import random
import re

import pytest

from app.api.v1 import ingest as ingest_module
from app.models.schemas import Edge, GraphPayload, Node
from app.services import supersession
from app.services.entity_resolver import EntityResolver
from app.services.graph_service import get_graph_service
from app.services.ingest_pipeline import IngestPipeline
from app.services.sleep_service import SleepOrchestrator
from tests.core.test_retired_facts import NEW, OLD, _facts, _recall, _rows, _settle, judge  # noqa: F401
from tests.core.test_reviews import reviewed  # noqa: F401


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


@pytest.mark.parametrize("text", [
    "The interim CEO of Zephyr was Idris Kane.", "Maybe Idris Kane is the CEO of Zephyr.", "The CEO of Zephyr was Idris Kane.",
])
async def test_what_the_model_leaves_out_of_its_quote_still_counts(direct, monkeypatch, text):
    class Shortens:
        async def extract(self, text, context=None):
            who = "Idris Kane" if "Idris" in text else "Priya Nair"
            nodes = [Node(id=label.lower(), label=label, type="CONCEPT", properties={}) for label in (who, "Zephyr")]
            return GraphPayload(nodes=nodes, edges=[Edge(source_id=who.lower(), target_id="zephyr", relation="CEO_OF", properties={"source_text": f"{who} is the CEO of Zephyr."})])

    monkeypatch.setattr(ingest_module, "_compressor", Shortens())
    for one in (NEW, text):
        await direct.ingest(one, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {NEW: False, text: False}
    # An interim one is another post, and nothing says that the first has changed.
    assert [waiting["against"] for waiting in await direct.open()] == ([] if "interim" in text else [[NEW]])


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


# ── Facts without a relation ──────────────────────────────────────────────

FALCON = "The owner of the billing service is Team Falcon."
HERON = "The owner of the billing service is Team Heron."
ACTIVE = "The status of Project Umbra is active."
CANCELLED = "The status of Project Umbra is cancelled."


class _NamesOnly:
    """What a real model returns for such sentences: the things they name, and no relation between them.

    ``related`` holds the sentences for which it does find one.
    """

    def __init__(self, *related):
        self.related = related

    async def extract(self, text, context=None):
        names = re.findall(r"billing service|Project Umbra|Team \w+|Tarnok|English|Polish|Oslo|Priya Nair|Zephyr", text)
        nodes = [Node(id=name.lower().replace(" ", "-"), label=name, type="CONCEPT", properties={}) for name in dict.fromkeys(names)]
        edges = [
            Edge(source_id=nodes[0].id, target_id=nodes[1].id, relation="OWNED_BY", properties={"source_text": text})
        ] if text in self.related else []
        return GraphPayload(nodes=nodes, edges=edges)


@pytest.mark.parametrize(("old", "new"), [(FALCON, HERON), (ACTIVE, CANCELLED)])
async def test_an_update_is_found_without_a_relation(direct, monkeypatch, old, new):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly())
    await direct.ingest(old, who="editor", expect=200)
    before = await direct.snapshot()
    await direct.ingest(new, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {old: True, new: False}
    await _settle(direct.world)
    assert old not in (found := await direct.recall(new)) and new in found
    (done,) = await direct.open(status="automatic")
    assert done["statements"] == [new] and done["against"] == [old]

    assert (await direct.decide(done["id"], "revert"))["result"]["restored"] == [old]
    assert await _facts(direct.world, direct.kb) == {old: False, new: False}
    changed = [item for item in before if item not in await direct.snapshot()]
    assert len(changed) == 1 and '"FACT"' in changed[0] and old in changed[0]  # only marked as disputed
    (waiting,) = await direct.open()
    assert waiting["statements"] == [new] and waiting["against"] == [old]
    await direct.decide(waiting["id"], "reject")
    assert await _facts(direct.world, direct.kb) == {old: False, new: True}


@pytest.mark.parametrize("related", [FALCON, HERON])
async def test_it_does_not_matter_which_of_the_two_has_a_relation(direct, monkeypatch, related):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly(related))
    for text in (FALCON, HERON):
        await direct.ingest(text, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {FALCON: True, HERON: False}
    (done,) = await direct.open(status="automatic")
    assert done["statements"] == [HERON] and done["against"] == [FALCON]


async def test_a_fact_with_a_relation_is_shown_to_the_judge_once(direct, judge, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly(FALCON))
    for text in (FALCON, HERON):
        await direct.ingest(text, who="editor", expect=200)
    (shown,) = [prompt for prompt in judge.prompts if "EXISTING statements:" in prompt]
    assert shown.count(FALCON) == 1


@pytest.mark.parametrize(("answer", "left"), [
    ("accept", {FALCON: True, HERON: False}), ("reject", {FALCON: False, HERON: True}),
    ("keep-both", {FALCON: False, HERON: False}),
])
async def test_without_edit_rights_it_becomes_a_dispute(direct, monkeypatch, answer, left):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly())
    await direct.ingest(FALCON, who="editor", expect=200)
    await direct.ingest(HERON, expect=200)
    assert await _facts(direct.world, direct.kb) == {FALCON: False, HERON: False}
    (waiting,) = await direct.open()
    assert waiting["statements"] == [HERON] and waiting["against"] == [FALCON]
    await direct.decide(waiting["id"], answer)
    assert await _facts(direct.world, direct.kb) == left and await direct.open() == []
    await direct.decide(waiting["id"], "revert")
    assert await _facts(direct.world, direct.kb) == {FALCON: False, HERON: False}


async def test_approving_names_a_dispute_without_a_relation(reviewed, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly())
    await reviewed.ingest("Tarnok supports English.", who="editor", expect=200)
    view = await reviewed.decide(await reviewed.propose("Tarnok supports Polish."), "accept")
    (waiting,) = await reviewed.open()
    assert view["result"]["disputes"] == [waiting["id"]] and waiting["against"] == ["Tarnok supports English."]


async def test_undoing_an_approval_brings_back_what_it_replaced(reviewed, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly())
    await reviewed.ingest(FALCON, who="editor", expect=200)
    view = await reviewed.decide(proposal := await reviewed.propose(HERON), "accept")
    assert view["result"]["replaced"] == [FALCON] and view["result"]["disputes"] == []
    assert await _facts(reviewed.world, reviewed.kb) == {FALCON: True, HERON: False}
    await reviewed.decide(proposal, "revert")
    assert await _facts(reviewed.world, reviewed.kb) == {FALCON: False}


async def test_a_dispute_closes_when_one_side_is_gone(direct, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly())
    await direct.ingest(FALCON, who="editor", expect=200)
    await direct.ingest(HERON, expect=200)
    await _rows(direct.world, "MATCH (f:SpaiderNode {description: $text}) SET f.superseded = true", text=FALCON)
    assert await direct.open() == []


async def test_a_longer_text_is_not_hidden_for_one_sentence(direct, judge, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly())
    text = f"{FALCON} It was written in Oslo."
    await direct.ingest(text, who="editor", expect=200)
    await direct.ingest(HERON, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {text: False, HERON: False}
    assert not [prompt for prompt in judge.prompts if "EXISTING statements:" in prompt]


async def test_what_the_author_may_not_read_stays_out_of_the_comparison(direct, judge, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly())
    await direct.ingest(FALCON, who="editor", expect=200)
    await _rows(direct.world, "MATCH (f:SpaiderNode {type: 'FACT'}) SET f.clearance_level = 4")
    await direct.ingest(HERON, expect=200)
    assert not [prompt for prompt in judge.prompts if FALCON in prompt]


@pytest.mark.parametrize("related", [False, True])
async def test_the_outdated_one_is_found_among_many(direct, judge, monkeypatch, related):
    """The judge sees ten at most, so the ones most like the new sentence come first."""
    others = [f"The billing service met Team {name} in Oslo." for name in "ABCDEFGHIJKLMNO"]
    monkeypatch.setattr(ingest_module, "_compressor", _NamesOnly(*([FALCON, HERON, *others] if related else [])))

    async def only_owners(prompt):
        return '{"superseded_ids": %s}' % str(re.findall(r"- id=([^:\s]+): The owner", prompt)).replace("'", '"')

    monkeypatch.setattr(supersession, "_llm_json", only_owners)
    for text in (FALCON, *others, HERON):
        await direct.ingest(text, who="editor", expect=200)
    facts = await _facts(direct.world, direct.kb)
    assert facts.pop(FALCON) is True and not any(facts.values())


async def test_the_sleep_cycle_finds_it_as_well(direct, judge, monkeypatch):
    names = _NamesOnly()
    monkeypatch.setattr(ingest_module, "_compressor", names)
    monkeypatch.setattr(supersession.settings, "default_supersession", False)
    await direct.call("POST", f"/agents/{direct.kb['id']}/supersession", supersede=False)
    long = f"{FALCON} It was written in Oslo."
    for text in (FALCON, HERON, long, NEW):
        names.related = (NEW,)
        await direct.ingest(text, who="editor", expect=200)
    # As 0.5 wrote them.
    await _rows(direct.world, "MATCH (n:SpaiderNode) REMOVE n.episode_id, n.author_id")
    await _rows(direct.world, "MATCH ()-[r:RELATION]->() REMOVE r.episode_ids, r.author_id")
    await direct.call("POST", f"/agents/{direct.kb['id']}/supersession", supersede=True)
    graph = get_graph_service()
    sleep = SleepOrchestrator(graph, pipeline=IngestPipeline(graph, names, None))
    report = await sleep.run(direct.kb["id"], passes=("contradictions",))
    assert await _facts(direct.world, direct.kb) == {FALCON: True, HERON: False, long: False, NEW: False}
    assert report["passes"]["contradictions"]["checked"] == 4, report
    report = await sleep.run(direct.kb["id"], passes=("contradictions",))
    assert report["passes"]["contradictions"]["checked"] == 0, report


# ── Things the model leaves out ───────────────────────────────────────────

FALKE = "Der Eigentümer des Lagersystems ist Team Falke."
REIHER = "Der Eigentümer des Lagersystems ist Team Reiher."
OPEN = "The status of ticket Orla-12 is open."
CLOSED = "The status of ticket Orla-12 is closed."
MOVED = "Vexa moved its headquarters to Oslo."


class _AsGpt4oMini:
    """What gpt-4o-mini returned for these sentences: the teams without the service, and once nothing at all."""

    async def extract(self, text, context=None):
        names = [] if text == CLOSED else re.findall(r"Team \w+|Orla-\d+|Vexa|Rome|Oslo", text)
        return GraphPayload(nodes=[Node(id=name.lower().replace(" ", "-"), label=name, type="CONCEPT", properties={}) for name in names], edges=[])


@pytest.fixture
def as_gpt4o_mini(monkeypatch):
    """With the real matching of names, and a vector of its own for every text."""
    class Embeddings:
        async def embed_batch(self, texts):
            return [[dice.gauss(0, 1) for _ in range(supersession.settings.embedding_dimensions)] for dice in map(random.Random, texts)]

    monkeypatch.setattr(ingest_module, "_compressor", _AsGpt4oMini())
    monkeypatch.setattr(ingest_module, "_resolver", EntityResolver(embedding_service=Embeddings()))


async def _entities(kb, text):
    rows = await _rows(kb.world, "MATCH (:SpaiderNode {agent_id: $kb, description: $text})-[:RELATION {relation: 'MENTIONS'}]->(e) RETURN e.label AS label", kb=kb.kb["id"], text=text)
    return {row["label"] for row in rows}


@pytest.mark.parametrize(("old", "new", "about"), [
    (FALCON, HERON, "billing service"), (FALKE, REIHER, "Lagersystems"), (OPEN, CLOSED, "Orla-12"),
    ("Vexa is headquartered in Rome.", MOVED, "Vexa"),
    (FALCON, "Team Heron replaced Team Falcon as owner of the billing service.", "billing service"),
])
async def test_an_update_is_found_although_the_model_left_the_thing_out(direct, monkeypatch, as_gpt4o_mini, old, new, about):
    for text in (old, new):
        await direct.ingest(text, who="editor", expect=200)
        assert about in await _entities(direct, text)
    assert await _facts(direct.world, direct.kb) == {old: True, new: False}
    (done,) = await direct.open(status="automatic")
    assert (await direct.decide(done["id"], "revert"))["result"]["restored"] == [old]
    (waiting,) = await direct.open()
    await direct.decide(waiting["id"], "accept")
    assert await _facts(direct.world, direct.kb) == {old: True, new: False}
    assert len(await _rows(direct.world, "MATCH (n:SpaiderNode {agent_id: $kb, label: $about}) RETURN n.id", kb=direct.kb["id"], about=about)) == 1


async def test_a_fact_written_before_things_were_added_is_found_by_its_wording(direct, as_gpt4o_mini):
    await direct.ingest(FALCON, who="editor", expect=200)
    await _rows(direct.world, "MATCH (n:SpaiderNode {agent_id: $kb, label: 'billing service'}) DETACH DELETE n", kb=direct.kb["id"])
    assert await _entities(direct, FALCON) == {"Team Falcon"}
    await direct.ingest(HERON, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {FALCON: True, HERON: False}
    (done,) = await direct.open(status="automatic")
    await direct.decide(done["id"], "revert")
    assert await _facts(direct.world, direct.kb) == {FALCON: False, HERON: False}


async def test_the_wording_does_not_reach_what_the_author_may_not_read(direct, judge, as_gpt4o_mini):
    await direct.ingest(FALCON, who="editor", expect=200)
    await _rows(direct.world, "MATCH (n:SpaiderNode {agent_id: $kb, label: 'billing service'}) DETACH DELETE n", kb=direct.kb["id"])
    await _rows(direct.world, "MATCH (f:SpaiderNode {type: 'FACT'}) SET f.clearance_level = 4")
    await direct.ingest(HERON, expect=200)
    assert not [prompt for prompt in judge.prompts if FALCON in prompt]


@pytest.mark.parametrize(("one", "other"), [
    ("The owner of the search index is Team Kestrel.", "The owner of the search index 2 is Team Marten."),
    (OPEN, "The status of ticket Orla-13 is now closed."),
    ("The version of the billing service is 2.0 in production.", "The version of the billing service is 2.1 in staging."),
    (FALCON, "The owner of the billing service is on vacation."),
])
async def test_two_things_with_similar_names_both_stay(direct, as_gpt4o_mini, one, other):
    for text in (one, other):
        await direct.ingest(text, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {one: False, other: False}


async def test_nothing_is_added_to_a_longer_text_or_beside_what_the_model_found(direct, as_gpt4o_mini):
    long = f"{FALCON} Team Marten helps out."
    for text in (long, OPEN, "The owner of the billing service might be Team Heron."):
        await direct.ingest(text, who="editor", expect=200)
    assert await _entities(direct, long) == {"Team Falcon", "Team Marten"}
    assert await _entities(direct, OPEN) == {"Orla-12"}
    assert await _entities(direct, "The owner of the billing service might be Team Heron.") == {"Team Heron"}


async def test_a_similar_name_is_not_the_same_thing(direct, as_gpt4o_mini):
    for name in ("search index", "search index 2", "Search Index"):
        await direct.ingest(f"The owner of the {name} is Team Marten.", who="editor", expect=200)
    rows = await _rows(direct.world, "MATCH (n:SpaiderNode {agent_id: $kb}) WHERE toLower(n.label) STARTS WITH 'search' RETURN n.label AS label ORDER BY label", kb=direct.kb["id"])
    assert [row["label"] for row in rows] == ["search index", "search index 2"]


async def test_an_old_fact_without_any_entity_is_compared_once_written_again(direct, as_gpt4o_mini):
    await direct.ingest(FALCON, who="editor", expect=200)
    await _rows(direct.world, "MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.type <> 'FACT' DETACH DELETE n", kb=direct.kb["id"])
    await direct.ingest(FALCON, who="editor", expect=200)
    await direct.ingest(HERON, who="editor", expect=200)
    rows = await _rows(direct.world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) RETURN f.description AS text, coalesce(f.superseded, false) AS gone", kb=direct.kb["id"])
    assert {(row["text"], row["gone"]) for row in rows} == {(FALCON, True), (HERON, False)}


# ── Several relations from one sentence ───────────────────────────────────

ROTH = "The CEO of Zephyr is Ana Roth."
BECK = "Tom Beck replaced Ana Roth as CEO of Zephyr."


class _TwoRelations:
    """Real models split such a sentence, and quote all of it, a part of it, or put it in their own words."""

    def __init__(self, *quotes):
        self.quotes = quotes

    async def extract(self, text, context=None):
        if text != BECK:
            nodes = [Node(id="ana", label="Ana Roth", type="PERSON", properties={}), Node(id="zephyr", label="Zephyr", type="ORGANIZATION", properties={})]
            return GraphPayload(nodes=nodes, edges=[Edge(source_id="ana", target_id="zephyr", relation="CEO_OF", properties={"source_text": text})])
        nodes = [Node(id=label.split()[0].lower(), label=label, type="CONCEPT", properties={}) for label in ("Tom Beck", "Ana Roth", "Zephyr")]
        ends = (("tom", "ana", "REPLACED"), ("tom", "zephyr", "CEO_OF"))
        return GraphPayload(nodes=nodes, edges=[
            Edge(source_id=a, target_id=b, relation=relation, properties={"source_text": quote}) for (a, b, relation), quote in zip(ends, self.quotes)
        ])


_QUOTES = [(BECK, BECK), ("Tom Beck replaced Ana Roth", "Tom Beck became CEO"), ("Tom Beck replaced Ana Roth", "Tom Beck is the CEO of Zephyr")]


@pytest.mark.parametrize("quotes", _QUOTES)
async def test_one_sentence_replaces_a_fact_once(direct, monkeypatch, quotes):
    monkeypatch.setattr(ingest_module, "_compressor", _TwoRelations(*quotes))
    for text in (ROTH, BECK):
        await direct.ingest(text, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {ROTH: True, BECK: False}
    (done,) = await direct.open(status="automatic")
    assert done["statements"] == [BECK] and done["against"] == [ROTH]
    assert (await direct.decide(done["id"], "revert"))["result"]["restored"] == [ROTH]
    assert await _facts(direct.world, direct.kb) == {ROTH: False, BECK: False}
    assert await direct.open(status="automatic") == []


@pytest.mark.parametrize("quotes", _QUOTES)
async def test_one_sentence_is_disputed_once_and_goes_as_a_whole(direct, monkeypatch, quotes):
    monkeypatch.setattr(ingest_module, "_compressor", _TwoRelations(*quotes))
    await direct.ingest(ROTH, who="editor", expect=200)
    await direct.ingest(BECK, who="contributor", expect=200)
    (waiting,) = await direct.open()
    await direct.decide(waiting["id"], "reject")
    assert await _facts(direct.world, direct.kb) == {ROTH: False, BECK: True}
    assert await direct.open() == []
    left = await _rows(direct.world, "MATCH (:SpaiderNode {id: 'tom'})-[r:RELATION {agent_id: $kb}]->() WHERE NOT coalesce(r.superseded, false) RETURN r.relation AS relation", kb=direct.kb["id"])
    assert left == [], "a part of the rejected sentence is still current"
    await direct.decide(waiting["id"], "revert")
    assert await _facts(direct.world, direct.kb) == {ROTH: False, BECK: False}


async def test_the_parts_of_an_older_sentence_go_together(direct, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _TwoRelations(*_QUOTES[1]))
    await direct.ingest(BECK, who="editor", expect=200)
    await direct.ingest(ROTH.replace("Ana Roth", "Mira Holt"), who="editor", expect=200)
    (done,) = await direct.open(status="automatic")
    assert done["against"] == [BECK]
    count = "MATCH ()-[r:RELATION {agent_id: $kb}]->() WHERE r.relation <> 'MENTIONS' AND r.superseded RETURN r.id AS id"
    assert len(await _rows(direct.world, count, kb=direct.kb["id"])) == 2
    await direct.decide(done["id"], "revert")
    assert await _rows(direct.world, count, kb=direct.kb["id"]) == []


@pytest.mark.parametrize("ids", ["123", "321"])
async def test_a_sentence_written_again_is_a_new_statement(direct, monkeypatch, ids):
    """Both times it is the same episode, and which relation stands for it must not be left to chance."""
    class Numbered(_TwoRelations):
        numbers = iter(ids)

        async def extract(self, text, context=None):
            payload = await super().extract(text, context)
            for edge in payload.edges:
                edge.id = f"{next(self.numbers)}-{direct.kb['id']}"
            return payload

    monkeypatch.setattr(ingest_module, "_compressor", Numbered(BECK, BECK))
    holt = ROTH.replace("Ana Roth", "Mira Holt")
    for text in (ROTH, holt, ROTH):
        await direct.ingest(text, who="editor", expect=200)
    rows = await _rows(direct.world, "MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) WHERE NOT coalesce(f.superseded, false) RETURN f.description AS text", kb=direct.kb["id"])
    assert [row["text"] for row in rows] == [ROTH]


async def test_the_sleep_cycle_opens_one_dispute_for_one_sentence(direct, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _TwoRelations(*_QUOTES[1]))
    monkeypatch.setattr(supersession.settings, "default_supersession", False)
    await direct.call("POST", f"/agents/{direct.kb['id']}/supersession", supersede=False)
    await direct.ingest(ROTH, who="editor", expect=200)
    await direct.ingest(BECK, who="contributor", expect=200)
    await direct.call("POST", f"/agents/{direct.kb['id']}/supersession", supersede=True)
    sleep = SleepOrchestrator(get_graph_service(), pipeline=IngestPipeline(get_graph_service(), None, None))
    await sleep.run(direct.kb["id"], passes=("contradictions",))
    (waiting,) = await direct.open()
    assert waiting["statements"] == [BECK] and waiting["against"] == [ROTH]


# ── About anything ────────────────────────────────────────────────────────

HEROKU = "We deploy the shop with Heroku."
FLY = "We deploy the shop with Fly.io instead of Heroku."


class _Splits:
    """A model that cuts every sentence into several relations, each with a quote of a part."""

    async def extract(self, text, context=None):
        names = list(dict.fromkeys(re.findall(r"shop|Heroku|Fly\.io|office|Bonn|Berlin|Teams|Slack|alerts", text)))
        nodes = [Node(id=name.lower(), label=name, type="CONCEPT", properties={}) for name in names]
        return GraphPayload(nodes=nodes, edges=[
            Edge(source_id=nodes[0].id, target_id=node.id, relation="USES", properties={"source_text": f"{names[0]} {node.label}"})
            for node in nodes[1:]
        ])


@pytest.mark.parametrize(("old", "new"), [
    (HEROKU, FLY), ("The office is in Bonn.", "The office moved from Bonn to Berlin."),
])
async def test_a_change_told_as_something_that_happened_replaces_the_old_fact(direct, judge, monkeypatch, old, new):
    """gpt-4o-mini took these for events, so the old fact stayed and nobody was asked."""
    monkeypatch.setattr(ingest_module, "_compressor", _Splits())
    for text in (old, new):
        await direct.ingest(text, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {old: True, new: False}
    (done,) = await direct.open(status="automatic")
    assert done["statements"] == [new] and done["against"] == [old]
    # One sentence is one question to the model, however many relations were cut from it.
    assert len([prompt for prompt in judge.prompts if "EXISTING statements:" in prompt]) == 1
    assert (await direct.decide(done["id"], "revert"))["result"]["restored"] == [old]


async def test_whatever_the_wording_does_not_settle_is_asked(direct, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _Splits())
    special = "In staging we deploy the shop with Fly.io instead of Heroku."
    for text in (HEROKU, special):
        await direct.ingest(text, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {HEROKU: False, special: False}
    (waiting,) = await direct.open()
    assert waiting["statements"] == [special] and waiting["against"] == [HEROKU]


async def test_other_things_said_in_the_same_sentence_do_not_go_with_it(direct, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _Splits())
    both = "The shop runs on Heroku, and alerts go to Slack."
    for text in (both, "The shop no longer runs on Heroku."):
        await direct.ingest(text, who="editor", expect=200)
    assert (await _facts(direct.world, direct.kb))[both] is False


# ── Without any entity ────────────────────────────────────────────────────

CLOSES = "The canteen closes at 2 pm."
LATER = "The canteen now closes at 3 pm."


class _FindsNothing:
    """gpt-4o-mini returns nothing at all for many plain sentences."""

    async def extract(self, text, context=None):
        return GraphPayload(nodes=[], edges=[])


@pytest.fixture
def nothing_found(monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _FindsNothing())


async def test_a_fact_in_which_nothing_was_recognised_is_replaced(direct, nothing_found):
    await direct.ingest(CLOSES, who="editor", expect=200)
    before = await direct.snapshot()
    await direct.ingest(LATER, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {CLOSES: True, LATER: False}
    assert await direct.recall("When does the canteen close?") == [LATER]
    (done,) = await direct.open(status="automatic")
    assert done["statements"] == [LATER] and done["against"] == [CLOSES]

    assert (await direct.decide(done["id"], "revert"))["result"]["restored"] == [CLOSES]
    assert await _facts(direct.world, direct.kb) == {CLOSES: False, LATER: False}
    changed = [item for item in before if item not in await direct.snapshot()]
    assert len(changed) == 1 and CLOSES in changed[0]  # only marked as disputed again
    (waiting,) = await direct.open()
    assert waiting["statements"] == [LATER] and waiting["against"] == [CLOSES]
    await direct.decide(waiting["id"], "accept")
    assert await _facts(direct.world, direct.kb) == {CLOSES: True, LATER: False}


@pytest.mark.parametrize(("answer", "left"), [
    ("accept", {CLOSES: True, LATER: False}), ("reject", {CLOSES: False, LATER: True}),
    ("keep-both", {CLOSES: False, LATER: False}),
])
async def test_a_dispute_about_facts_in_which_nothing_was_recognised(direct, nothing_found, answer, left):
    await direct.ingest(CLOSES, who="editor", expect=200)
    await direct.ingest(LATER, expect=200)  # an agent, who may not edit
    (waiting,) = await direct.open()
    assert waiting["statements"] == [LATER] and waiting["against"] == [CLOSES]
    await direct.decide(waiting["id"], answer)
    assert await _facts(direct.world, direct.kb) == left and await direct.open() == []
    await direct.decide(waiting["id"], "revert")
    assert await _facts(direct.world, direct.kb) == {CLOSES: False, LATER: False}


async def test_a_change_that_does_not_say_so_is_asked(direct, nothing_found):
    """"Takes 5 days" after "takes 14 days" was never compared, because no word says that something changed."""
    old, new = "Shipping to Norway takes 14 days.", "Shipping to Norway takes 5 days."
    for text in (old, "The canteen is on the second floor.", new):
        await direct.ingest(text, who="editor", expect=200)
    (waiting,) = await direct.open()
    assert waiting["statements"] == [new] and waiting["against"] == [old]


async def test_a_chain_without_entities_can_be_taken_back(direct, nothing_found):
    third = "The canteen now closes at 4 pm."
    for text in (CLOSES, LATER, third):
        await direct.ingest(text, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {CLOSES: True, LATER: True, third: False}
    done = {item["statements"][0]: item["id"] for item in await direct.open(status="automatic")}
    await direct.decide(done[LATER], "revert")
    assert await _facts(direct.world, direct.kb) == {CLOSES: True, LATER: True, third: False}
    await direct.decide(done[third], "revert")
    assert await _facts(direct.world, direct.kb) == {CLOSES: False, LATER: False, third: False}


async def test_an_approval_without_entities_replaces_and_undoes(reviewed, nothing_found):
    await reviewed.ingest(CLOSES, who="editor", expect=200)
    view = await reviewed.decide(proposal := await reviewed.propose(LATER), "accept")
    assert view["result"]["replaced"] == [CLOSES]
    assert await _facts(reviewed.world, reviewed.kb) == {CLOSES: True, LATER: False}
    await reviewed.decide(proposal, "revert")
    assert await _facts(reviewed.world, reviewed.kb) == {CLOSES: False}


@pytest.mark.parametrize("related", [HEROKU, FLY])
async def test_it_does_not_matter_in_which_of_the_two_something_was_recognised(direct, monkeypatch, related):
    class OnlyOne(_Splits):
        async def extract(self, text, context=None):
            return await super().extract(text, context) if text == related else GraphPayload(nodes=[], edges=[])

    monkeypatch.setattr(ingest_module, "_compressor", OnlyOne())
    for text in (HEROKU, FLY):
        await direct.ingest(text, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {HEROKU: True, FLY: False}
    left = await _rows(direct.world, "MATCH ()-[r:RELATION {agent_id: $kb}]->() WHERE r.relation <> 'MENTIONS' AND NOT coalesce(r.superseded, false) RETURN r.properties AS p", kb=direct.kb["id"])
    # What was cut from the old sentence goes with it.
    assert len(left) == (0 if related == HEROKU else 2)
    (done,) = await direct.open(status="automatic")
    assert (await direct.decide(done["id"], "revert"))["result"]["restored"] == [HEROKU]


async def test_the_sleep_cycle_compares_facts_without_entities(direct, nothing_found, monkeypatch):
    await direct.call("POST", f"/agents/{direct.kb['id']}/supersession", supersede=False)
    await direct.ingest(CLOSES, who="editor", expect=200)
    await direct.ingest(LATER, expect=200)
    await direct.call("POST", f"/agents/{direct.kb['id']}/supersession", supersede=True)
    sleep = SleepOrchestrator(get_graph_service(), pipeline=IngestPipeline(get_graph_service(), None, None))
    await sleep.run(direct.kb["id"], passes=("contradictions",))
    # The second one came from an agent without edit rights, and that still counts.
    (waiting,) = await direct.open()
    assert waiting["statements"] == [LATER] and waiting["against"] == [CLOSES]


async def test_what_is_said_in_other_words_is_found_by_its_meaning(direct, judge, monkeypatch):
    old, new = "Invoices are due after 14 days.", "Customers now have a month to pay their bills."

    class SameMeaning:
        async def embed_batch(self, texts):
            size = supersession.settings.embedding_dimensions
            return [[1.0 if (n == 0) == (text in (old, new)) else 0.0 for n in range(size)] for text in texts]

    monkeypatch.setattr(ingest_module, "_compressor", _FindsNothing())
    monkeypatch.setattr(ingest_module, "_resolver", EntityResolver(embedding_service=SameMeaning()))
    for text in (old, "The canteen is on the second floor.", new):
        await direct.ingest(text, who="editor", expect=200)
    (waiting,) = await direct.open()
    assert waiting["statements"] == [new] and waiting["against"] == [old]


async def test_an_article_does_not_make_another_thing(direct, monkeypatch, as_gpt4o_mini):
    class Named:
        async def extract(self, text, context=None):
            name = re.match(r"(The app|App|Die App)", text)[0]
            return GraphPayload(nodes=[Node(id=name, label=name, type="PRODUCT", properties={})], edges=[])

    monkeypatch.setattr(ingest_module, "_compressor", Named())
    for text in ("The app has a dark theme.", "App crashes are reported to Dana.", "Die App hat ein Logo."):
        await direct.ingest(text, who="editor", expect=200)
    rows = await _rows(direct.world, "MATCH (n:SpaiderNode {agent_id: $kb, type: 'PRODUCT'}) RETURN n.label AS label", kb=direct.kb["id"])
    assert rows == [{"label": "The app"}]


async def test_nothing_is_asked_about_two_sentences_that_have_nothing_in_common(direct, judge, monkeypatch):
    """The model named the same things in both, and calls everything outdated that it is shown."""
    class Everywhere:
        async def extract(self, text, context=None):
            nodes = [Node(id=label.lower(), label=label, type="CONCEPT", properties={}) for label in ("Text", "Company")]
            return GraphPayload(nodes=nodes, edges=[Edge(source_id="text", target_id="company", relation="RELATED_TO", properties={"source_text": text})])

    monkeypatch.setattr(ingest_module, "_compressor", Everywhere())
    for text in (FALCON, "We deploy with Heroku.", "Mira is on vacation in May."):
        await direct.ingest(text, who="editor", expect=200)
    assert await direct.open() == [] and await direct.open(status="automatic") == []
    assert not [prompt for prompt in judge.prompts if "EXISTING statements:" in prompt]


async def test_vectors_that_do_not_fit_the_index_do_not_stop_the_comparison(direct, judge, monkeypatch):
    class AnotherSize:
        async def embed_batch(self, texts):
            return [[0.1] * 7 for _ in texts]

    monkeypatch.setattr(ingest_module, "_compressor", _FindsNothing())
    monkeypatch.setattr(ingest_module, "_resolver", EntityResolver(embedding_service=AnotherSize()))
    for text in (CLOSES, LATER):
        await direct.ingest(text, who="editor", expect=200)
    assert await _facts(direct.world, direct.kb) == {CLOSES: True, LATER: False}


async def test_the_same_statement_again_joins_the_open_question(direct, judge, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _FindsNothing())
    old, new = "Refunds are paid within 10 days.", "Refunds are paid within 5 days."
    for text in (old, old, new, new, new):
        await direct.ingest(text, who="editor", expect=200)
    (waiting,) = await direct.open()
    assert waiting["statements"] == [new] and waiting["against"] == [old]
    await direct.decide(waiting["id"], "accept")
    assert await _facts(direct.world, direct.kb) == {old: True, new: False}
    assert await direct.open() == []
    # And the other way round: none of the copies stays.
    await direct.decide(waiting["id"], "revert")
    (again,) = await direct.open()
    await direct.decide(again["id"], "reject")
    assert await _facts(direct.world, direct.kb) == {old: False, new: True}


async def test_a_sentence_quoted_in_pieces_is_one_question(direct, judge, monkeypatch):
    class Pieces:
        async def extract(self, text, context=None):
            quotes = [text, text.split(", ")[0]]
            nodes = [Node(id=label.lower(), label=label, type="CONCEPT", properties={}) for label in ("Atlas", "Fly", "Heroku")]
            return GraphPayload(nodes=nodes, edges=[
                Edge(source_id="atlas", target_id=other, relation=f"PART_{number}", properties={"source_text": quote})
                for number, (quote, other) in enumerate(zip(quotes, ("fly", "heroku")))
            ])

    monkeypatch.setattr(ingest_module, "_compressor", Pieces())
    await direct.ingest("The Atlas backend is hosted on Heroku, as agreed.", who="editor", expect=200)
    await direct.ingest("The Atlas backend is hosted on Fly, as agreed.", who="editor", expect=200)
    (waiting,) = await direct.open()
    assert len(waiting["statements"]) <= 2 and "Fly" in waiting["statements"][0]


async def test_supersede_goes_with_the_reviews_until_somebody_chooses(auth_world):
    headers = auth_world.headers(auth_world.owner_key)

    async def on(kb):
        return (await auth_world.client.get(f"/api/v1/agents/{kb}/supersession", headers=headers)).json()["data"]["supersede"]

    async def reviews(kb, mode):
        answer = await auth_world.client.put(f"/api/v1/reviews/mode?agent_id={kb}", json={"mode": mode}, headers=headers)
        assert answer.json()["supersede"] is await on(kb)
        return answer.json()["supersede"]

    kb = (await auth_world.create_kb())["id"]
    assert not await on(kb)
    assert await reviews(kb, "contributors") and await reviews(kb, "everyone") and not await reviews(kb, "off")
    # Chosen by a person, it stays, whatever happens to the reviews.
    for chosen in (False, True):
        await auth_world.client.post(f"/api/v1/agents/{kb}/supersession", json={"supersede": chosen}, headers=headers)
        assert await reviews(kb, "contributors") is chosen and await reviews(kb, "off") is chosen
    # One from before 0.7 keeps what it had.
    older = (await auth_world.create_kb())["id"]
    await _rows(auth_world, "MATCH (a:SystemAgent {agent_id: $kb}) REMOVE a.supersede_with_reviews RETURN a.agent_id AS id", kb=older)
    assert not await reviews(older, "contributors")


async def test_a_relation_without_a_quote_is_compared_by_its_sentence_or_not_at_all(direct, judge, monkeypatch):
    class QuotesNothing:
        async def extract(self, text, context=None):
            who = "Tom" if "Tom" in text else "Lea"
            nodes = [Node(id=label.lower(), label=label, type="CONCEPT", properties={}) for label in (who, "Vexa", "Bonn")]
            return GraphPayload(nodes=nodes, edges=[
                Edge(source_id=who.lower(), target_id="vexa", relation="WORKS_AT", properties={}),
                Edge(source_id="vexa", target_id="bonn", relation="LOCATED_IN", properties={}),
            ])

    monkeypatch.setattr(ingest_module, "_compressor", QuotesNothing())
    # Two sentences, so nobody knows which of them a relation came from.
    for text in ("Tom works at Vexa in Bonn. He likes it there.", "Lea works at Vexa in Bonn. She moved there in May."):
        await direct.ingest(text, who="editor", expect=200)
    assert await direct.open() == [] and judge.prompts == []
    for text in ("The demo at Vexa takes 20 minutes, says Tom.", "The demo at Vexa takes 45 minutes, says Tom."):
        await direct.ingest(text, who="editor", expect=200)
    (waiting,) = await direct.open()
    assert "45 minutes" in waiting["statements"][0] and "20 minutes" in waiting["against"][0]
