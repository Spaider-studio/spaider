# ruff: noqa: E501, F811
"""Every number about a graph means the same, and a part of a graph says that it is one."""
from __future__ import annotations

import pytest

from tests.core.test_retired_facts import NEW, OLD, _facts, _ingest, _rows, judge  # noqa: F401


async def _get(world, path, key=None, **params):
    response = await world.client.get(f"/api/v1{path}", params=params, headers=world.headers(key or world.owner_key))
    assert response.status_code == 200, response.text
    return response.json()


async def test_the_statistics_leave_out_retired_facts_like_the_graph_does(auth_world, judge):
    kb = await auth_world.create_kb()
    await _ingest(auth_world, kb, OLD)
    await _ingest(auth_world, kb, NEW)
    assert (await _facts(auth_world, kb))[OLD] is True

    graph = await _get(auth_world, "/graph", agent_id=kb["id"])
    stats = await _get(auth_world, "/graph/stats", agent_id=kb["id"])

    assert (stats["node_count"], stats["edge_count"]) == (graph["node_count"], graph["edge_count"])
    assert sum(stats["type_distribution"].values()) == graph["node_count"] == graph["total_nodes"]
    assert sum(stats["relation_distribution"].values()) == graph["edge_count"]


@pytest.fixture
async def chain(auth_world):
    """Thirty nodes in a row, and five that only an administrator with a high clearance may see."""
    kb = (await auth_world.create_kb())["id"]
    await _rows(
        auth_world,
        """
        MATCH (kb:SystemAgent {agent_id: $kb})
        UNWIND range(1, 30) AS i
        CREATE (:SpaiderNode {id: 'n' + right('0' + i, 2), agent_id: $kb, label: 'n' + i, type: 'CONCEPT'})-[:BELONGS_TO_AGENT]->(kb)
        """,
        kb=kb,
    )
    await _rows(
        auth_world,
        """
        UNWIND range(1, 29) AS i
        MATCH (a:SpaiderNode {id: 'n' + right('0' + i, 2), agent_id: $kb}), (b:SpaiderNode {id: 'n' + right('0' + (i + 1), 2), agent_id: $kb})
        CREATE (a)-[:RELATION {id: 'r' + i, agent_id: $kb, relation: 'NEXT', properties: '{}'}]->(b)
        """,
        kb=kb,
    )
    await _rows(auth_world, "UNWIND range(1, 5) AS i CREATE (:SpaiderNode {id: 's' + i, agent_id: $kb, label: 's', type: 'CONCEPT', clearance_level: 9})", kb=kb)
    return kb


async def test_a_part_of_a_graph_says_how_large_it_is(auth_world, chain):
    part = await _get(auth_world, "/graph", agent_id=chain, limit=10)
    assert (part["node_count"], part["edge_count"], part["total_nodes"]) == (10, 9, 30)
    assert (await _get(auth_world, "/graph", agent_id=chain, limit=10, offset=25))["total_nodes"] == 30
    assert (await _get(auth_world, "/graph", agent_id=chain, limit=10, offset=90))["total_nodes"] == 30
    assert (await _get(auth_world, "/graph", agent_id=chain))["total_nodes"] == 30


async def test_the_overview_has_all_edges_between_the_nodes_it_shows(auth_world, chain):
    """Nodes and edges each had their own limit, so most edges led nowhere and others were missing."""
    part = await _get(auth_world, "/graph/multiverse", limit=10)
    shown = {node["id"] for node in part["nodes"] if node["type"] != "agent_core"}
    between = [edge for edge in part["edges"] if edge["relation"] == "NEXT"]
    assert shown == {f"n{i:02}" for i in range(1, 11)} and len(between) == 9
    assert sum(edge["relation"] == "BELONGS_TO_AGENT" for edge in part["edges"]) == 10
    assert part["total_nodes"] == 30
    assert (await _get(auth_world, "/graph/multiverse"))["total_nodes"] == 30
    # Each knowledge base says how much there is in it, as its own statistics do.
    (base,) = [node for node in part["nodes"] if node["type"] == "agent_core"]
    stats = await _get(auth_world, "/graph/stats", agent_id=chain)
    assert base["properties"] == {"node_count": 30, "edge_count": 29}
    assert base["properties"] == {name: stats[name] for name in ("node_count", "edge_count")}


async def test_two_knowledge_bases_with_the_same_ids_are_not_mixed_up(auth_world, chain):
    """An id is unique in one knowledge base only."""
    other = (await auth_world.create_kb("other"))["id"]
    await _rows(auth_world, "CREATE (:SpaiderNode {id: 'n01', agent_id: $kb, label: 'mine', type: 'CONCEPT', superseded: true})-[:RELATION {id: 'x', agent_id: $kb, relation: 'OLD', properties: '{}'}]->(:SpaiderNode {id: 'n02', agent_id: $kb, label: 'mine too', type: 'CONCEPT'})", kb=other)
    graph = await _get(auth_world, "/graph/multiverse")
    assert "OLD" not in {edge["relation"] for edge in graph["edges"]}
