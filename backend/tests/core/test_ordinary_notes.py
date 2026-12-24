# ruff: noqa: E501, F811
"""How many questions ordinary notes raise. Every one of them is one too many.

The judge calls everything outdated that it is shown, so what is counted here is what the choice of
candidates lets through. A real model says no to most of it.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from app.api.v1 import ingest as ingest_module
from app.models.schemas import Edge, GraphPayload, Node
from tests.core.test_retired_facts import _Resolver, _settle, judge  # noqa: F401

CORPUS = Path(__file__).parents[3] / "benchmarks" / "corpus"
_NAME = re.compile(r"(?:[A-Z][\w-]+)(?: [A-Z][\w-]+)*")


class _QuotesParts:
    """Like gpt-4o-mini: several relations from one sentence, some quoting all of it and some a piece."""

    async def extract(self, text, context=None):
        nodes, edges = {}, []
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            names = list(dict.fromkeys(_NAME.findall(sentence))) or ["Nexora Systems"]
            for name in names:
                nodes[name.lower()] = Node(id=name.lower(), label=name, type="CONCEPT", properties={})
            pieces = [sentence, *(piece.strip() for piece in sentence.split(", ") if ", " in sentence)]
            for number, piece in enumerate(pieces):
                first, other = names[0].lower(), names[number % len(names)].lower()
                if first == other:
                    other = "nexora systems"
                    nodes.setdefault(other, Node(id=other, label="Nexora Systems", type="CONCEPT", properties={}))
                if first != other:
                    edges.append(Edge(source_id=first, target_id=other, relation="RELATED_TO", properties={"source_text": piece}))
        return GraphPayload(nodes=list(nodes.values()), edges=edges)


@pytest.fixture
async def notebook(auth_world, judge, monkeypatch):
    monkeypatch.setattr(ingest_module, "_compressor", _QuotesParts())
    monkeypatch.setattr(ingest_module, "_resolver", _Resolver())
    kb = await auth_world.create_kb()

    async def write(texts):
        for text in texts:
            response = await auth_world.client.post("/api/v1/ingest/sync", json={"text": text, "agent_id": kb["id"]}, headers=auth_world.headers(auth_world.owner_key))
            assert response.status_code == 200, response.text
            await _settle(auth_world)
        page = (await auth_world.client.get("/api/v1/reviews", params={"agent_id": kb["id"], "status": "all", "limit": 500}, headers=auth_world.headers(auth_world.owner_key))).json()
        return [(item["status"], item["statements"], item["against"]) for item in page["reviews"]]

    return write


def _notes(name: str, first: int = 0) -> list[str]:
    return [item["text"] for item in yaml.safe_load((CORPUS / name).read_text())["facts"]][first:]


@pytest.mark.parametrize(("name", "first", "most"), [("nexora_mid.yaml", 0, 5), ("acmeai_30d.yaml", 30, 0)])
async def test_ordinary_notes_raise_hardly_any_question(notebook, name, first, most):
    notes = _notes(name, first)
    # Five at a time, as an agent that takes notes would send them.
    entries = await notebook(["\n".join(notes[at:at + 5]) for at in range(0, len(notes), 5)])
    assert len(entries) <= most, entries[:5]
