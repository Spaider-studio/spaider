"""
Graph Service: Full Neo4j implementation with connection pooling,
vector index, parameterized Cypher, and GDPR-compliant deletion.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from neo4j import AsyncDriver, AsyncGraphDatabase
from neo4j.exceptions import Neo4jError, TransientError

from app.config import settings
from app.core.authorship import Origin
from app.core.fulltext import scoped
from app.core.schema import FOUNDATION_SCHEMA
from app.core.temporal import edge_visible, node_visible, text_at, to_utc_iso
from app.core.vector_index import window_was_full
from app.models.schemas import (
    ClusterGraphPayload,
    Edge,
    GraphCluster,
    GraphClusterEdge,
    GraphPayload,
    Node,
)
from app.services.text_origin import TextOrigin, origin_params

logger = logging.getLogger(__name__)

_SCHEMA_INIT_ATTEMPTS = 6
# Raised despite IF NOT EXISTS when another process creates the same rule at
# that instant. The next attempt sees the rule and moves on.
_SCHEMA_RACE_CODES = frozenset({
    "Neo.ClientError.Schema.EquivalentSchemaRuleAlreadyExists",
    "Neo.ClientError.Schema.IndexAlreadyExists",
    "Neo.ClientError.Schema.ConstraintAlreadyExists",
})

# ---------------------------------------------------------------------------
# Vector search tuning constants
# ---------------------------------------------------------------------------

# db.index.vector.queryNodes returns the global top-k nearest neighbors across
# ALL tenants.  The WHERE node.agent_id = $agent_id post-filter then discards
# irrelevant tenants, which means the caller receives far fewer than top_k
# results on a multi-tenant database.
#
# Fix: overfetch candidate_k = top_k * OVERFETCH_FACTOR from the ANN index,
# post-filter by agent_id, then LIMIT to top_k.  The ANN traversal is still
# fully index-backed — we only widen the candidate window.
#
# Tuning: set to the expected maximum number of concurrent tenants in the DB.
# Over-estimating is safe (slightly more ANN work, same result quality);
# under-estimating causes result starvation on large deployments.
_VECTOR_OVERFETCH_FACTOR: int = 50


# ---------------------------------------------------------------------------
# Temporal / append-only node versioning (Tier-3 Memory Architecture,
# Goal B.1 — see ARCHITECTURE_PROPOSAL.md).
#
# When MEMORY_VERSIONING_ENABLED is true, every UPDATE to an existing
# SpaiderNode first clones the node's pre-update state into a new
# :NodeVersion node and links it via (mainNode)-[:PREVIOUS_VERSION]->(:NodeVersion).
# When the flag is false (default), behavior is byte-identical to current
# main — the legacy Cypher path is selected and no :NodeVersion nodes are
# ever produced. This lets the foundation ship safely without forcing a
# global schema migration.
#
# Read-path safety: the FTS index spaider_label_fulltext and the vector
# index spaider_embedding are both `FOR (n:SpaiderNode)` (see initialize()
# at ~line 214 / 230). Neither index will return :NodeVersion nodes, so
# retrieve_swarm_context_v2 cannot accidentally surface archived snapshots.
# The :PREVIOUS_VERSION relationship is a distinct type from :RELATION, so
# graph traversals that walk RELATION edges also stay clean.
# ---------------------------------------------------------------------------

_MEMORY_VERSIONING_ENABLED: bool = (
    os.environ.get("MEMORY_VERSIONING_ENABLED", "false").lower() == "true"
)

# Versioning prelude — prepended to the node-write Cypher when the flag
# is on. Archives the pre-update snapshot of any existing node before
# the MERGE's ON MATCH branch overwrites it.
#
# Cypher mechanics:
#   1. OPTIONAL MATCH finds the existing node (or returns NULL).
#   2. FOREACH conditionally runs the archive only when existing IS NOT NULL —
#      this is the canonical Cypher idiom for "execute when bound".
#   3. CREATE (not MERGE) ensures every update produces a NEW :NodeVersion
#      with its own version_id, so re-running the same write does not
#      collapse versions.
#   4. WITH row drops the `existing` binding before the main MERGE so the
#      subsequent MERGE picks a fresh node binding cleanly.
_VERSIONING_PRELUDE: str = """
    OPTIONAL MATCH (existing:SpaiderNode {id: row.id, agent_id: row.agent_id})
    FOREACH (_ IN CASE WHEN existing IS NOT NULL THEN [1] ELSE [] END |
        CREATE (v:NodeVersion {
            version_id:   randomUUID(),
            original_id:  existing.id,
            agent_id:     existing.agent_id,
            label:        existing.label,
            type:         existing.type,
            description:  existing.description,
            properties:   existing.properties,
            description_from: existing.description_from,
            properties_from:  existing.properties_from,
            embedding:    existing.embedding,
            created_at:   existing.created_at,
            updated_at:   existing.updated_at,
            archived_at:  $now
        })
        CREATE (existing)-[:PREVIOUS_VERSION {archived_at: $now}]->(v)
    )
    WITH row
"""

# Common tail of the node-write Cypher — identical between legacy and
# versioned paths. Extracted as a constant so the two write functions
# in this module share a single source of truth.
_NODE_WRITE_TAIL: str = """
    MERGE (n:SpaiderNode {id: row.id, agent_id: row.agent_id})
    ON CREATE SET
        n.label       = row.label,
        n.type        = row.type,
        n.created_at  = $now,
        n.updated_at  = $now,
        n.properties  = row.properties,
        n.properties_from = row.properties_from,
        n.author_id   = row.author_id,
        n.episode_id  = row.episode_id
    ON MATCH SET
        n.updated_at  = $now,
        n.properties  = row.properties,
        n.properties_from = row.properties_from
    WITH n, row,
        CASE WHEN n.created_at = $now THEN 1 ELSE 0 END AS was_created
    SET n.embedding   = CASE WHEN row.embedding IS NOT NULL THEN row.embedding ELSE n.embedding END
    SET n.description_from = CASE WHEN row.description IS NULL THEN n.description_from ELSE row.description_from END
    SET n.source_text_from = CASE WHEN row.source_text IS NULL THEN n.source_text_from ELSE row.source_text_from END
    SET n.description = COALESCE(row.description, n.description)
    SET n.source_text = COALESCE(row.source_text, n.source_text)
    SET n.aliases_text = COALESCE(row.aliases_text, n.aliases_text)
    SET n.status = CASE WHEN n.status = 'archived' THEN 'active' ELSE n.status END
    RETURN sum(was_created) AS created, sum(1 - was_created) AS merged
"""


# An edge remembers every episode that stated it, so deleting one of them does
# not remove what another still says.
_EDGE_WRITE = """
    UNWIND $rows AS row
    MATCH (a:SpaiderNode {id: row.source_id, agent_id: row.agent_id})
    MATCH (b:SpaiderNode {id: row.target_id, agent_id: row.agent_id})
    MERGE (a)-[r:RELATION {id: row.edge_id}]->(b)
    ON CREATE SET
        r.relation   = row.relation,
        r.agent_id   = row.agent_id,
        r.created_at = $now,
        r.recorded_at = $now,
        r.valid_from = coalesce(row.valid_from, $now),
        r.valid_to = row.valid_to,
        r.updated_at = $now,
        r.properties = row.properties,
        r.author_id = row.author_id,
        r.author_clearance = row.author_clearance,
        r.author_can_edit = row.author_can_edit
    ON MATCH SET
        r.updated_at = $now,
        r.properties = row.properties
    WITH r, row,
        CASE WHEN r.created_at = $now THEN 1 ELSE 0 END AS was_created
    SET r.episode_ids = CASE
        WHEN row.episode_id IS NULL OR row.episode_id IN coalesce(r.episode_ids, []) THEN r.episode_ids
        ELSE coalesce(r.episode_ids, []) + row.episode_id END
    RETURN sum(was_created) AS created, sum(1 - was_created) AS merged
