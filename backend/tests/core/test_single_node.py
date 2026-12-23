# ruff: noqa: F811
"""One node can be read by its id, within the caller's knowledge base and clearance."""
from __future__ import annotations

from tests.core.test_graph_counts import chain  # noqa: F401


async def _node(world, node_id, key=None, **params):
    return await world.client.get(f"/api/v1/node/{node_id}", params=params, headers=world.headers(key or world.owner_key))


async def test_a_node_is_read_by_its_id(auth_world, chain):
    answer = await _node(auth_world, "n01", agent_id=chain)

    assert answer.status_code == 200
    assert answer.json() == {
        "id": "n01", "label": "n1", "type": "CONCEPT", "agent_id": chain,
        "properties": {}, "description": None, "superseded": False,
    }


async def test_a_node_above_the_clearance_is_not_there(auth_world, chain):
    hidden, missing = await _node(auth_world, "s1", agent_id=chain), await _node(auth_world, "s9", agent_id=chain)

    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["detail"].replace("s1", "s9") == missing.json()["detail"]


async def test_a_node_belongs_to_its_knowledge_base(auth_world, chain):
    other = await auth_world.create_kb("other")

    assert (await _node(auth_world, "n01", agent_id=other["id"])).status_code == 404
    assert (await _node(auth_world, "n01", key=other["api_key"], agent_id=chain)).status_code == 403
