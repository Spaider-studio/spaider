"""
The one path knowledge takes into the graph.

Text:    episode -> extraction -> FACT node -> stamp KB -> resolve
Payload (image, BYOV):                         stamp KB -> resolve
Both then commit: write -> mark episode -> supersession -> cache generation.

Routes, the Kafka consumer, the in-process job queue and MCP all come through
here, so a step added once applies everywhere. The episode is written before
any LLM call: if extraction fails or the provider is down the raw observation
is still stored, with status ``new``, and the sleep cycle can pick it up later.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from app.core.authorship import Author, Origin, may_change, refuse_unreviewed
from app.core.jobs import get_job_queue, spawn
from app.core.kb_lock import kb_write_lock
from app.core.kv import bump_cache_generation
from app.core.secret_guard import refuse_secrets
from app.core.throttled_log import warn_throttled
from app.lib.outage import KEPT, Outage, outage
from app.models.schemas import Edge, GraphPayload, Node
from app.services.changes import WRITE, ChangeLog
from app.services.compressor import ExtractionError
from app.services.episode_store import EpisodeInput, EpisodeStore
from app.services.evidence import keep_what_was_said
from app.services.retirement import fact_label, restate_episode
from app.services.supersession import is_comparable, resolve_supersession
from app.services.wording import named_thing

logger = logging.getLogger(__name__)

Progress = Callable[[str], Awaitable[None]]

INGEST_JOB = "ingest_text"


@dataclass
class Prepared:
    """Ready to write: resolved and stamped with its KB."""

    agent_id: str
    payload: GraphPayload
    episode_id: Optional[str] = None
    clearance: int = 1
    # Set for an approved proposal, which can be undone.
    proposal_id: Optional[str] = None


@dataclass
class IngestOutcome:
    payload: GraphPayload
    result: object


def _names(label: str, thing: str) -> bool:
    """Whether an extracted label already stands for ``thing``: "Umbra" for "Projekts Umbra", not "service"."""
    a, b = label.lower(), thing.lower()
    if a == b or b in (f"{a}s", f"{a}es"):
        return True
    shorter = min(label, thing, key=len)
    return (a.endswith(f" {b}") or b.endswith(f" {a}")) and shorter != shorter.lower()


def _add_what_it_is_about(payload: GraphPayload, text: str) -> None:
    """Add the thing a plain statement is about if extraction left it out.

    From "The owner of the billing service is Team Heron" small models return
    only the team, and nothing would connect the fact to the service.
    """
    thing = named_thing(text) if is_comparable(text) else None
    if thing and not any(_names(node.label, thing) for node in payload.nodes):
        node = Node(label=thing, type="CONCEPT")
        node._exact_only = True
        payload.nodes.append(node)


def attach_fact_node(payload: GraphPayload, text: str, source: Optional[str]) -> None:
    """Keep the verbatim text as a FACT node that MENTIONS every extracted entity.

    Attached even when extraction found nothing. Terse facts often yield an
    empty payload, and dropping them would lose the fact for good.
    """
    if not text or not text.strip():
        return
    _add_what_it_is_about(payload, text)
    fact_source = source or "ingest_text_sync"
    fact_node = Node(
        label=fact_label(text),
        type="FACT",
        description=text,
        properties={"source": fact_source},
    )
    fact_edges = [
        Edge(source_id=fact_node.id, target_id=entity.id, relation="MENTIONS", properties={"source": fact_source})
        for entity in payload.nodes
    ]
    payload.nodes.append(fact_node)
    payload.edges.extend(fact_edges)


def _trace_summary(event: str, data: dict) -> str:
    summaries = {
        "ingest_queued": "Ingest request was accepted and placed on the queue for background extraction.",
        "ingest_received": "Ingest pipeline started: text will be extracted into entities and relationships.",
        "graph_mutation": "Extracted entities were merged into the knowledge graph using KB-scoped upserts.",
        "ingest_failed": "Ingest pipeline failed; see metadata/error fields for root cause.",
    }
    if event.lower() == "ingest_completed":
        nodes, edges = data.get("nodes_total"), data.get("edges_total")
        return f"Ingest pipeline finished successfully (nodes={nodes}, edges={edges})."
    return summaries.get(event.lower(), "Replay audit event captured for deterministic workflow reconstruction.")


def fire_replay_event(
    workflow_id: str,
    agent_id: str,
    event_type: str,
    payload: dict,
    graph_state_hash: Optional[str] = None,
) -> None:
    """Record a replay event in the background. Replay is never allowed to fail an ingest."""

    async def _emit() -> None:
        try:
            from app.api.v1.replay import get_replay_service

            service = await get_replay_service()
            if service is None:
                warn_throttled(
                    logger,
                    "replay_event",
                    "Audit event %s was not recorded: the audit service is not available",
                    event_type,
                )
                return
            body = dict(payload or {})
            if not str(body.get("trace_summary", "")).strip():
                body["trace_summary"] = _trace_summary(event_type, body)
            await service.record_event(
                workflow_id=workflow_id,
                agent_id=agent_id,
                event_type=event_type,
                payload=body,
                graph_state_hash=graph_state_hash,
            )
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            warn_throttled(logger, "replay_event", "Audit event %s was not recorded: %s", event_type, exc)

    try:
        spawn(_emit())
    except RuntimeError:
        pass  # no running loop


async def _bump(agent_id: str) -> None:
    try:
        await bump_cache_generation(agent_id)
    except Exception as exc:  # noqa: BLE001 — a stale cache entry expires on its own
        logger.warning("Cache generation not bumped for %s: %s", agent_id, type(exc).__name__)


def _episode_key(agent_id: str, text: str, source: Optional[str]) -> str:
    return hashlib.sha256(f"{agent_id}\0{source or ''}\0{text}".encode()).hexdigest()


class IngestPipeline:
    def __init__(self, graph, compressor=None, resolver=None) -> None:
        self._graph = graph
        self._compressor = compressor
        self._resolver = resolver

    # ── Preparation ───────────────────────────────────────────────────────

    async def _record_episode(
        self, agent_id: str, text: str, source: Optional[str], author: Optional[Author], proposal_id: Optional[str],
        *, required: bool = False,
    ) -> Optional[str]:
        episode = EpisodeInput(
            content=text,
            kind="ingest",
            source=source,
            # An approval has an episode of its own, so undoing it cannot take
            # away what someone else ingested in the same words.
            idempotency_key=f"proposal:{proposal_id}" if proposal_id else _episode_key(agent_id, text, source),
            author=author,
        )
        store = EpisodeStore(self._graph._driver)
        if proposal_id:
            return (await store.write_approved(agent_id, [episode], proposal_id))[0]["id"]
        try:
            return (await store.write_batch(agent_id, [episode]))[0]["id"]
        except Exception as exc:  # noqa: BLE001
            if required:
                raise
            # The graph write still carries the fact, so this must not stop ingest.
            logger.warning("Episode not recorded for %s: %s", agent_id, type(exc).__name__)
            return None

    async def prepare_text(
        self,
        agent_id: str,
        text: str,
        *,
        source: Optional[str] = None,
        context: Optional[dict] = None,
        caller_context: str = "api",
        on_progress: Optional[Progress] = None,
        episode_id: Optional[str] = None,
        clearance: int = 1,
        author: Optional[Author] = None,
    ) -> Prepared:
        """``episode_id`` is set when sleep extracts an episode that already exists."""
        payload, episode_id = await self._extract(agent_id, text, source, context, on_progress, episode_id, author)
        prepared = await self.prepare_payload(
            agent_id, payload, caller_context=caller_context, episode_id=episode_id, author=author
        )
        prepared.clearance = clearance
        return prepared

    async def _extract(
        self,
        agent_id: str,
        text: str,
        source: Optional[str],
        context: Optional[dict],
        on_progress: Optional[Progress],
        episode_id: Optional[str] = None,
        author: Optional[Author] = None,
        proposal_id: Optional[str] = None,
    ) -> tuple[GraphPayload, Optional[str]]:
        """Everything before the write lock: the LLM call must not block other writers."""
        refuse_unreviewed(author)
        if episode_id is None:
            # Whichever way it came. What sleep extracts was stored before.
            refuse_secrets(text)
            episode_id = await self._record_episode(agent_id, text, source, author, proposal_id)
        try:
            payload = await self._compressor.extract(
                text=text, context=context if context is not None else ({"source": source} if source else None)
            )
        except ExtractionError as exc:
            away = outage(exc)
            if away is None or episode_id is None or proposal_id:
                raise
            said = f"{away} {KEPT}"
            raise ExtractionError(said, attempts=exc.attempts, last_error=said) from Outage(said)
        keep_what_was_said(payload, text)
        if on_progress:
            await on_progress(f"Extracted {len(payload.nodes)} entities — resolving duplicates…")
        attach_fact_node(payload, text, source)
        return payload, episode_id

    async def prepare_payload(
        self,
        agent_id: str,
        payload: GraphPayload,
        *,
        caller_context: str = "api",
        episode_id: Optional[str] = None,
        author: Optional[Author] = None,
    ) -> Prepared:
        refuse_unreviewed(author)
        for node in payload.nodes:
            node.agent_id = agent_id
        for edge in payload.edges:
            edge.agent_id = agent_id
        resolved = await self._resolver.resolve(payload, agent_id, self._graph, caller_context=caller_context)
        if author is not None:
            await self.keep_protected(agent_id, resolved, author)
        resolved._origin = Origin(author=author, episode_id=episode_id)
        return Prepared(agent_id=agent_id, payload=resolved, episode_id=episode_id)

    async def keep_protected(self, agent_id: str, payload: GraphPayload, author: Author) -> None:
        """Drop updates to existing items that ``author`` may not make.

        A write is a MERGE by id, so without this a contributor could replace any
        fact by naming its id, or a skill that agents follow, or read a node above
        their clearance from the merged result. Other entities stay open to
        everyone who may write, and new statements may still connect to a
        protected node.
        """
        async with self._graph._driver.session() as session:
            result = await session.run(
                """
                MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $nodes
                RETURN n.id AS id, 'node' AS kind, n.author_id AS written_by,
                       n.type IN ['FACT', 'SKILL', 'LESSON'] AS statement, coalesce(n.clearance_level, 1) AS clearance
                UNION ALL
                UNWIND $edges AS edge_id
                MATCH (a)-[r:RELATION {id: edge_id, agent_id: $kb}]->(b)
                RETURN r.id AS id, 'edge' AS kind, r.author_id AS written_by, true AS statement,
                       CASE WHEN coalesce(a.clearance_level, 1) > coalesce(b.clearance_level, 1)
                            THEN coalesce(a.clearance_level, 1) ELSE coalesce(b.clearance_level, 1) END AS clearance
                """,
                kb=agent_id,
                nodes=[node.id for node in payload.nodes],
                edges=[edge.id for edge in payload.edges],
            )
            existing = await result.data()
        protected = {
            (row["kind"], row["id"])
            for row in existing
            if row["clearance"] > author.clearance or (row["statement"] and not may_change(author, row["written_by"]))
        }
        if protected:
            logger.info("Kept %d existing item(s) in %s that %s may not change", len(protected), agent_id, author.id)
            payload.nodes = [node for node in payload.nodes if ("node", node.id) not in protected]
            payload.edges = [edge for edge in payload.edges if ("edge", edge.id) not in protected]

    # ── Commit ────────────────────────────────────────────────────────────

    async def commit(self, prepared: Prepared, *, workflow_id: Optional[str] = None):
        if prepared.proposal_id:
            result = await self._write_recorded(prepared)
        else:
            result = await self._graph.write_graph(prepared.payload, prepared.agent_id)
        await self._finish(prepared, result, workflow_id)
        return result

    async def _write_recorded(self, prepared: Prepared):
        """Write, and record what changed so that the approval can be undone."""
        log = ChangeLog(prepared.agent_id, prepared.proposal_id, WRITE)
        async with self._graph._driver.session() as session:
            await log.touch(session, "node", [node.id for node in prepared.payload.nodes])
            await log.touch(session, "edge", [edge.id for edge in prepared.payload.edges])
        result = await self._graph.write_graph(prepared.payload, prepared.agent_id)
        async with self._graph._driver.session() as session:
            await log.save(session)
        return result

    async def commit_many(self, items: list[Prepared]):
        """Write several in one transaction; all land or none do."""
        result = await self._graph.write_graph_batch([(item.payload, item.agent_id) for item in items])
        for item in items:
            await self._finish(item, None, None)
        return result

    async def _mark_episode(self, episode_id: Optional[str]) -> None:
        if episode_id is None:
            return
        try:
            await restate_episode(self._graph._driver, episode_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Episode %s not marked extracted: %s", episode_id, type(exc).__name__)

    async def _supersede_then_bump(self, prepared: Prepared) -> None:
        try:
            await resolve_supersession(
                self._graph._driver, prepared.agent_id, prepared.payload, approved=bool(prepared.proposal_id)
            )
        finally:
            # A superseded fact must also stop being served from the cache.
            await _bump(prepared.agent_id)

    async def _raise_clearance(self, prepared: Prepared) -> None:
        """Knowledge drawn from a sensitive episode is at least as sensitive."""
        if prepared.clearance <= 1:
            return
        async with self._graph._driver.session() as session:
            await session.run(
                """
                UNWIND $ids AS node_id
                MATCH (n:SpaiderNode {id: node_id, agent_id: $kb})
                WHERE coalesce(n.clearance_level, 1) < $clearance
                SET n.clearance_level = $clearance
                """,
                ids=[node.id for node in prepared.payload.nodes],
                kb=prepared.agent_id,
                clearance=prepared.clearance,
            )

    async def _finish(self, prepared: Prepared, result, workflow_id: Optional[str]) -> None:
        await self._raise_clearance(prepared)
        await self._mark_episode(prepared.episode_id)
        await _bump(prepared.agent_id)
        # Supersession is consolidation, not perception: ingest latency excludes it.
        # Whoever approves a proposal is told what it replaced, so there it is awaited.
        if not prepared.proposal_id:
            spawn(self._supersede_then_bump(prepared), name=f"supersede:{prepared.agent_id}")
        if workflow_id and result is not None:
            digest = hashlib.sha256(json.dumps(sorted(n.id for n in prepared.payload.nodes)).encode()).hexdigest()[:16]
            fire_replay_event(
                workflow_id,
                prepared.agent_id,
                "graph_mutation",
                {
                    "nodes_created": result.nodes_created,
                    "nodes_merged": result.nodes_merged,
                    "edges_created": result.edges_created,
                    "edges_merged": result.edges_merged,
                },
                graph_state_hash=digest,
            )

    # ── Whole paths ───────────────────────────────────────────────────────

    async def ingest_text(
        self,
        agent_id: str,
        text: str,
        *,
        source: Optional[str] = None,
        workflow_id: Optional[str] = None,
        on_progress: Optional[Progress] = None,
        author: Optional[Author] = None,
        proposal_id: Optional[str] = None,
        episode_id: Optional[str] = None,
    ) -> IngestOutcome:
        """``episode_id`` is set when the text was stored before."""
        payload, episode_id = await self._extract(
            agent_id, text, source, None, on_progress, episode_id, author, proposal_id
        )
        async with kb_write_lock(agent_id):
            prepared = await self.prepare_payload(agent_id, payload, episode_id=episode_id, author=author)
            prepared.proposal_id = proposal_id
            if on_progress:
                await on_progress(f"Writing {len(prepared.payload.nodes)} nodes to graph…")
            result = await self.commit(prepared, workflow_id=workflow_id)
        if proposal_id:
            await self._supersede_then_bump(prepared)
        return IngestOutcome(payload=prepared.payload, result=result)

    async def ingest_payload(
        self,
        agent_id: str,
        payload: GraphPayload,
        *,
        workflow_id: Optional[str] = None,
        author: Optional[Author] = None,
        proposal_id: Optional[str] = None,
    ) -> IngestOutcome:
        async with kb_write_lock(agent_id):
            prepared = await self.prepare_payload(agent_id, payload, author=author)
            prepared.proposal_id = proposal_id
            result = await self.commit(prepared, workflow_id=workflow_id)
        if proposal_id:
            await self._supersede_then_bump(prepared)
        return IngestOutcome(payload=prepared.payload, result=result)


async def _still_new(graph, agent_id: str, episode_id: str) -> bool:
    async with graph._driver.session() as session:
        found = await session.run(
            "MATCH (e:Episode {id: $id, agent_id: $kb, status: 'new'}) RETURN e.id", id=episode_id, kb=agent_id
        )
        return await found.single() is not None


async def _run_ingest_job(job: dict) -> None:
    from app.services.compressor import SemanticCompressor
    from app.services.entity_resolver import EntityResolver
    from app.services.graph_service import get_graph_service

    graph = get_graph_service()
    if job.get("episode_id") and not await _still_new(graph, job["agent_id"], job["episode_id"]):
        return  # It waited so long that tidying up got to it first.
    pipeline = IngestPipeline(graph, SemanticCompressor(), EntityResolver())
    await pipeline.ingest_text(
        job["agent_id"],
        job["text"],
        source=job.get("source"),
        workflow_id=job.get("workflow_id"),
        episode_id=job.get("episode_id"),
        author=Author.from_dict(job.get("author")),
    )


async def enqueue_text(agent_id: str, text: str, source: Optional[str], author: Optional[Author] = None) -> str:
    """Background ingest without Kafka. Raises ``QueueFull`` at capacity."""
    from app.services.graph_service import get_graph_service

    queue = get_job_queue()
    queue.register(INGEST_JOB, _run_ingest_job)
    queue.start()
    refuse_unreviewed(author)
    refuse_secrets(text)
    # Stored before the caller hears "queued": the queue is in memory, and what a restart finds there is gone.
    # What nobody gets to becomes facts when the knowledge base is tidied up.
    episode_id = await IngestPipeline(get_graph_service())._record_episode(
        agent_id, text, source, author, None, required=True
    )
    job = {
        "agent_id": agent_id, "text": text, "source": source, "episode_id": episode_id,
        "author": author.as_dict() if author else None,
    }
    job_id = await queue.submit(INGEST_JOB, job, agent_id=agent_id)
    return job_id