"""


def _write_rows(payload: "GraphPayload", agent_id: str) -> tuple[list[dict], list[dict]]:
    origin = (payload._origin or Origin()).as_params()
    nodes = []
    for node in payload.nodes:
        description, source_text = node_text_fields(node)
        nodes.append({
            "id": node.id,
            "agent_id": agent_id,
            "label": node.label,
            "aliases_text": _aliases_text(node),
            "type": node.type,
            "description": description,
            "source_text": source_text,
            "properties": json.dumps(_flatten_properties(node.properties or {})),
            "embedding": node.embedding,
            **origin,
            **origin_params(node, origin["episode_id"]),
        })
    edges = [
        {
            "source_id": edge.source_id,
            "target_id": edge.target_id,
            "edge_id": edge.id,
            "relation": edge.relation,
            "valid_from": to_utc_iso(edge.valid_from),
            "valid_to": to_utc_iso(edge.valid_to),
            "agent_id": agent_id,
            "properties": json.dumps(_flatten_properties(edge.properties or {})),
            **origin,
        }
        for edge in payload.edges
    ]
    return nodes, edges


def _node_write_cypher() -> str:
    """Return the node-write Cypher gated by the versioning flag.

    When MEMORY_VERSIONING_ENABLED=true, prepend the archive prelude so
    every update produces a :NodeVersion clone of the prior state. When
    false, return the legacy single-MERGE Cypher unchanged — production
    behavior is byte-identical to pre-Tier-3 main.
    """
    head = "UNWIND $rows AS row\n"
    if _MEMORY_VERSIONING_ENABLED:
        return head + _VERSIONING_PRELUDE + _NODE_WRITE_TAIL
    return head + _NODE_WRITE_TAIL


_shared_graph_service: Optional["GraphService"] = None


def get_graph_service() -> "GraphService":
    """The process-wide GraphService, created on first use.

    The app lifespan calls ``initialize()`` on this same instance; a separately
    constructed GraphService never learns that the vector index exists.
    """
    global _shared_graph_service
    if _shared_graph_service is None:
        _shared_graph_service = GraphService()
    return _shared_graph_service


def reset_graph_service() -> None:
    global _shared_graph_service
    _shared_graph_service = None


_VISIBLE = "coalesce({v}.clearance_level, 1) <= $max_clearance"


def _aliases_text(node) -> Optional[str]:
    aliases = (node.properties or {}).get("aliases")
    return " ".join(str(alias) for alias in aliases) if aliases else None


class VectorIndexUnavailableError(RuntimeError):
    """
    Raised when semantic vector search is requested but the Neo4j
    `spaider_embedding` vector index is missing.

    The ingest pipeline writes node embeddings unconditionally, so the
    correct remedy is to create the index in Neo4j and let it populate —
    not to fall back to loading thousands of nodes into Python memory.
    """


def node_text_fields(node: "Node") -> tuple[Optional[str], Optional[str]]:
    """Return ``(description, source_text)`` for a node about to be written.

    Ingest paths historically buried both inside the ``properties`` dict,
    leaving the top-level Neo4j columns NULL — which made the fulltext index
    (label/description/source_text) blind to the actual fact text and broke
    retrieval recall. Promote them out of properties at the single write
    choke point so every ingest path gets searchable columns.
    """
    props = node.properties or {}
    description = node.description or props.get("description") or None
    source_text = props.get("source_text") or None
    return description, source_text


def _flatten_properties(props: dict) -> dict:
    """Flatten a properties dict so all values are Neo4j-compatible primitives."""
    flat = {}
    for k, v in props.items():
        if v is None:
            continue
        elif isinstance(v, (str, int, float, bool)):
            flat[k] = v
        elif isinstance(v, list) and all(isinstance(i, (str, int, float, bool)) for i in v):
            flat[k] = v
        else:
            flat[k] = json.dumps(v)
    return flat


# ---------------------------------------------------------------------------
# Response data classes (inline to avoid circular imports)
# ---------------------------------------------------------------------------

class WriteResult:
    def __init__(
        self,
        nodes_created: int,
        nodes_merged: int,
        edges_created: int,
        edges_merged: int,
    ) -> None:
        self.nodes_created = nodes_created
        self.nodes_merged = nodes_merged
        self.edges_created = edges_created
        self.edges_merged = edges_merged

    def to_dict(self) -> dict:
        return {
            "nodes_created": self.nodes_created,
            "nodes_merged": self.nodes_merged,
            "edges_created": self.edges_created,
            "edges_merged": self.edges_merged,
        }


class DeleteResult:
    def __init__(self, deleted_nodes: int, deleted_edges: int) -> None:
        self.deleted_nodes = deleted_nodes
        self.deleted_edges = deleted_edges

    def to_dict(self) -> dict:
        return {
            "deleted_nodes": self.deleted_nodes,
            "deleted_edges": self.deleted_edges,
        }


# ---------------------------------------------------------------------------
# GraphService
# ---------------------------------------------------------------------------

def _is_schema_race(exc: BaseException) -> bool:
    """Another process was setting up the same schema at the same moment, so trying again will succeed."""
    return isinstance(exc, TransientError) or (isinstance(exc, Neo4jError) and exc.code in _SCHEMA_RACE_CODES)


class GraphService:
    """
    Async Neo4j graph service with:
    - Connection pooling via the official neo4j driver
    - Parameterized Cypher (NO string interpolation for user data)
    - Agent-scoped graph operations
    - Vector index for semantic search
    - GDPR-compliant cascade deletion
    """

    def __init__(self) -> None:
        self._driver: AsyncDriver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
            max_connection_pool_size=50,
        )
        # Flipped True by initialize() once the vector index is confirmed
        # present (either pre-existing or freshly created on an empty DB).
        # When False, vector_search() raises VectorIndexUnavailableError
        # instead of silently degrading to a 5000-node in-memory scan.
        self.vector_index_available: bool = False

    async def ping(self) -> None:
        """Verify the Neo4j connection is alive."""
        async with self._driver.session() as session:
            await session.run("RETURN 1")

    async def close(self) -> None:
        await self._driver.close()

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        """Set up the schema, retrying when another process is doing the same.

        The API and the worker start together. On an empty database their
        schema statements can deadlock or collide, and the loser would otherwise
        run with vector search off until restarted. Every statement is
        ``IF NOT EXISTS``, so repeating them is safe.
        """
        for attempt in range(_SCHEMA_INIT_ATTEMPTS):
            try:
                await self._initialize_schema()
                return
            except Neo4jError as exc:
                if not _is_schema_race(exc) or attempt == _SCHEMA_INIT_ATTEMPTS - 1:
                    raise
                logger.info("Schema setup retrying after a transient error: %s", exc.code)
                await asyncio.sleep(0.5 * 2**attempt + random.random())

    async def _initialize_schema(self) -> None:
        """
        Create constraints + indexes on startup and verify the vector index.

        Vector index handling (hybrid, Option C):
          • Empty database       → auto-create the vector index; safe because
                                   no embeddings exist yet and index build is
                                   instantaneous.
          • Populated + present  → verify and continue.
          • Populated + missing  → refuse to auto-create (would block startup
                                   behind a long index build). Log a loud
                                   error, leave `vector_index_available=False`
                                   so /health reports `vector_index:
                                   unavailable` and queries 503 instead of
                                   silently returning wrong results.

        Indexes created (idempotent, IF NOT EXISTS):
          spaider_node_id        — UNIQUE constraint on SpaiderNode.id
                                   → O(1) MERGE lookup by primary key
          system_agent_id        — UNIQUE constraint on SystemAgent.agent_id
          spaider_agent_label    — Composite B-Tree (agent_id, label)
                                   → fast exact/alias lookup within a tenant
          spaider_node_type      — B-Tree on SpaiderNode.type
          spaider_agent_id       — Standalone B-Tree on SpaiderNode.agent_id
                                   → O(log N) tenant isolation without a label
                                   predicate (required by get_full_graph,
                                   delete_agent_graph, vector post-filter)
          spaider_label_fulltext — Full-text index on (label, description)
                                   → O(log N + hits) keyword search, replacing
                                   O(N) toLower(n.label) CONTAINS scans
          spaider_embedding      — Vector ANN index (managed separately below)
        """
        async with self._driver.session() as session:
            # ── Uniqueness constraints ────────────────────────────────────
            await session.run(
                "DROP CONSTRAINT spaider_node_id IF EXISTS"
            )
            await session.run(
                "CREATE CONSTRAINT spaider_node_kb_id IF NOT EXISTS "
                "FOR (n:SpaiderNode) REQUIRE (n.agent_id, n.id) IS UNIQUE"
            )
            await session.run(
                "CREATE INDEX spaider_node_id_lookup IF NOT EXISTS FOR (n:SpaiderNode) ON (n.id)"
            )
            await session.run(
                "CREATE INDEX spaider_relation_id IF NOT EXISTS FOR ()-[r:RELATION]-() ON (r.id)"
            )
            await session.run(
                "CREATE CONSTRAINT system_agent_id IF NOT EXISTS "
                "FOR (a:SystemAgent) REQUIRE a.agent_id IS UNIQUE"
            )

            for statement in FOUNDATION_SCHEMA:
                await session.run(statement)

            # ── B-Tree indexes ────────────────────────────────────────────
            # Composite (agent_id, label): exact/alias lookup within a tenant
            await session.run(
                "CREATE INDEX spaider_agent_label IF NOT EXISTS "
                "FOR (n:SpaiderNode) ON (n.agent_id, n.label)"
            )
            # Type index: filter by entity type within any agent namespace
            await session.run(
                "CREATE INDEX spaider_node_type IF NOT EXISTS "
                "FOR (n:SpaiderNode) ON (n.type)"
            )
            # Standalone agent_id index: prevents full-graph scans when
            # querying by tenant without a label predicate (e.g. get_full_graph,
            # delete_agent_graph, vector post-filter WHERE node.agent_id = …)
            await session.run(
                "CREATE INDEX spaider_agent_id IF NOT EXISTS "
                "FOR (n:SpaiderNode) ON (n.agent_id)"
            )

            # ── Full-text index ───────────────────────────────────────────
            # Replaces O(N) toLower(n.label) CONTAINS … scans with an inverted
            # posting-list lookup.  Covers label, description AND source_text:
            # most ingested facts carry their content in source_text, and an
            # index that only sees labels can't match questions phrased around
            # the fact ("when does the domain expire") rather than the entity
            # name. Recreate the index when an older two-field definition is
            # found so existing deployments pick up source_text on reboot.
            try:
                result = await session.run(
                    "SHOW FULLTEXT INDEXES YIELD name, properties "
                    "WHERE name = 'spaider_label_fulltext' RETURN properties"
                )
                record = await result.single()
                existing_fields = record["properties"] if record else None
                if (
                    isinstance(existing_fields, (list, tuple))
                    and "agent_id" not in existing_fields
                ):
                    await session.run("DROP INDEX spaider_label_fulltext IF EXISTS")
                    logger.info(
                        "Dropped stale spaider_label_fulltext (missing source_text); recreating."
                    )
            except Exception as exc:
                logger.warning("Fulltext index definition check skipped: %s", exc)
            await session.run(
                "CREATE FULLTEXT INDEX spaider_label_fulltext IF NOT EXISTS "
                "FOR (n:SpaiderNode) ON EACH [n.label, n.description, n.source_text, n.aliases_text, n.agent_id]"
            )

            # ── Vector index (requires Neo4j >= 5.11) ────────────────────
            index_present = await self._vector_index_exists(session)
            if index_present:
                self.vector_index_available = True
                logger.info("Vector index 'spaider_embedding' present.")
            else:
                db_empty = await self._database_is_empty(session)
                if db_empty:
                    try:
                        await session.run(
                            """
                            CREATE VECTOR INDEX spaider_embedding IF NOT EXISTS
                            FOR (n:SpaiderNode) ON (n.embedding)
                            OPTIONS {indexConfig: {
                                `vector.dimensions`: $dims,
                                `vector.similarity_function`: 'cosine'
                            }}
                            """,
                            dims=settings.embedding_dimensions,
                        )
                        self.vector_index_available = True
                        logger.warning(
                            "Vector index 'spaider_embedding' was missing on an "
                            "empty database; auto-created with dims=%d.",
                            settings.embedding_dimensions,
                        )
                    except Exception as exc:
                        if _is_schema_race(exc):
                            # The worker created it a moment before us. Let initialize() try again,
                            # which then finds the index. Swallowing this left search off for good.
                            raise
                        self.vector_index_available = False
                        logger.error(
                            "Failed to create vector index on empty DB "
                            "(Neo4j < 5.11 or plugin missing?): %s. "
                            "Semantic search will return 503 until the index "
                            "is created manually.",
                            exc,
                        )
                else:
                    self.vector_index_available = False
                    logger.error(
                        "Vector index 'spaider_embedding' is MISSING on a "
                        "non-empty database. Refusing to auto-create (index "
                        "build could block startup for minutes). Semantic "
                        "search will return 503 until an operator runs: "
                        "CREATE VECTOR INDEX spaider_embedding FOR "
                        "(n:SpaiderNode) ON (n.embedding) OPTIONS "
                        "{indexConfig: {`vector.dimensions`: %d, "
                        "`vector.similarity_function`: 'cosine'}}",
                        settings.embedding_dimensions,
                    )

        logger.info(
            "GraphService initialized: constraints and indexes created "
            "(vector_index_available=%s).",
            self.vector_index_available,
        )

    @staticmethod
    async def _vector_index_exists(session) -> bool:
        """True iff an index named `spaider_embedding` is reported by SHOW INDEXES."""
        result = await session.run(
            "SHOW INDEXES YIELD name WHERE name = 'spaider_embedding' RETURN name"
        )
        record = await result.single()
        return record is not None

    @staticmethod
    async def _database_is_empty(session) -> bool:
        """True iff there are zero SpaiderNodes (safe proxy for 'fresh DB')."""
        result = await session.run(
            "MATCH (n:SpaiderNode) RETURN count(n) AS c LIMIT 1"
        )
        record = await result.single()
        return bool(record is None or (record["c"] or 0) == 0)

    async def create_agent_node(self, agent_id: str, name: str) -> None:
        """Idempotent MERGE: ensures a SystemAgent gravity-centre node exists in Neo4j."""
        async with self._driver.session() as session:
            await session.run(
                """
                MERGE (a:SystemAgent {agent_id: $agent_id})
                ON CREATE SET a.name = $name, a.created_at = $now
                ON MATCH  SET a.name = $name
                """,
                agent_id=agent_id,
                name=name,
                now=datetime.now(timezone.utc).isoformat(),
            )
        logger.debug("SystemAgent node ensured for agent_id=%s", agent_id)

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    async def write_graph_batch(
        self, items: list[tuple[GraphPayload, str]]
    ) -> WriteResult:
        """
        Write multiple (GraphPayload, agent_id) pairs in a SINGLE Neo4j transaction.
        Used by the Kafka micro-batcher to flush many messages at once.
        Each row carries its own agent_id so mixed-agent batches are safe.
        """
        now = datetime.now(timezone.utc).isoformat()
        node_rows: list[dict] = []
        edge_rows: list[dict] = []

        for payload, agent_id in items:
            nodes, edges = _write_rows(payload, agent_id)
            node_rows.extend(nodes)
            edge_rows.extend(edges)

        nodes_created = nodes_merged = edges_created = edges_merged = 0

        async with self._driver.session() as session:
            if node_rows:
                # Cypher selection is gated by MEMORY_VERSIONING_ENABLED.
                # When off (default), this is identical to the pre-Tier-3
                # path. When on, the prelude archives every pre-update
                # snapshot into a :NodeVersion before the MERGE overwrites
                # it. See module-level docs for the read-path safety
                # analysis (FTS / vector indexes are :SpaiderNode-scoped).
                result = await session.run(
                    _node_write_cypher(),
                    rows=node_rows,
                    now=now,
                )
                rec = await result.single()
                if rec:
                    nodes_created = rec["created"] or 0
                    nodes_merged  = rec["merged"]  or 0

            if edge_rows:
                result = await session.run(_EDGE_WRITE, rows=edge_rows, now=now)
                rec = await result.single()
                if rec:
                    edges_created = rec["created"] or 0
                    edges_merged  = rec["merged"]  or 0

            # Bind every SpaiderNode to its SystemAgent gravity centre (idempotent).
            # MATCH (not MERGE) on the SystemAgent — agents must exist before
            # any write reaches this path; auto-creating one was the source of
            # the phantom "default" agent that appeared in the multiverse when
            # an ingest endpoint was called with a missing agent_id and
            # silently fell back to its `Form(default="default")`.
            for aid in {agent_id for _, agent_id in items}:
                await session.run(
                    """
                    MATCH (agent:SystemAgent {agent_id: $agent_id})
                    WITH agent
                    MATCH (n:SpaiderNode {agent_id: $agent_id})
                    MERGE (n)-[:BELONGS_TO_AGENT]->(agent)
                    """,
                    agent_id=aid,
                )

        logger.info(
            "write_graph_batch | items=%d nodes_created=%d nodes_merged=%d "
            "edges_created=%d edges_merged=%d",
            len(items), nodes_created, nodes_merged, edges_created, edges_merged,
        )
        return WriteResult(nodes_created, nodes_merged, edges_created, edges_merged)

    async def write_graph(self, payload: GraphPayload, agent_id: str) -> WriteResult:
        """
        Persist nodes and edges to Neo4j with agent_id scoping.
        Uses UNWIND batch queries — one round-trip for all nodes, one for all edges.
        """
        now = datetime.now(timezone.utc).isoformat()

        node_rows, edge_rows = _write_rows(payload, agent_id)

        nodes_created = 0
        nodes_merged = 0
        edges_created = 0
        edges_merged = 0

        async with self._driver.session() as session:
            if node_rows:
                # Shares _node_write_cypher() with write_graph_batch — both
                # paths produce identical schema and both pick up versioning
                # behavior in lock-step when MEMORY_VERSIONING_ENABLED is on.
                result = await session.run(
                    _node_write_cypher(),
                    rows=node_rows,
                    now=now,
                )
                rec = await result.single()
                if rec:
                    nodes_created = rec["created"] or 0
                    nodes_merged = rec["merged"] or 0

            if edge_rows:
                result = await session.run(_EDGE_WRITE, rows=edge_rows, now=now)
                rec = await result.single()
                if rec:
                    edges_created = rec["created"] or 0
                    edges_merged = rec["merged"] or 0

            # Bind every SpaiderNode to its SystemAgent gravity centre (idempotent).
            # MATCH (not MERGE) — see write_graph_batch for the same fix.
            await session.run(
                """
                MATCH (agent:SystemAgent {agent_id: $agent_id})
                WITH agent
                MATCH (n:SpaiderNode {agent_id: $agent_id})
                MERGE (n)-[:BELONGS_TO_AGENT]->(agent)
                """,
                agent_id=agent_id,
            )

        logger.info(
            "write_graph | agent=%s nodes_created=%d nodes_merged=%d "
            "edges_created=%d edges_merged=%d",
            agent_id, nodes_created, nodes_merged, edges_created, edges_merged,
        )
        return WriteResult(nodes_created, nodes_merged, edges_created, edges_merged)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def count_nodes(
        self, agent_id: str, *, as_of: Optional[str] = None, max_clearance: int = 5, include_superseded: bool = False
    ) -> int:
        """How many nodes ``get_full_graph`` would return without a limit."""
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (n:SpaiderNode {{agent_id: $agent_id}})
                WHERE (($include_superseded AND $as_of IS NULL) OR {node_visible("n")})
                  AND {_VISIBLE.format(v="n")}
                RETURN count(n) AS total
                """,
                agent_id=agent_id, as_of=as_of, max_clearance=max_clearance, include_superseded=include_superseded,
            )
            record = await result.single()
        return record["total"] if record else 0

    async def get_full_graph(
        self,
        agent_id: str,
        limit: int = 500,
        offset: int = 0,
        as_of: Optional[str] = None,
        max_clearance: int = 5,
        include_superseded: bool = False,
    ) -> GraphPayload:
        """
        Return a coherent page of the agent's graph.

        Retired facts are left out unless ``include_superseded`` is set, and
        then each one says so in ``Node.superseded``.

        Graph-safe pagination strategy
        --------------------------------
        Naively applying SKIP/LIMIT to a path pattern ``(n)-[r]->(m)`` is a
        fatal anti-pattern: Neo4j limits the *path stream*, producing edges
        whose endpoints may lie outside the current page — a structurally
        incoherent subgraph.

        The correct approach is:

          1. Page the *nodes* first with a deterministic ``ORDER BY n.id``
             so repeated calls produce stable, non-overlapping pages.
          2. Collect the page into a list bound to a single variable.
          3. UNWIND and OPTIONAL MATCH edges only between nodes that are
             *both* members of the page (``WHERE m IN paged_nodes``).

        This guarantees every returned edge has both its source and target
        present in the same payload — no dangling edges, no phantom node IDs.

        Result shape
        ------------
        A single Cypher query returns one row per (node, optional edge) pair.
        Nodes with k in-page out-edges appear k times; nodes with no in-page
        out-edges appear once with all r_* columns NULL.  Python deduplicates
        nodes via a seen-id set while collecting edges from non-NULL rows.
        """
        async with self._driver.session() as session:
            result = await session.run(
                f"""
                MATCH (n:SpaiderNode {{agent_id: $agent_id}})
                WHERE (($include_superseded AND $as_of IS NULL) OR {node_visible("n")})
                  AND {_VISIBLE.format(v="n")}
                WITH n ORDER BY n.id SKIP $offset LIMIT $limit
                WITH collect(n) AS paged_nodes
                UNWIND paged_nodes AS n
                OPTIONAL MATCH (n)-[r:RELATION]->(m)
                WHERE m IN paged_nodes AND {edge_visible("r")}
                RETURN
                    n.id           AS id,
                    n.label        AS label,
                    n.type         AS type,
                    {text_at("n", "description")} AS description,
                    n.properties   AS properties,
                    n.embedding    AS embedding,
                    n.agent_id     AS agent_id,
                    coalesce(n.superseded, false) AS superseded,
                    r.id           AS r_id,
                    r.relation     AS r_relation,
                    r.properties   AS r_properties,
                    r.agent_id     AS r_agent_id,
                    m.id           AS tgt,
                    coalesce(r.utility_weight, 1.0) AS utility_weight
                """,
                agent_id=agent_id,
                offset=offset,
                limit=limit,
                as_of=as_of,
                max_clearance=max_clearance,
                include_superseded=include_superseded,
            )
            records = await result.data()

        seen_node_ids: set[str] = set()
        nodes: list[Node] = []
        edges: list[Edge] = []

        for rec in records:
            # Deduplicate nodes — a node with k out-edges produces k rows
            node_id = rec["id"]
            if node_id not in seen_node_ids:
                seen_node_ids.add(node_id)
                nodes.append(self._record_to_node(rec))

            # Only materialise an edge when the OPTIONAL MATCH found one
            if rec["r_id"] is not None:
                edge_rec = {
                    "id":           rec["r_id"],
                    "relation":     rec["r_relation"],
                    "properties":   rec["r_properties"],
                    "agent_id":     rec["r_agent_id"],
                    "utility_weight": rec["utility_weight"],
                }
                edges.append(self._record_to_edge(edge_rec, node_id, rec["tgt"]))

        logger.debug(
            "get_full_graph | agent=%s offset=%d limit=%d → nodes=%d edges=%d",
            agent_id, offset, limit, len(nodes), len(edges),
        )
        return GraphPayload(nodes=nodes, edges=edges)

    async def get_graph_clusters(
        self,
        agent_id: str,
        zoom_level: int = 0,
        max_clearance: int = 5,
    ) -> ClusterGraphPayload:
        """
        Return a pre-aggregated LOD overview of the agent's graph.

        Nodes are grouped by their `type` (PERSON, ORGANIZATION, …); each cluster
        carries its member count plus up to 10 representative ids that the
        frontend can use for drill-down.  Edges are collapsed to source-type →
        target-type buckets with occurrence counts.

        Single round-trip, two Cypher queries, no additional indexes required.
        Suitable for graphs with 100k+ nodes where shipping the full payload
        would exceed browser memory or crash the force-graph simulation.

        `zoom_level` is reserved for future refinement (sub-community splits).
        At zoom_level=0 a single cluster per type is returned.
        """
        async with self._driver.session() as session:
            cluster_result = await session.run(
                """
                MATCH (n:SpaiderNode {agent_id: $agent_id})
                WHERE NOT n:SystemAgent AND coalesce(n.clearance_level, 1) <= $max_clearance
                  AND NOT coalesce(n.superseded, false)
                WITH coalesce(n.type, 'OTHER') AS cluster_type,
                     count(n)                  AS node_count,
                     collect(n.id)[..10]       AS sample_ids
                RETURN cluster_type, node_count, sample_ids
                ORDER BY node_count DESC
                """,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            cluster_rows = await cluster_result.data()

            edge_result = await session.run(
                """
                MATCH (a:SpaiderNode {agent_id: $agent_id})-[r:RELATION]->(b:SpaiderNode {agent_id: $agent_id})
                WHERE NOT a:SystemAgent AND NOT b:SystemAgent
                  AND coalesce(a.clearance_level, 1) <= $max_clearance
                  AND coalesce(b.clearance_level, 1) <= $max_clearance
                  AND NOT coalesce(a.superseded, false) AND NOT coalesce(b.superseded, false)
                  AND NOT coalesce(r.superseded, false)
                WITH coalesce(a.type, 'OTHER') AS src_type,
                     coalesce(b.type, 'OTHER') AS tgt_type,
                     count(r)                  AS rel_count
                RETURN src_type, tgt_type, rel_count
                ORDER BY rel_count DESC
                """,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            edge_rows = await edge_result.data()

        clusters = [
            GraphCluster(
                id=f"cluster:{row['cluster_type']}",
                label=row["cluster_type"],
                type=row["cluster_type"],
                node_count=row["node_count"],
                sample_node_ids=row["sample_ids"] or [],
            )
            for row in cluster_rows
        ]

        cluster_edges = [
            GraphClusterEdge(
                id=f"cluster-edge:{row['src_type']}->{row['tgt_type']}",
                source_cluster_id=f"cluster:{row['src_type']}",
                target_cluster_id=f"cluster:{row['tgt_type']}",
                count=row["rel_count"],
            )
            for row in edge_rows
        ]

        total_nodes = sum(c.node_count for c in clusters)
        total_edges = sum(e.count for e in cluster_edges)

        return ClusterGraphPayload(
            clusters=clusters,
            cluster_edges=cluster_edges,
            total_nodes=total_nodes,
            total_edges=total_edges,
            zoom_level=zoom_level,
            agent_id=agent_id,
        )

    async def get_node_by_id(self, node_id: str, agent_id: Optional[str] = None) -> Optional[Node]:
        """Fetch a node. Ids are unique per KB, so pass ``agent_id`` whenever it is known."""
        async with self._driver.session() as session:
            result = await session.run(
                "MATCH (n:SpaiderNode {id: $node_id}) "
                "WHERE $agent_id IS NULL OR n.agent_id = $agent_id "
                "RETURN properties(n) AS p",
                node_id=node_id,
                agent_id=agent_id,
            )
            record = await result.single()
            if not record:
                return None
            return self._record_to_node(record["p"])

    async def set_node_description(self, node_id: str, description: str, agent_id: Optional[str] = None) -> bool:
        """Overwrite a node's description. Used by the summariser specialist.

        It condenses the node's quote, or without one its description, so the
        result comes from the same episode. Returns True if a node matched.
        """
        now = datetime.now(timezone.utc).isoformat()
        async with self._driver.session() as session:
            result = await session.run(
                "MATCH (n:SpaiderNode {id: $node_id}) "
                "WHERE $agent_id IS NULL OR n.agent_id = $agent_id "
                "SET n.description_from = CASE WHEN n.source_text IS NULL "
                "    THEN n.description_from ELSE n.source_text_from END, "
                "    n.description = $description, n.updated_at = $now "
                "RETURN count(n) AS updated",
                node_id=node_id, description=description, now=now, agent_id=agent_id,
            )
            rec = await result.single()
            return bool(rec and rec["updated"])

    async def set_node_type(self, node_id: str, node_type: str, agent_id: Optional[str] = None) -> bool:
        """Overwrite a node's type. Used by the classifier specialist.

        Returns True if a node matched, False otherwise.
        """
        now = datetime.now(timezone.utc).isoformat()
        async with self._driver.session() as session:
            result = await session.run(
                "MATCH (n:SpaiderNode {id: $node_id}) "
                "WHERE $agent_id IS NULL OR n.agent_id = $agent_id "
                "SET n.type = $node_type, n.updated_at = $now "
                "RETURN count(n) AS updated",
                node_id=node_id, node_type=node_type, now=now, agent_id=agent_id,
            )
            rec = await result.single()
            return bool(rec and rec["updated"])

    async def get_subgraph(
        self,
        node_id: str,
        depth: int = 2,
        agent_id: Optional[str] = None,
        max_clearance: int = 5,
    ) -> GraphPayload:
        """Retrieve the subgraph around a node.

        A path through a node above ``max_clearance`` is dropped whole, so a
        hidden node cannot be used to reach what lies behind it.
        """
        # Neo4j 5.x does not allow parameters in variable-length quantifiers,
        # so inline the depth value directly into the query string.
        d = max(0, int(depth))
        async with self._driver.session() as session:
            node_result = await session.run(
                f"""
                MATCH path = (start:SpaiderNode {{id: $node_id}})-[:RELATION*0..{d}]-(end:SpaiderNode)
                WHERE ($agent_id IS NULL OR start.agent_id = $agent_id)
                  AND all(x IN nodes(path) WHERE coalesce(x.clearance_level, 1) <= $max_clearance)
                UNWIND nodes(path) AS n
                WITH DISTINCT n
                WHERE NOT coalesce(n.superseded, false)
                  AND coalesce(n.status, 'active') = 'active'
                RETURN n.id AS id, n.label AS label, n.type AS type,
                       n.description AS description,
                       n.properties AS properties, n.embedding AS embedding,
                       n.agent_id AS agent_id, n.clearance_level AS clearance_level
                """,
                node_id=node_id,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            node_records = await node_result.data()

            edge_result = await session.run(
                f"""
                MATCH path = (start:SpaiderNode {{id: $node_id}})-[:RELATION*0..{d}]-(end:SpaiderNode)
                WHERE ($agent_id IS NULL OR start.agent_id = $agent_id)
                  AND all(x IN nodes(path) WHERE coalesce(x.clearance_level, 1) <= $max_clearance)
                UNWIND relationships(path) AS r
                WITH DISTINCT r
                WHERE NOT coalesce(r.superseded, false)
                RETURN r.id AS id, r.relation AS relation,
                       r.properties AS properties, r.agent_id AS agent_id,
                       startNode(r).id AS src, endNode(r).id AS tgt,
                       coalesce(r.utility_weight, 1.0) AS utility_weight
                """,
                node_id=node_id,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            edge_records = await edge_result.data()

        if not node_records:
            return GraphPayload()

        nodes = [self._record_to_node(rec) for rec in node_records]
        edges = [self._record_to_edge(rec, rec["src"], rec["tgt"]) for rec in edge_records]
        return GraphPayload(nodes=nodes, edges=edges)

    async def search_nodes(
        self,
        query: str,
        agent_id: str,
        limit: int = 10,
        max_clearance: int = 5,
    ) -> list[Node]:
        """Full-text label/type search for nodes belonging to an agent."""
        if not query:
            # Return all nodes (up to limit) when query is empty
            async with self._driver.session() as session:
                result = await session.run(
                    """
                    MATCH (n:SpaiderNode {agent_id: $agent_id})
                    WHERE coalesce(n.clearance_level, 1) <= $max_clearance
                      AND NOT coalesce(n.superseded, false)
                    RETURN n.id AS id, n.label AS label, n.type AS type,
                           properties(n) AS node_props
                    LIMIT $limit
                    """,
                    agent_id=agent_id,
                    limit=limit,
                    max_clearance=max_clearance,
                )
                records = await result.data()
            return [self._record_to_node(rec) for rec in records]

        # Build a Lucene prefix query so partial terms like "alic" match "Alice".
        # Special Lucene characters are not escaped here because user input goes
        # through a controlled API (not a public search bar), and Neo4j's FTS
        # parser is lenient.  Trailing * enables prefix matching.
        ft_query = f"{query}*"

        async with self._driver.session() as session:
            result = await session.run(
                """
                CALL db.index.fulltext.queryNodes("spaider_label_fulltext", $ft_query)
                YIELD node AS n, score
                WHERE n.agent_id = $agent_id
                  AND coalesce(n.clearance_level, 1) <= $max_clearance
                  AND coalesce(n.status, 'active') = 'active'
                  AND NOT coalesce(n.superseded, false)
                RETURN n.id AS id, n.label AS label, n.type AS type,
                       n.description AS description,
                       n.properties AS properties, n.embedding AS embedding,
                       n.agent_id AS agent_id
                ORDER BY score DESC
                LIMIT $limit
                """,
                ft_query=ft_query,
                agent_id=agent_id,
                max_clearance=max_clearance,
                limit=limit,
            )
            records = await result.data()
        return [self._record_to_node(rec) for rec in records]

    async def resolver_candidates(self, agent_id: str, labels: list[str], per_label: int = 25) -> list[Node]:
        """Existing nodes that could match any of ``labels``.

        Uses the full-text index with fuzzy terms, so cost follows the batch and
        not the size of the graph. Facts are excluded: they never deduplicate.
        """
        searches = [
            scoped(query, [agent_id])
            for query in (self._fuzzy_query(label) for label in dict.fromkeys(labels))
            if query
        ]
        if not searches:
            return []
        async with self._driver.session() as session:
            result = await session.run(
                """
                UNWIND $searches AS search
                CALL db.index.fulltext.queryNodes('spaider_label_fulltext', search, {limit: $k})
                YIELD node AS n
                WHERE n.agent_id = $agent_id AND coalesce(n.type, '') <> 'FACT' AND NOT n:SystemAgent
                WITH DISTINCT n
                RETURN n.id AS id, n.label AS label, n.type AS type, n.description AS description,
                       n.properties AS properties, n.agent_id AS agent_id, n.clearance_level AS clearance_level,
                       n.description_from AS description_from, n.properties_from AS properties_from
                """,
                searches=searches,
                k=per_label * 8,
                agent_id=agent_id,
            )
            records = await result.data()
        nodes = [self._record_to_node(record) for record in records]
        for node, record in zip(nodes, records):
            node.embedding = None
            node._text_origin = TextOrigin.read(record)
        return nodes

    @staticmethod
    def _fuzzy_query(label: str) -> Optional[str]:
        terms = [term.lower() for term in re.sub(r'[+\-&|!(){}\[\]^"~*?:\\/]', " ", label).split() if term]
        if not terms:
            return None
        clauses = [f"{term}~0.8" if len(term) > 3 else term for term in terms[:8]]
        joined = " AND ".join(clauses)
        return f"label:({joined}) OR aliases_text:({joined})"

    async def vector_search(
        self,
        embedding: list[float],
        agent_id: str,
        top_k: int = 10,
    ) -> list[Node]:
        """
        Find top-k semantically similar nodes using the Neo4j vector index.

        Pre-filter strategy (overfetch)
        ---------------------------------
        Neo4j 5.x ``db.index.vector.queryNodes`` has no native metadata
        pre-filter parameter — it always returns the *global* top-k ANN
        candidates across all tenants before any WHERE clause is applied.
        On a multi-tenant database the post-filter ``WHERE node.agent_id =
        $agent_id`` discards most candidates, leaving the caller with far
        fewer than ``top_k`` results.

        The fix: request ``top_k × _VECTOR_OVERFETCH_FACTOR`` candidates from
        the index (widening the ANN window), then filter by ``agent_id`` and
        ``LIMIT $top_k``.  The traversal is still fully index-backed — the
        extra candidates are evaluated in the ANN graph, not as a table scan.

        No fixed window is enough for a small KB next to a very large one, so
        when fewer than ``top_k`` rows survive the filter and the index had more
        to offer, the KB is searched exactly instead.

        Clearance filtering is intentionally absent here: this method is called
        concurrently with ``_get_agent_clearance()`` inside ``asyncio.gather``,
        so the clearance value is not yet known.  Callers (``retrieve_swarm_context``
        / ``retrieve_swarm_context_v2``) apply the Diplomat Protocol filter on
        the seed nodes before building the LLM context.

        Raises
        ------
        VectorIndexUnavailableError
            When the ``spaider_embedding`` index is missing.  Callers should
            surface this as HTTP 503 so the operator can recreate the index.
        """
        if not self.vector_index_available:
            raise VectorIndexUnavailableError(
                "Neo4j vector index 'spaider_embedding' is not available. "
                "Check /health for details."
            )

        candidate_k = top_k * _VECTOR_OVERFETCH_FACTOR

        async with self._driver.session() as session:
            result = await session.run(
                """
                CALL db.index.vector.queryNodes('spaider_embedding', $candidate_k, $embedding)
                YIELD node, score
                WHERE node.agent_id = $agent_id
                  AND NOT coalesce(node.superseded, false)
                  AND coalesce(node.status, 'active') = 'active'
                RETURN node.id AS id, node.label AS label, node.type AS type,
                       node.description AS description,
                       node.properties AS properties, node.embedding AS embedding,
                       node.agent_id AS agent_id,
                       node.clearance_level AS clearance_level, score
                ORDER BY score DESC
                LIMIT $top_k
                """,
                candidate_k=candidate_k,
                embedding=embedding,
                agent_id=agent_id,
                top_k=top_k,
            )
            records = await result.data()
            if len(records) < top_k and await window_was_full(session, "spaider_embedding", candidate_k, embedding):
                # Other KBs filled the candidate window.
                result = await session.run(
                    """
                    MATCH (node:SpaiderNode {agent_id: $agent_id})
                    WHERE size(node.embedding) = size($embedding)
                      AND NOT coalesce(node.superseded, false)
                      AND coalesce(node.status, 'active') = 'active'
                    WITH node, vector.similarity.cosine(node.embedding, $embedding) AS score
                    ORDER BY score DESC LIMIT $top_k
                    RETURN node.id AS id, node.label AS label, node.type AS type,
                           node.description AS description,
                           node.properties AS properties, node.embedding AS embedding,
                           node.agent_id AS agent_id,
                           node.clearance_level AS clearance_level, score
                    """,
                    agent_id=agent_id,
                    embedding=embedding,
                    top_k=top_k,
                )
                records = await result.data()
        return [self._record_to_node(rec) for rec in records]

    async def count_all_nodes(self, *, agent_ids: Optional[list[str]] = None, max_clearance: int = 5) -> int:
        """How many nodes ``get_all_agents_graph`` would return without a limit."""
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (n:SpaiderNode)
                WHERE ($agent_ids IS NULL OR n.agent_id IN $agent_ids)
                  AND coalesce(n.clearance_level, 1) <= $max_clearance AND NOT coalesce(n.superseded, false)
                RETURN count(n) AS total
                """,
                agent_ids=agent_ids, max_clearance=max_clearance,
            )
            record = await result.single()
        return record["total"] if record else 0

    async def get_all_agents_graph(
        self,
        limit: int = 2000,
        agent_ids: Optional[list[str]] = None,
        max_clearance: int = 5,
    ) -> GraphPayload:
        """
        Multiverse view: all SystemAgent cores + all SpaiderNodes + RELATION + BELONGS_TO_AGENT edges.
        Used by the /graph/multiverse endpoint and the 3D galaxy frontend.

        ``limit`` is for the nodes. Every edge between two of them is returned, and none to a node
        that is left out: it would say that the node exists, and break whoever draws the graph.
        Each SystemAgent core says in its properties how many nodes and edges there are without the limit.
        """
        async with self._driver.session() as session:
            # All SpaiderNodes (entity nodes)
            node_result = await session.run(
                """
                MATCH (n:SpaiderNode)
                WHERE ($agent_ids IS NULL OR n.agent_id IN $agent_ids)
                  AND coalesce(n.clearance_level, 1) <= $max_clearance
                  AND NOT coalesce(n.superseded, false)
                WITH n ORDER BY n.id LIMIT $limit
                RETURN elementId(n) AS element, n.id AS id, n.label AS label, n.type AS type,
                       n.description AS description,
                       n.properties AS properties, n.agent_id AS agent_id
                """,
                limit=limit,
                agent_ids=agent_ids,
                max_clearance=max_clearance,
            )
            node_records = await node_result.data()
            shown = [record.get("element") for record in node_records]

            # SystemAgent gravity-centre nodes
            agent_result = await session.run(
                """
                MATCH (a:SystemAgent)
                WHERE $agent_ids IS NULL OR a.agent_id IN $agent_ids
                RETURN a.agent_id AS id,
                       coalesce(a.name, a.agent_id) AS label,
                       a.agent_id AS agent_id,
                       COUNT {
                           MATCH (n:SpaiderNode {agent_id: a.agent_id})
                           WHERE coalesce(n.clearance_level, 1) <= $max_clearance AND NOT coalesce(n.superseded, false)
                       } AS node_count,
                       COUNT {
                           MATCH (x:SpaiderNode {agent_id: a.agent_id})
                                 -[r:RELATION]->(y:SpaiderNode {agent_id: a.agent_id})
                           WHERE coalesce(x.clearance_level, 1) <= $max_clearance
                             AND coalesce(y.clearance_level, 1) <= $max_clearance
                             AND NOT coalesce(x.superseded, false) AND NOT coalesce(y.superseded, false)
                             AND NOT coalesce(r.superseded, false)
                       } AS edge_count
                """,
                agent_ids=agent_ids,
                max_clearance=max_clearance,
            )
            agent_records = await agent_result.data()

            # RELATION edges between SpaiderNodes
            edge_result = await session.run(
                """
                MATCH (a:SpaiderNode)-[r:RELATION]->(b:SpaiderNode)
                WHERE elementId(a) IN $shown AND elementId(b) IN $shown AND NOT coalesce(r.superseded, false)
                RETURN r.id AS id, r.relation AS relation,
                       r.properties AS properties, r.agent_id AS agent_id,
                       a.id AS src, b.id AS tgt,
                       coalesce(r.utility_weight, 1.0) AS utility_weight
                """,
                shown=shown,
            )
            edge_records = await edge_result.data()

            # BELONGS_TO_AGENT edges (SpaiderNode → SystemAgent)
            bta_result = await session.run(
                """
                MATCH (n:SpaiderNode)-[:BELONGS_TO_AGENT]->(a:SystemAgent)
                WHERE elementId(n) IN $shown AND ($agent_ids IS NULL OR a.agent_id IN $agent_ids)
                RETURN n.id + '__bta__' + a.agent_id AS id,
                       n.id AS src, a.agent_id AS tgt, n.agent_id AS agent_id
                """,
                shown=shown,
                agent_ids=agent_ids,
            )
            bta_records = await bta_result.data()

            # SHARES_KNOWLEDGE_WITH edges (SystemAgent → SystemAgent synaptic bridges)
            skw_result = await session.run(
                """
                MATCH (a:SystemAgent)-[r:SHARES_KNOWLEDGE_WITH]->(b:SystemAgent)
                WHERE $agent_ids IS NULL OR a.agent_id IN $agent_ids AND b.agent_id IN $agent_ids
                RETURN a.agent_id + '__skw__' + b.agent_id AS id,
                       a.agent_id AS src, b.agent_id AS tgt
                """,
                agent_ids=agent_ids,
            )
            skw_records = await skw_result.data()

        # Build node list — SpaiderNodes first, then SystemAgent cores
        nodes: list[Node] = [self._record_to_node(rec) for rec in node_records]
        for rec in agent_records:
            nodes.append(Node(
                id=rec["id"],
                label=rec["label"],
                type="agent_core",
                # All of it, however little of it is sent.
                properties={name: rec[name] for name in ("node_count", "edge_count") if name in rec},
                agent_id=rec["agent_id"],
            ))

        # Build edge list — RELATION edges, then BELONGS_TO_AGENT, then SHARES_KNOWLEDGE_WITH
        edges: list[Edge] = [
            self._record_to_edge(rec, rec["src"], rec["tgt"])
            for rec in edge_records
        ]
        for rec in bta_records:
            edges.append(Edge(
                id=rec["id"],
                source_id=rec["src"],
                target_id=rec["tgt"],
                relation="BELONGS_TO_AGENT",
                properties={},
                agent_id=None,
            ))
        for rec in skw_records:
            edges.append(Edge(
                id=rec["id"],
                source_id=rec["src"],
                target_id=rec["tgt"],
                relation="SHARES_KNOWLEDGE_WITH",
                properties={},
                agent_id=None,
            ))

        logger.info(
            "get_all_agents_graph | nodes=%d (cores=%d) edges=%d (bta=%d skw=%d)",
            len(nodes), len(agent_records), len(edges),
            len(bta_records), len(skw_records),
        )
        return GraphPayload(nodes=nodes, edges=edges)

    # ------------------------------------------------------------------
    # Delete (GDPR killswitch)
    # ------------------------------------------------------------------

    async def delete_node_cascade(self, node_id: str, agent_id: Optional[str] = None) -> DeleteResult:
        """DETACH DELETE a single node and all its relationships."""
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (n:SpaiderNode {id: $node_id})
                WHERE $agent_id IS NULL OR n.agent_id = $agent_id
                OPTIONAL MATCH (n)-[r]-()
                WITH n, count(r) AS edge_count
                OPTIONAL MATCH (v:NodeVersion {original_id: n.id, agent_id: n.agent_id})
                WITH n, edge_count, collect(v) AS versions
                FOREACH (v IN versions | DETACH DELETE v)
                DETACH DELETE n
                RETURN edge_count
                """,
                node_id=node_id,
                agent_id=agent_id,
            )
            record = await result.single()
        deleted_edges = record["edge_count"] if record else 0
        logger.info("delete_node_cascade | node_id=%s edges_deleted=%d", node_id, deleted_edges)
        return DeleteResult(deleted_nodes=1, deleted_edges=deleted_edges)

    async def delete_agent_graph(self, agent_id: str) -> DeleteResult:
        """GDPR killswitch: delete all agent data, including SystemAgent core."""
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (n:SpaiderNode {agent_id: $agent_id})
                OPTIONAL MATCH (n)-[r]-()
                WITH collect(DISTINCT n) AS nodes, count(DISTINCT r) AS edge_count
                FOREACH (n IN nodes | DETACH DELETE n)
                WITH size(nodes) AS node_count, edge_count
                OPTIONAL MATCH (a:SystemAgent {agent_id: $agent_id})
                WITH node_count, edge_count, collect(a) AS cores
                FOREACH (a IN cores | DETACH DELETE a)
                RETURN node_count, edge_count
                """,
                agent_id=agent_id,
            )
            record = await result.single()
        deleted_nodes = record["node_count"] if record else 0
        deleted_edges = record["edge_count"] if record else 0
        logger.info(
            "delete_agent_graph | agent_id=%s nodes=%d edges=%d",
            agent_id, deleted_nodes, deleted_edges,
        )
        return DeleteResult(deleted_nodes=deleted_nodes, deleted_edges=deleted_edges)

    # ------------------------------------------------------------------
    # Analytics
    # ------------------------------------------------------------------

    async def get_graph_stats(self, agent_id: str, max_clearance: int = 5) -> dict:
        """Return node count, edge count, and type distribution for an agent."""
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (n:SpaiderNode {agent_id: $agent_id})
                WHERE coalesce(n.clearance_level, 1) <= $max_clearance AND NOT coalesce(n.superseded, false)
                WITH count(n) AS node_count,
                     collect(DISTINCT n.type) AS node_types
                OPTIONAL MATCH (a:SpaiderNode {agent_id: $agent_id})-[r:RELATION]->(b:SpaiderNode {agent_id: $agent_id})
                WHERE coalesce(a.clearance_level, 1) <= $max_clearance
                  AND coalesce(b.clearance_level, 1) <= $max_clearance
                  AND NOT coalesce(a.superseded, false) AND NOT coalesce(b.superseded, false)
                  AND NOT coalesce(r.superseded, false)
                RETURN node_count, node_types, count(r) AS edge_count
                """,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            record = await result.single()
        if not record:
            return {"node_count": 0, "edge_count": 0, "node_types": []}
        return {
            "node_count": record["node_count"],
            "edge_count": record["edge_count"],
            "node_types": record["node_types"],
        }

    async def get_type_counts(self, agent_id: str, max_clearance: int = 5) -> dict:
        """How many nodes of each type and edges of each relation the caller may see. Retired ones do not count."""
        async with self._driver.session() as session:
            node_result = await session.run(
                """
                MATCH (n:SpaiderNode {agent_id: $agent_id})
                WHERE coalesce(n.clearance_level, 1) <= $max_clearance AND NOT coalesce(n.superseded, false)
                RETURN coalesce(n.type, 'unknown') AS name, count(n) AS total
                """,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            nodes = await node_result.data()
            edge_result = await session.run(
                """
                MATCH (a:SpaiderNode {agent_id: $agent_id})-[r:RELATION]->(b:SpaiderNode {agent_id: $agent_id})
                WHERE coalesce(a.clearance_level, 1) <= $max_clearance
                  AND coalesce(b.clearance_level, 1) <= $max_clearance
                  AND NOT coalesce(a.superseded, false) AND NOT coalesce(b.superseded, false)
                  AND NOT coalesce(r.superseded, false)
                RETURN coalesce(r.relation, 'unknown') AS name, count(r) AS total
                """,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            edges = await edge_result.data()
        return {
            "node_types": {row["name"]: row["total"] for row in nodes},
            "relation_types": {row["name"]: row["total"] for row in edges},
        }

    async def get_schema(self, agent_id: str, max_clearance: int = 5) -> dict:
        """Return all node types and edge relation types for an agent."""
        async with self._driver.session() as session:
            node_result = await session.run(
                """
                MATCH (n:SpaiderNode {agent_id: $agent_id})
                WHERE coalesce(n.clearance_level, 1) <= $max_clearance
                RETURN DISTINCT n.type AS node_type
                """,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            node_records = await node_result.data()

            edge_result = await session.run(
                """
                MATCH (a:SpaiderNode {agent_id: $agent_id})-[r:RELATION]->(b:SpaiderNode {agent_id: $agent_id})
                WHERE coalesce(a.clearance_level, 1) <= $max_clearance
                  AND coalesce(b.clearance_level, 1) <= $max_clearance
                RETURN DISTINCT r.relation AS relation_type
                """,
                agent_id=agent_id,
                max_clearance=max_clearance,
            )
            edge_records = await edge_result.data()

        return {
            "node_types": [rec["node_type"] for rec in node_records],
            "relation_types": [rec["relation_type"] for rec in edge_records],
        }

    # ------------------------------------------------------------------
    # Atomic Leasing — Stigmergic Swarm Concurrency Control
    # ------------------------------------------------------------------

    async def claim_node_for_agent(
        self,
        node_id: str,
        agent_id: str,
        lease_duration_sec: int = 30,
        kb_id: Optional[str] = None,
    ) -> bool:
        """
        Attempt to acquire an exclusive lease on a SpaiderNode.

        The Atomic Lock
        ---------------
        A single Cypher statement acts as a compare-and-set (CAS) operation:

          MATCH the node
          WHERE it is unclaimed  (claimed_by IS NULL)
             OR its lease has expired (lease_expires < datetime())
          SET claimed_by = agent_id
              lease_expires = now + duration({seconds: lease_duration_sec})
          RETURN COUNT(n) > 0 AS claimed_successfully

        Because Neo4j evaluates the WHERE filter and the SET in the same
        logical step for each matched row, no two concurrent transactions
        can both pass the WHERE guard for the same node.  The second writer
        sees the first writer's SET on retry and finds ``claimed_by IS NOT NULL``
        with a future ``lease_expires`` — WHERE returns no rows — claim fails.

        This prevents "Ghost Work": two swarm workers processing the same
        node simultaneously.

        Lease expiry safety
        -------------------
        If a worker claims a node and crashes before calling
        ``release_node_claim()``, the lease automatically expires after
        ``lease_duration_sec`` seconds.  The next worker that runs the
        same query will find ``lease_expires < datetime()`` and acquire
        the lease cleanly — no manual intervention required.

        Parameters
        ----------
        node_id:
            UUID of the SpaiderNode (``n.id``).
        agent_id:
            Identifier of the agent requesting the lease.
        lease_duration_sec:
            How long the lease is valid.  Callers should set this to a
            realistic upper bound for their work + a safety margin.

        Returns
        -------
        bool
            ``True``  — lease acquired; caller may proceed.
            ``False`` — node is held by another agent; caller must back off.
        """
        # The WHERE clause is the lock gate:
        #   • n.claimed_by IS NULL  → node is free
        #   • n.lease_expires < datetime() → previous lease expired (crashed worker)
        # COUNT(n) aggregation always returns exactly one row (0 or 1),
        # so result.single() is always non-None.
        _CLAIM_CYPHER = """
        MATCH (n:SpaiderNode {id: $node_id})
        WHERE ($kb_id IS NULL OR n.agent_id = $kb_id)
          AND (n.claimed_by IS NULL OR n.lease_expires < datetime())
        SET n.claimed_by    = $agent_id,
            n.lease_expires = datetime() + duration({seconds: $lease_duration_sec})
        RETURN COUNT(n) > 0 AS claimed_successfully
        """
        try:
            async with self._driver.session() as session:
                result = await session.run(
                    _CLAIM_CYPHER,
                    node_id=node_id,
                    kb_id=kb_id,
                    agent_id=agent_id,
                    lease_duration_sec=lease_duration_sec,
                )
                record = await result.single()
                # record is always returned (COUNT aggregation), never None.
                claimed: bool = bool(record["claimed_successfully"]) if record else False

            if claimed:
                logger.info(
                    "AtomicLease | ACQUIRED node=%s agent=%s lease=%ds",
                    node_id, agent_id, lease_duration_sec,
                )
            else:
                logger.debug(
                    "AtomicLease | CONTENDED node=%s agent=%s — held by another worker",
                    node_id, agent_id,
                )
            return claimed

        except Exception as exc:
            logger.error(
                "AtomicLease | claim FAILED for node=%s agent=%s: %s",
                node_id, agent_id, exc,
            )
            # Treat a Neo4j error as a failed claim — the caller must not
            # proceed without a confirmed lock.
            return False

    async def release_node_claim(
        self,
        node_id: str,
        agent_id: str,
        kb_id: Optional[str] = None,
    ) -> None:
        """
        Release a previously acquired lease.

        Only removes the claim if the requesting ``agent_id`` currently holds
        it.  This prevents Agent B from accidentally releasing Agent A's lock
        (e.g. when a slow duplicate event arrives after the first worker
        already finished and a new worker claimed the node).

        Called by the swarm worker after successful processing AND XACK.
        Also called on worker shutdown for any nodes still held.

        Parameters
        ----------
        node_id:
            UUID of the SpaiderNode.
        agent_id:
            Must match the ``claimed_by`` value set during ``claim_node_for_agent``.
            No-op (and no error) if the node is not currently held by this agent.
        """
        _RELEASE_CYPHER = """
        MATCH (n:SpaiderNode {id: $node_id, claimed_by: $agent_id})
        WHERE $kb_id IS NULL OR n.agent_id = $kb_id
        REMOVE n.claimed_by, n.lease_expires
        """
        try:
            async with self._driver.session() as session:
                result = await session.run(
                    _RELEASE_CYPHER,
                    node_id=node_id,
                    agent_id=agent_id,
                    kb_id=kb_id,
                )
                await result.consume()
                # Any matched row means we removed the properties — log accordingly.
                logger.debug(
                    "AtomicLease | RELEASED node=%s agent=%s",
                    node_id, agent_id,
                )
        except Exception as exc:
            logger.error(
                "AtomicLease | release FAILED for node=%s agent=%s: %s",
                node_id, agent_id, exc,
            )
            # Non-fatal: the lease will expire on its own via lease_expires.

    # -------------------------------------------------------------------------
    # Episodic Memory
    # -------------------------------------------------------------------------

    async def delete_agent_interactions(self, agent_id: str) -> int:
        """
        Hard-delete every InteractionNode that belongs to *agent_id*.

        Uses ``DETACH DELETE`` so all outgoing and incoming relationships
        (``BELONGS_TO_AGENT``, ``INFORMED_BY``) are removed automatically.
        SpaiderNodes are never touched.

        Returns the number of InteractionNodes deleted.
        """
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (i:InteractionNode {agent_id: $agent_id})
                WITH count(i) AS total, collect(i) AS to_delete
                FOREACH (i IN to_delete | DETACH DELETE i)
                RETURN total AS deleted_count
                """,
                agent_id=agent_id,
            )
            record = await result.single()

        deleted = record["deleted_count"] if record else 0
        logger.info(
            "delete_agent_interactions | agent=%s deleted=%d",
            agent_id, deleted,
        )
        return deleted

    async def export_agent_graph(self, agent_id: str) -> dict:
        """
        Return a complete export payload for *agent_id*:

          - All SpaiderNodes and RELATION edges (knowledge graph).
          - All InteractionNodes with ``source_node_ids`` reconstructed from
            INFORMED_BY edges (episodic memory).
          - All INFORMED_BY edge pairs for relational fidelity.

        Three Cypher queries run concurrently (asyncio.gather) in separate
        sessions to minimise round-trip latency.
        """
        import asyncio as _asyncio
        from datetime import datetime, timezone

        async def _fetch_spaider_nodes() -> list[dict]:
            async with self._driver.session() as session:
                result = await session.run(
                    """
                    MATCH (n:SpaiderNode {agent_id: $agent_id})
                    RETURN n.id          AS id,
                           n.label       AS label,
                           n.type        AS type,
                           n.description AS description,
                           n.properties  AS properties,
                           n.agent_id    AS agent_id,
                           n.created_at  AS created_at
                    ORDER BY n.created_at
                    """,
                    agent_id=agent_id,
                )
                return await result.data()

        async def _fetch_spaider_edges() -> list[dict]:
            async with self._driver.session() as session:
                result = await session.run(
                    """
                    MATCH (a:SpaiderNode {agent_id: $agent_id})
                          -[r:RELATION]->
                          (b:SpaiderNode {agent_id: $agent_id})
                    RETURN r.id                              AS id,
                           a.id                             AS source_id,
                           b.id                             AS target_id,
                           r.relation                       AS relation,
                           r.properties                     AS properties,
                           r.agent_id                       AS agent_id,
                           coalesce(r.utility_weight, 1.0)  AS utility_weight
                    """,
                    agent_id=agent_id,
                )
                return await result.data()

        async def _fetch_interactions() -> tuple[list[dict], list[dict]]:
            """
            Returns (interaction_node_rows, informed_by_edge_rows).
            A single session, two queries — INFORMED_BY edges are fetched
            separately so InteractionNodes without sources are not filtered out.
            """
            async with self._driver.session() as session:
                i_result = await session.run(
                    """
                    MATCH (i:InteractionNode {agent_id: $agent_id})
                    OPTIONAL MATCH (i)-[:INFORMED_BY]->(n:SpaiderNode)
                    WITH i, collect(n.id) AS source_node_ids
                    RETURN i.id             AS id,
                           i.session_id     AS session_id,
                           i.question       AS question,
                           i.answer_summary AS answer_summary,
                           toString(i.timestamp) AS timestamp,
                           i.agent_id       AS agent_id,
                           source_node_ids
                    ORDER BY i.timestamp
                    """,
                    agent_id=agent_id,
                )
                i_rows = await i_result.data()

                e_result = await session.run(
                    """
                    MATCH (i:InteractionNode {agent_id: $agent_id})
                          -[:INFORMED_BY]->(n:SpaiderNode)
                    RETURN i.id AS interaction_node_id,
                           n.id AS spaider_node_id
                    """,
                    agent_id=agent_id,
                )
                e_rows = await e_result.data()

            return i_rows, e_rows

        node_rows, edge_rows, (i_rows, ie_rows) = await _asyncio.gather(
            _fetch_spaider_nodes(),
            _fetch_spaider_edges(),
            _fetch_interactions(),
        )

        return {
            "agent_id":               agent_id,
            "exported_at":            datetime.now(timezone.utc).isoformat(),
            "spaider_node_count":     len(node_rows),
            "spaider_edge_count":     len(edge_rows),
            "interaction_node_count": len(i_rows),
            "informed_by_edge_count": len(ie_rows),
            "spaider_nodes":          node_rows,
            "spaider_edges":          edge_rows,
            "interaction_nodes":      i_rows,
            "informed_by_edges":      ie_rows,
        }

    async def record_interaction(
        self,
        agent_id: str,
        session_id: str,
        question: str,
        answer_summary: str,
        source_node_ids: list[str],
        source_agent_ids: Optional[list[str]] = None,
    ) -> None:
        """
        Persist an InteractionNode and its relationships to Neo4j.

        Graph topology written in a single atomic transaction:

          (InteractionNode)-[:BELONGS_TO_AGENT]->(SystemAgent)
          (InteractionNode)-[:INFORMED_BY]------>(SpaiderNode)  × len(source_node_ids)

        Privacy / size constraints (enforced here as the final safety net):
          question       truncated to 200 characters
          answer_summary truncated to 500 characters

        The method is designed to run as a Fire-and-Forget background task
        and therefore swallows all exceptions — a failed memory write must
        never surface to the caller.

        Parameters
        ----------
        agent_id:
            ID of the owning agent (must have a SystemAgent node in Neo4j).
        session_id:
            Client-supplied session identifier for grouping related turns.
        question:
            Raw user question (truncated before persistence).
        answer_summary:
            Full LLM answer (truncated before persistence).
        source_node_ids:
            IDs of the SpaiderNodes whose content informed the answer.
        """
        node_id   = str(uuid.uuid4())
        timestamp = datetime.now(timezone.utc).isoformat()

        # Privacy-safe truncation — enforced regardless of caller
        q = question[:200]
        a = answer_summary[:500]
        ids: list[str] = source_node_ids or []

        _CREATE_INTERACTION = """
        MATCH (agent:SystemAgent {agent_id: $agent_id})
        CREATE (i:InteractionNode {
            id:             $id,
            session_id:     $session_id,
            question:       $question,
            answer_summary: $answer_summary,
            timestamp:      datetime($timestamp),
            agent_id:       $agent_id
        })-[:BELONGS_TO_AGENT]->(agent)
        """

        _CREATE_INFORMED_BY = """
        MATCH (i:InteractionNode {id: $id})
        UNWIND $source_node_ids AS source_id
        MATCH (n:SpaiderNode {id: source_id})
        WHERE n.agent_id IN $kbs
        CREATE (i)-[:INFORMED_BY]->(n)
        """

        try:
            async def _write(tx) -> None:
                await tx.run(
                    _CREATE_INTERACTION,
                    id=node_id,
                    session_id=session_id,
                    question=q,
                    answer_summary=a,
                    timestamp=timestamp,
                    agent_id=agent_id,
                )
                if ids:
                    await tx.run(
                        _CREATE_INFORMED_BY,
                        id=node_id,
                        source_node_ids=ids,
                        kbs=[agent_id, *(source_agent_ids or [])],
                    )

            async with self._driver.session() as session:
                await session.execute_write(_write)

            logger.debug(
                "record_interaction | agent=%s session=%s sources=%d",
                agent_id, session_id, len(ids),
            )

        except Exception as exc:
            # Background task — log and swallow; never propagate to the caller.
            logger.warning(
                "record_interaction failed (non-fatal) | agent=%s: %s",
                agent_id, exc,
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_properties(raw) -> dict:
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                return {}
        if isinstance(raw, dict):
            return raw
        return {}

    @staticmethod
    def _record_to_node(n: dict) -> Node:
        node_props = n.get("node_props") if isinstance(n.get("node_props"), dict) else {}
        raw_properties = n.get("properties", node_props.get("properties", {}))
        props = GraphService._parse_properties(raw_properties)

        # Surface clearance_level into properties so callers can filter without
        # a separate database round-trip.
        cl = n.get("clearance_level", node_props.get("clearance_level"))
        if cl is not None:
            props["clearance_level"] = int(cl)

        return Node(
            id=n.get("id", node_props.get("id", str(uuid.uuid4()))),
            label=n.get("label", node_props.get("label", "")),
            type=n.get("type", node_props.get("type", "Other")),
            description=n.get("description", node_props.get("description")),
            properties=props,
            embedding=n.get("embedding", node_props.get("embedding")),
            agent_id=n.get("agent_id", node_props.get("agent_id")),
            superseded=bool(n.get("superseded", node_props.get("superseded"))),
        )

    @staticmethod
    def _record_to_edge(r: dict, src_id: str, tgt_id: str) -> Edge:
        # Use `or` rather than dict-get defaults: legacy edges can carry an
        # explicit NULL id/relation/properties (the key is present with value
        # None), which a `.get(key, default)` would pass straight through and
        # fail Edge validation — this surfaced as a 500 on the multiverse view.
        return Edge(
            id=r.get("id") or str(uuid.uuid4()),
            source_id=src_id,
            target_id=tgt_id,
            relation=r.get("relation") or "RELATED_TO",
            properties=GraphService._parse_properties(r.get("properties") or {}),
            agent_id=r.get("agent_id"),
            utility_weight=float(r.get("utility_weight") or 1.0),
        )
