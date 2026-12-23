# ruff: noqa: E501, F811
"""Facts that 0.5 replaced: the relation was marked, and other copies were still told."""
from __future__ import annotations

import argparse
import logging

import pytest

from app.main import report_unfinished_replacements
from app.scripts import retire_superseded as script
from tests.core.test_retired_facts import NEW, OLD, _facts, _ingest, _recall, _rows, _settle, judge  # noqa: F401
from tests.core.test_reviews import reviewed  # noqa: F401

LUNCH = "Lena Ortiz is the CEO of Borealis. Lunch is at noon."
LATER = "Omar Haddad is the CEO of Borealis."

# Exactly what 0.5.2 did when a relation was replaced.
_MARK_0_5 = """
MATCH (:SpaiderNode {id: $old})-[r:RELATION {relation: 'CEO_OF', agent_id: $kb}]->(), (:SpaiderNode {id: $new})-[by:RELATION {relation: 'CEO_OF', agent_id: $kb}]->()
SET r.superseded = true, r.superseded_by = by.id, r.valid_to = '2026-06-01T00:00:00+00:00', r.expired_at = '2026-06-01T00:00:00+00:00'
WITH by MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) WHERE f.description CONTAINS $text
SET f.superseded = true, f.superseded_by = by.id, f.superseded_at = '2026-06-01T00:00:00+00:00'
"""


@pytest.fixture
async def upgraded(reviewed, monkeypatch):
    """A 0.5.2 database: nothing knows its episode, and two facts were replaced."""
    from app.services import supersession

    monkeypatch.setattr(supersession.settings, "default_supersession", False)
    kb = {**reviewed.kb, "api_key": reviewed.keys["kb"]}
    await reviewed.call("PUT", f"/reviews/mode?agent_id={kb['id']}", "steward", mode="off")
    await reviewed.call("POST", f"/agents/{kb['id']}/supersession", supersede=False)
    for text in (OLD, LUNCH, NEW, LATER):
        await _ingest(reviewed.world, kb, text)
    await _rows(reviewed.world, "MATCH (n:SpaiderNode {agent_id: $kb}) REMOVE n.description_from, n.source_text_from, n.properties_from, n.episode_id, n.author_id", kb=kb["id"])
    await _rows(reviewed.world, "MATCH ()-[r:RELATION {agent_id: $kb}]->() REMOVE r.episode_ids, r.author_id", kb=kb["id"])
    await _rows(reviewed.world, _MARK_0_5, kb=kb["id"], old="idris-kane", new="priya-nair", text=OLD)
    await _rows(reviewed.world, _MARK_0_5, kb=kb["id"], old="lena-ortiz", new="omar-haddad", text="Lena Ortiz is the CEO of Borealis.")
    await _settle(reviewed.world)
    return reviewed


async def _hits(upgraded):
    await _settle(upgraded.world)
    return "\n".join(await _recall(upgraded.world, {**upgraded.kb, "api_key": upgraded.keys["kb"]}, "CEO of Zephyr and Borealis, lunch at noon"))


async def test_listing_changes_nothing(upgraded, capsys, caplog):
    assert "Idris Kane is the CEO" in await _hits(upgraded)  # 0.5 left the episode
    before = await upgraded.snapshot()
    assert await script.run(upgraded.world.driver, None, restored=[], applying=False) == 0
    output = capsys.readouterr().out
    assert f"was: {OLD}" in output and f"now: {NEW}" in output and "still told by" in output and "Nothing was changed" in output
    assert await upgraded.snapshot() == before
    await report_unfinished_replacements(upgraded.world.driver)
    assert "2 fact(s) were replaced before 0.6" in caplog.text and "Idris" not in caplog.text


async def test_applying_withholds_them_everywhere_and_can_be_undone(upgraded, capsys):
    assert await script.run(upgraded.world.driver, None, restored=[], applying=True) == 0
    hits = await _hits(upgraded)
    assert "Idris" not in hits and "Lena" not in hits
    assert "Priya Nair is the CEO" in hits and "Lunch is at noon." in hits  # 0.5 had hidden the whole text
    edges = await _rows(upgraded.world, "MATCH ()-[r:RELATION {agent_id: $kb, relation: 'CEO_OF', superseded: true}]->() RETURN DISTINCT r.expired_at AS at", kb=upgraded.kb["id"])
    assert edges == [{"at": "2026-06-01T00:00:00+00:00"}]

    capsys.readouterr()
    await script.run(upgraded.world.driver, None, restored=[], applying=True)
    assert "Nothing to do" in capsys.readouterr().out

    done = await upgraded.open(status="automatic")
    assert {tuple(item["against"]) for item in done} == {(OLD,), ("Lena Ortiz is the CEO of Borealis.",)}
    await upgraded.decide(next(item["id"] for item in done if item["against"] == [OLD]), "revert")
    assert (await _facts(upgraded.world, upgraded.kb))[OLD] is False and "Idris Kane is the CEO" in await _hits(upgraded)


async def test_what_is_still_true_becomes_current_again(upgraded, capsys):
    items = await script.pending(upgraded.world.driver, upgraded.kb["id"])
    wrong = next(item["edge_id"] for item in items if item["text"] == OLD)
    assert await script.run(upgraded.world.driver, None, restored=["nonsense"], applying=False) == 1
    await script.run(upgraded.world.driver, None, restored=[wrong], applying=False)
    assert (await _facts(upgraded.world, upgraded.kb))[OLD] is False
    left = await script.pending(upgraded.world.driver, None)
    assert [item["text"] for item in left] == ["Lena Ortiz is the CEO of Borealis."]


async def test_the_output_is_the_list_and_nothing_else(upgraded, caplog, capsys):
    logging.getLogger("neo4j.notifications").setLevel(logging.NOTSET)  # the script does not run the API's own setup
    args = argparse.Namespace(agent_id=upgraded.kb["id"], restore=[], apply=True)
    with caplog.at_level(logging.WARNING):
        assert await script._main(args) == 0
    assert capsys.readouterr().out.count("Undo with: spaider review undo") == 2
    assert [record.name for record in caplog.records if record.name.startswith("neo4j")] == []
