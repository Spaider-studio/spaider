"""
Pydantic models for SpAIder SDK — mirrors backend response schemas (simplified).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class Node(BaseModel):
    """A knowledge-graph node — mirrors the backend ``SlimNode`` / ``Node`` response."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    id: str = Field(..., description="UUID of the node")
    label: str = Field(..., description="Human-readable label, e.g. 'Max Mustermann'")
    type: str = Field(default="OTHER", description="Entity type: Person, Organization, ...")
    description: Optional[str] = Field(default=None, description="Long-form text (FACT nodes)")
    properties: dict[str, Any] = Field(default_factory=dict)
    agent_id: Optional[str] = None
    superseded: bool = Field(default=False, description="A later fact replaced this one")
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class Edge(BaseModel):
    """A directed relationship between two nodes.

    ``source_id`` and ``target_id`` are the ids of the two nodes. In a whole graph
    ``source`` and ``target`` are the same ids; in the ``subgraph`` of an answer
    they are ``None`` or the nodes' labels.
    """

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    id: str = Field(..., description="UUID of the edge")
    relation: str = Field(..., description="Relationship type, e.g. 'WORKS_AT'")
    source: Optional[str] = Field(default=None, description="Source node, see above")
    target: Optional[str] = Field(default=None, description="Target node, see above")
    source_id: Optional[str] = Field(default=None, description="Source node id")
    target_id: Optional[str] = Field(default=None, description="Target node id")
    type: Optional[str] = None
    properties: dict[str, Any] = Field(default_factory=dict)
    agent_id: Optional[str] = None
    created_at: Optional[datetime] = None


class GraphPayload(BaseModel):
    """Subgraph returned by ``get_graph()`` / ``traverse()`` — mirrors ``GraphResponse``."""

    model_config = ConfigDict(extra="ignore")

    nodes: list[Node] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    agent_id: Optional[str] = None
    node_count: int = 0
    edge_count: int = 0
    limit: Optional[int] = None
    offset: Optional[int] = None


class QueryResult(BaseModel):
    """Result of a natural-language query — mirrors the backend ``QueryResult``."""
    query_id: Optional[str] = None
    citations: list[dict] = Field(default_factory=list)

    model_config = ConfigDict(extra="ignore")

    answer: str = Field(..., description="The LLM-generated, graph-grounded answer")
    question: Optional[str] = None
    subgraph: GraphPayload = Field(default_factory=GraphPayload)
    cypher_used: Optional[str] = None
    iterations_used: int = 1
    re_query_happened: bool = False
    confidence_score: float = Field(default=1.0, ge=0.0, le=1.0, description="How clearly the facts are about it")
    complete: Optional[bool] = Field(default=None, description="False if the search did not find something that was asked")
    verifier_feedback: Optional[list[str]] = None


class IngestResult(BaseModel):
    """Result of an ingest call.

    ``ingest()`` returns ``status`` and ``message_id``; with ``wait=True`` it returns
    the created and merged counts.
    In a reviewed knowledge base ``status`` may be ``pending_review``: nothing is
    stored until a person approves ``proposal_id``.
    """

    model_config = ConfigDict(extra="ignore")

    status: str = Field(default="queued", description="'queued' (async), 'ok' or 'pending_review'")
    proposal_id: Optional[str] = None
    message_id: Optional[str] = Field(default=None, description="Id of the queued job")
    agent_id: Optional[str] = None
    success: Optional[bool] = None
    nodes_created: int = 0
    nodes_merged: int = 0
    edges_created: int = 0
    edges_merged: int = 0
    latency_ms: Optional[float] = None


class SynthesisDataset(BaseModel):
    """Dataset returned by synthesize(). ``stats`` says how many samples each strategy gave."""

    dataset_id: str
    samples: list[dict[str, Any]] = Field(default_factory=list)
    agent_id: str
    strategy: str
    total: int = 0
    stats: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def parse(cls, made: dict[str, Any], lines: str, *, agent_id: str, strategy: str) -> "SynthesisDataset":
        """What the API says about a dataset, together with the file it made."""
        # Not splitlines(): a sample may hold a character that it takes for the end of a line.
        samples = [json.loads(line) for line in lines.split("\n") if line.strip()]
        return cls(
            dataset_id=made["dataset_id"], stats=made["stats"], samples=samples, total=len(samples),
            agent_id=agent_id, strategy=strategy,
        )

    def save(self, path: str) -> None:
        """Write dataset to a .jsonl file."""
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for sample in self.samples:
                fh.write(json.dumps(sample, ensure_ascii=False) + "\n")


class SwarmQueryResult(BaseModel):
    """Result of a swarm query — mirrors the backend ``SwarmQueryResponse``."""

    model_config = ConfigDict(extra="ignore")

    answer: str
    source_node_ids: list[str] = Field(default_factory=list)
    agents_involved: list[str] = Field(default_factory=list)
