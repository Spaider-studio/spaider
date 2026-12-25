"""
Ingest API endpoints: push text into the knowledge graph via async Kafka queue
or synchronously for development/testing.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from contextlib import contextmanager
from typing import Annotated, Any, Iterator, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel as _BaseModel
from pydantic import Field

from app.api.v1.reviews import HELD, hold
from app.connectors import ConnectorRegistry, RunState, record_connector_run, set_global_registry
from app.connectors.mcp_connector import MCPConnector
from app.connectors.sql_connector import SQLConnector
from app.connectors.trafilatura_url_connector import URLConnector
from app.connectors.upload_connector import UploadConnector
from app.core.authorship import Author, author_for
from app.core.authz import Action, Principal, authorize, can, get_principal
from app.core.jobs import QueueFull, job_status, mark_job_queued
from app.core.kv import get_kv
from app.core.net_guard import BlockedTarget, PolicyRefused, check_image_url
from app.core.secret_guard import refuse_secrets, texts_of
from app.core.throttled_log import warn_throttled
from app.lib.outage import failure, outage
from app.models.requests import IngestRequest
from app.models.responses import IngestQueuedResponse, IngestSyncResponse, SlimEdge, SlimNode
from app.models.schemas import Edge, GraphPayload, Node
from app.services.compressor import ExtractionError
from app.services.graph_service import get_graph_service
from app.services.ingest_pipeline import IngestPipeline, attach_fact_node, enqueue_text, fire_replay_event
from app.services.review_service import graph_draft, text_draft

logger = logging.getLogger(__name__)

router = APIRouter()


@contextmanager
def _connector_guard() -> Iterator[None]:
    """Turn net_guard refusals into the right HTTP status."""
    try:
        yield
    except BlockedTarget as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PolicyRefused as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

# ---------------------------------------------------------------------------
# Lazy-initialised singletons (avoids import-time connection attempts)
# ---------------------------------------------------------------------------

_kafka_producer = None
_graph_service = None
_compressor = None
_resolver = None

# ---------------------------------------------------------------------------
# Connector Framework — registry + singletons
# ---------------------------------------------------------------------------

# Connector instances are stateless; RunState carries all per-run mutable state.
_upload_connector = UploadConnector()
_url_connector = URLConnector()
_mcp_connector = MCPConnector()
_sql_connector = SQLConnector()


# Maximum length of the FACT node's `label` — the label gets shown in
# graph UIs and is also what the entity_resolver would normally embed.
# We embed by `description` instead (see entity_resolver), so the label
# only needs to be human-recognisable. 200 chars is a reasonable preview.
_FACT_LABEL_PREVIEW_CHARS = 200


_attach_fact_node = attach_fact_node


def _attach_image_node(
    payload: GraphPayload, image_ref: str, caption: str, source: Optional[str]
) -> str:
    """Append an IMAGE provenance node holding the image reference + a caption,
    with a ``MENTIONS`` edge to every entity extracted from the image. Mirrors
    ``_attach_fact_node`` for the text path, so the image is retrievable (its
    caption is embedded) and its source is recorded. Returns the image node id.
    """
    img_source = source or "ingest_image"
    label_preview = (caption or "image").strip().replace("\n", " ")[:_FACT_LABEL_PREVIEW_CHARS]
    img_node = Node(
        label=f"image: {label_preview}",
        type="IMAGE",
        description=caption or "Ingested image",
        properties={"source": img_source, "image_ref": image_ref},
    )
    img_edges = [
        Edge(
            source_id=img_node.id,
            target_id=entity.id,
            relation="MENTIONS",
            properties={"source": img_source},
        )
        for entity in payload.nodes
    ]
    payload.nodes.append(img_node)
    payload.edges.extend(img_edges)
    return img_node.id


_connector_registry = ConnectorRegistry()
_connector_registry.register(_upload_connector)
_connector_registry.register(_url_connector)
_connector_registry.register(_mcp_connector)
_connector_registry.register(_sql_connector)
set_global_registry(_connector_registry)  # exposes registry to GET /connectors/{id}/status

# RunState persistence.
#
# Each (connector_id, agent_id) pair owns one RunState; the connectors
# read it before each operation (to send conditional headers / use the
# stored cursor) and mutate it after each successful yield. We persist
# it to Redis so it survives process restarts and is shared across
# replicas — without Redis the dict-only in-process cache still works.
#
# Redis key:  spaider:connector:run_state:{connector_id}:{agent_id}
# Redis TTL:  30 days (refreshed on every save) — bounds key growth on
#             agents that are deleted but never explicitly cleaned up.
_RUN_STATE_KEY_TEMPLATE = "spaider:connector:run_state:{connector_id}:{agent_id}"
_RUN_STATE_TTL_SECONDS = 60 * 60 * 24 * 30

# In-process write-through cache so two requests in the same process
# don't both round-trip Redis. Process-local; Redis is the source of truth.
_run_states: dict[tuple[str, str], RunState] = {}

_run_state_redis = None


async def _get_run_state_redis():
    """Lazy Redis client for RunState persistence. Returns None if Redis is
    misconfigured / unreachable so callers can degrade to in-process only."""
    global _run_state_redis
    if _run_state_redis is None:
        try:
            _run_state_redis = get_kv()
            # Eager ping so we surface auth/network errors here, not at every
            # call site. Failure → swallow, mark as None, fall back to dict.
            await _run_state_redis.ping()
        except Exception as exc:  # noqa: BLE001 — degrade gracefully
            logger.warning(
                "RunState Redis unavailable, falling back to in-process: %s", exc
            )
            _run_state_redis = None
    return _run_state_redis


def _run_state_redis_key(connector_id: str, agent_id: str) -> str:
    return _RUN_STATE_KEY_TEMPLATE.format(
        connector_id=connector_id, agent_id=agent_id,
    )


async def _get_run_state(connector_id: str, agent_id: str) -> RunState:
    """
    Read the RunState for ``(connector_id, agent_id)``. Reads come from
    in-process cache first (a request that just saved still sees its own
    update without a Redis round-trip), then Redis, finally an empty
    RunState seeded with the connector_id.
    """
    cache_key = (connector_id, agent_id)
    if cache_key in _run_states:
        return _run_states[cache_key]

    redis = await _get_run_state_redis()
    if redis is not None:
        try:
            raw = await redis.get(_run_state_redis_key(connector_id, agent_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis GET failed for RunState %s/%s: %s",
                           connector_id, agent_id, exc)
            raw = None
        if raw:
            try:
                state = RunState.model_validate_json(raw)
                _run_states[cache_key] = state
                return state
            except Exception as exc:  # noqa: BLE001 — corrupt cache → reset
                logger.warning(
                    "Corrupt RunState in Redis for %s/%s, resetting: %s",
                    connector_id, agent_id, exc,
                )

    state = RunState(connector_id=connector_id)
    _run_states[cache_key] = state
    return state


async def _save_run_state(connector_id: str, agent_id: str, state: RunState) -> None:
    """Write the RunState to Redis with TTL, refreshing the in-process cache.
    Failures are logged but never propagated — connector callers shouldn't
    fail the user's request just because Redis is unreachable."""
    cache_key = (connector_id, agent_id)
    _run_states[cache_key] = state

    redis = await _get_run_state_redis()
    if redis is None:
        return
    try:
        await redis.set(
            _run_state_redis_key(connector_id, agent_id),
            state.model_dump_json(),
            ex=_RUN_STATE_TTL_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Redis SET failed for RunState %s/%s (in-process cache still updated): %s",
            connector_id, agent_id, exc,
        )


def _pipeline() -> IngestPipeline:
    return IngestPipeline(_get_graph_service(), _get_compressor(), _get_resolver())


def _get_graph_service():
    return _graph_service or get_graph_service()


def _get_compressor():
    global _compressor
    if _compressor is None:
        from app.services.compressor import SemanticCompressor
        _compressor = SemanticCompressor()
    return _compressor


def _get_resolver():
    global _resolver
    if _resolver is None:
        from app.services.entity_resolver import EntityResolver
        _resolver = EntityResolver()
    return _resolver


_fire_replay_event = fire_replay_event


async def _get_kafka_producer():
    """Lazy initialised Kafka producer singleton."""
    global _kafka_producer
    import app.main as _main

    shared = getattr(_main, "_kafka_producer", None)
    if shared is not None:
        return shared  # one producer per process, connected by the app at startup
    if _kafka_producer is None:
        try:
            from app.services.kafka_producer import KafkaProducerService
            _kafka_producer = KafkaProducerService()
            await _kafka_producer.start()
            logger.info("Kafka producer initialised")
        except Exception as exc:
            logger.warning("Kafka unavailable, producer not started: %s", exc)
            _kafka_producer = None
    return _kafka_producer


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("", response_model=IngestQueuedResponse, status_code=202, responses=HELD)
async def ingest_text_async(request: IngestRequest, auth: Principal = Depends(get_principal)):
    """
    Async ingest: serialise the payload and push to the Kafka topic.
    The compressor worker will consume and write to Neo4j asynchronously.
    """
    await authorize(auth, request.agent_id, Action.WRITE)
    author = await author_for(auth, request.agent_id)
    if author.needs_review:
        return await hold(request.agent_id, author, [text_draft(request.text, request.source)])
    producer = await _get_kafka_producer()
    if producer is None:
        try:
            job_id = await enqueue_text(request.agent_id, request.text, request.source, author)
        except QueueFull:
            raise HTTPException(status_code=503, detail="Ingest queue is full. Retry shortly.")
        _fire_replay_event(
            job_id,
            request.agent_id,
            "ingest_queued",
            {"text_length": len(request.text), "source": request.source, "actor_id": auth.id},
        )
        return IngestQueuedResponse(status="queued", message_id=job_id, agent_id=request.agent_id)

    try:
        message_id = await producer.produce_ingest_event(
            text=request.text,
            agent_id=request.agent_id,
            source=request.source,
            metadata=request.metadata,
            author=author,
        )
        await mark_job_queued(message_id, request.agent_id)
        logger.info("Queued ingest message %s for agent %s", message_id, request.agent_id)
        # Replay: record the enqueue so this workflow appears in the Replay UI
        # even before the worker processes it.  message_id doubles as workflow_id.
        _fire_replay_event(
            message_id,
            request.agent_id,
            "ingest_queued",
            {"text_length": len(request.text), "source": request.source, "actor_id": auth.id},
        )
    except Exception as exc:
        logger.error("Failed to queue ingest message: %s", exc)
        raise failure(exc, "Failed to queue message: {}")

    return IngestQueuedResponse(
        status="queued",
        message_id=message_id,
        agent_id=request.agent_id,
    )


@router.get("/jobs/{job_id}")
async def get_ingest_job(job_id: str, auth: Principal = Depends(get_principal)):
    """Status of a background ingest."""
    state = await job_status(job_id)
    if state is None or not state.get("agent_id") or not await can(auth, state["agent_id"], Action.READ):
        raise HTTPException(status_code=404, detail="Job not found.")
    return {key: state.get(key) for key in ("id", "status", "agent_id", "attempts", "error", "updated_at")}


@router.post("/sync", response_model=IngestSyncResponse, responses=HELD)
async def ingest_text_sync(request: IngestRequest, auth: Principal = Depends(get_principal)):
    """
    Synchronous ingest: run the full extraction + write pipeline inline.
    Intended for development, testing, and low-volume use-cases.
    """
    await authorize(auth, request.agent_id, Action.WRITE)
    author = await author_for(auth, request.agent_id)
    if author.needs_review:
        return await hold(request.agent_id, author, [text_draft(request.text, request.source)])
    t0 = time.perf_counter()
    # One workflow_id ties together all replay events for this ingest operation.
    workflow_id = str(uuid.uuid4())

    # Replay: pipeline started
    _fire_replay_event(
        workflow_id, request.agent_id, "ingest_received",
        {"text_length": len(request.text), "source": request.source, "actor_id": auth.id},
    )

    try:
        outcome = await _pipeline().ingest_text(
            request.agent_id,
            request.text,
            source=request.source,
            workflow_id=workflow_id,
            author=author,
        )
        resolved_payload, result = outcome.payload, outcome.result
        nodes_written = result.nodes_created + result.nodes_merged
        edges_written = result.edges_created + result.edges_merged
        nodes_merged = result.nodes_merged
        nodes_created = result.nodes_created

        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "Sync ingest completed: agent=%s nodes=%d edges=%d merged=%d latency=%.1fms",
            request.agent_id,
            nodes_written,
            edges_written,
            nodes_merged,
            latency_ms,
        )

        slim_nodes = [
            SlimNode(
                id=n.id,
                label=n.label,
                type=n.type,
                properties={k: v for k, v in (n.properties or {}).items() if k != "embedding"},
                agent_id=n.agent_id,
            )
            for n in resolved_payload.nodes
        ]
        slim_edges = [
            SlimEdge(
                id=e.id,
                source=e.source_id,
                target=e.target_id,
                relation=e.relation,
                agent_id=e.agent_id,
            )
            for e in resolved_payload.edges
        ]

        response = IngestSyncResponse(
            success=True,
            agent_id=request.agent_id,
            nodes_created=max(nodes_created, 0),
            nodes_merged=nodes_merged,
            edges_created=edges_written,
            edges_merged=0,
            nodes=slim_nodes,
            edges=slim_edges,
            latency_ms=round(latency_ms, 2),
        )

        # Fire-and-forget analytics event
        try:
            import app.main as _main
            svc = getattr(_main, "_analytics_service", None)
            if svc and svc._ready:
                chunk_count = getattr(_get_compressor(), "_last_chunk_count", 1)
                svc.record_ingest(
                    agent_id=request.agent_id,
                    text_length=len(request.text),
                    chunk_count=chunk_count,
                    nodes_created=max(nodes_created, 0),
                    nodes_merged=nodes_merged,
                    edges_created=edges_written,
                    latency_ms=round(latency_ms, 2),
                )
        except Exception as exc:  # noqa: BLE001
            warn_throttled(logger, "analytics_record", "Analytics recording failed: %s", exc)

        # Replay: pipeline completed
        _fire_replay_event(
            workflow_id, request.agent_id, "ingest_completed",
            {
                "nodes_total": nodes_written,
                "edges_total": edges_written,
                "latency_ms": round(latency_ms, 2),
                "source": request.source,
            },
        )

        return response

    except ExtractionError as exc:
        failed = exc  # the name below is taken again
        logger.warning(
            "Sync ingest EXTRACTION_FAILED: agent=%s attempts=%d last_error=%s",
            request.agent_id, exc.attempts, exc.last_error,
        )
        _fire_replay_event(
            workflow_id, request.agent_id, "ingest_failed",
            {
                "reason": "extraction_failed",
                "attempts": exc.attempts,
                "last_error": exc.last_error,
            },
        )
        try:
            import app.main as _main
            svc = getattr(_main, "_analytics_service", None)
            if svc and svc._ready:
                svc.record_extraction_failed(
                    agent_id=request.agent_id,
                    source="sync",
                    text_length=len(request.text),
                    attempts=exc.attempts,
                    last_error=exc.last_error or str(exc),
                )
        except Exception as exc:  # noqa: BLE001
            warn_throttled(logger, "analytics_record", "Analytics recording failed: %s", exc)
        if outage(failed):
            raise failure(failed)
        raise HTTPException(
            status_code=422,
            detail=(
                f"Extraction failed after {failed.attempts} attempts: "
                f"{failed.last_error or failed}"
            ),
        )
    except ValueError as exc:
        logger.warning("Validation error during sync ingest: %s", exc)
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        logger.exception("Unexpected error during sync ingest")
        raise failure(exc)


# ---------------------------------------------------------------------------
# Image ingest — a vision model extracts a knowledge graph from an image
# ---------------------------------------------------------------------------


class ImageIngestRequest(_BaseModel):
    agent_id: str = Field(default="default")
    image_url: str = Field(description="Remote URL or a data:image/...;base64,... URI")
    caption: Optional[str] = Field(default=None, description="Optional caption; synthesised from entities if absent")
    source: Optional[str] = Field(default=None)


@router.post("/image", response_model=IngestSyncResponse, responses=HELD)
async def ingest_image_sync(request: ImageIngestRequest, auth: Principal = Depends(get_principal)):
    """
    Synchronous IMAGE ingest. A vision-capable model reads the image into a
    text knowledge graph (entities + relations), then the SAME resolve + write
    pipeline as text ingest runs — retrieval, dedup and storage are unchanged.

    ``image_url`` is a remote URL or a base64 ``data:`` URI.
    """
    await authorize(auth, request.agent_id, Action.WRITE)
    with _connector_guard():
        await check_image_url(request.image_url)
    t0 = time.perf_counter()
    try:
        compressor = _get_compressor()

        # 1. Vision extraction: image -> text knowledge graph.
        payload = await compressor.extract_from_image(
            request.image_url,
            context={"source": request.source} if request.source else None,
        )

        # 1a. Provenance IMAGE node: a caption (synthesised from the extracted
        # entities when the caller gives none) plus a compact image reference.
        # A full base64 payload belongs in blob storage, not a Neo4j property,
        # so only short refs (remote URLs) are stored verbatim; larger payloads
        # are recorded as a content hash (real blob storage is a Stage-B / prod
        # concern).
        if request.caption:
            caption = request.caption
        elif payload.nodes:
            caption = "Image depicting: " + ", ".join(n.label for n in payload.nodes[:8])
        else:
            caption = "Ingested image"
        image_ref = (
            request.image_url
            if len(request.image_url) <= 512
            else "sha256:" + hashlib.sha256(request.image_url.encode()).hexdigest()
        )
        _attach_image_node(payload, image_ref, caption, request.source)

        # Everything after extraction is the same as for text. A screenshot can show a key as well.
        refuse_secrets(*texts_of(payload))
        author = await author_for(auth, request.agent_id)
        if author.needs_review:
            # What the model read in the image, so that there is something to judge.
            return await hold(request.agent_id, author, [graph_draft(payload, request.source)])
        outcome = await _pipeline().ingest_payload(request.agent_id, payload, author=author)
        resolved_payload, result = outcome.payload, outcome.result
        nodes_written = result.nodes_created + result.nodes_merged
        edges_written = result.edges_created + result.edges_merged

        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "Image ingest completed: agent=%s nodes=%d edges=%d latency=%.1fms",
            request.agent_id, nodes_written, edges_written, latency_ms,
        )

        slim_nodes = [
            SlimNode(
                id=n.id, label=n.label, type=n.type,
                properties={k: v for k, v in (n.properties or {}).items() if k != "embedding"},
                agent_id=n.agent_id,
            )
            for n in resolved_payload.nodes
        ]
        slim_edges = [
            SlimEdge(id=e.id, source=e.source_id, target=e.target_id, relation=e.relation, agent_id=e.agent_id)
            for e in resolved_payload.edges
        ]
        return IngestSyncResponse(
            success=True, agent_id=request.agent_id,
            nodes_created=max(result.nodes_created, 0), nodes_merged=result.nodes_merged,
            edges_created=edges_written, edges_merged=0,
            nodes=slim_nodes, edges=slim_edges, latency_ms=round(latency_ms, 2),
        )
    except ExtractionError as exc:
        logger.warning("Image ingest EXTRACTION_FAILED: agent=%s last_error=%s", request.agent_id, exc.last_error)
        if outage(exc):
            raise failure(exc)
        raise HTTPException(status_code=422, detail=f"Vision extraction failed: {exc.last_error or exc}")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        logger.exception("Unexpected error during image ingest")
        raise failure(exc)


# ---------------------------------------------------------------------------
# Streaming ingest — 202 Accepted + WebSocket events
# ---------------------------------------------------------------------------

async def _run_stream_ingest(request: IngestRequest, job_id: str, author: Optional[Author] = None) -> None:
    """
    Full ingest pipeline running as a background task.
    Broadcasts progress events to the frontend via WebSocket.
    job_id doubles as workflow_id so the Replay UI can correlate events.
    """
    from app.services.ws_manager import ws_manager

    async def broadcast(event_type: str, data: dict) -> None:
        await ws_manager.broadcast(
            request.agent_id, {"type": event_type, "job_id": job_id, **data}
        )

    # Replay: pipeline started (job_id == workflow_id)
    _fire_replay_event(
        job_id, request.agent_id, "ingest_received",
        {
            "text_length": len(request.text), "source": request.source,
            "actor_id": author.id if author else None,
        },
    )

    try:
        await broadcast("status", {"message": "Extracting entities from text…"})

        async def progress(message: str) -> None:
            await broadcast("status", {"message": message})

        outcome = await _pipeline().ingest_text(
            request.agent_id,
            request.text,
            source=request.source,
            workflow_id=job_id,
            on_progress=progress,
            author=author,
        )
        resolved, result = outcome.payload, outcome.result

        # Stream nodes one-by-one — creates the "popping" visual effect
        for node in resolved.nodes:
            await broadcast(
                "node",
                {
                    "node": {
                        "id": node.id,
                        "label": node.label,
                        "type": node.type,
                        "properties": {
                            k: v
                            for k, v in (node.properties or {}).items()
                            if k != "embedding"
                        },
                        "agent_id": node.agent_id,
                    }
                },
            )
            await asyncio.sleep(0.1)  # 100 ms between nodes → visible pop-in

        for edge in resolved.edges:
            await broadcast(
                "edge",
                {
                    "edge": {
                        "id": edge.id,
                        "source": edge.source_id,
                        "target": edge.target_id,
                        "relation": edge.relation,
                        "properties": {},
                    }
                },
            )
            await asyncio.sleep(0.03)

        await broadcast(
            "done",
            {
                "nodes_created": result.nodes_created,
                "nodes_merged": result.nodes_merged,
                "edges_created": result.edges_created,
                "edges_merged": result.edges_merged,
            },
        )

        # Replay: pipeline completed
        _fire_replay_event(
            job_id, request.agent_id, "ingest_completed",
            {
                "nodes_total": result.nodes_created + result.nodes_merged,
                "edges_total": result.edges_created + result.edges_merged,
                "source": request.source,
            },
        )

    except ExtractionError as exc:
        away = outage(exc)
        failed = exc  # the name below is taken again
        logger.warning(
            "Stream ingest EXTRACTION_FAILED job=%s agent=%s attempts=%d last_error=%s",
            job_id, request.agent_id, exc.attempts, exc.last_error,
        )
        _fire_replay_event(
            job_id, request.agent_id, "ingest_failed",
            {
                "reason": "extraction_failed",
                "attempts": exc.attempts,
                "last_error": exc.last_error,
            },
        )
        try:
            import app.main as _main
            svc = getattr(_main, "_analytics_service", None)
            if svc and svc._ready:
                svc.record_extraction_failed(
                    agent_id=request.agent_id,
                    source="stream",
                    text_length=len(request.text),
                    attempts=exc.attempts,
                    last_error=exc.last_error or str(exc),
                )
        except Exception as exc:  # noqa: BLE001
            warn_throttled(logger, "analytics_record", "Analytics recording failed: %s", exc)
        await ws_manager.broadcast(
            request.agent_id,
            {
                "type": "error",
                "job_id": job_id,
                "message": str(away) if away else (
                    f"Extraction failed after {failed.attempts} attempts: {failed.last_error or failed}"
                ),
                "reason": "extraction_failed",
            },
        )
    except Exception as exc:
        logger.exception("Stream ingest job %s failed", job_id)
        await ws_manager.broadcast(
            request.agent_id,
            {"type": "error", "job_id": job_id, "message": str(outage(exc) or exc)},
        )


@router.post("/stream", status_code=202, responses=HELD)
async def ingest_text_stream(
    request: IngestRequest,
    background_tasks: BackgroundTasks,
    auth: Principal = Depends(get_principal),
):
    """
    Async streaming ingest: returns 202 immediately, runs extraction in background.
    Results are pushed via WebSocket at ws://localhost:8000/ws/{agent_id}.
    """
    await authorize(auth, request.agent_id, Action.WRITE)
    author = await author_for(auth, request.agent_id)
    if author.needs_review:
        return await hold(request.agent_id, author, [text_draft(request.text, request.source)])
    job_id = str(uuid.uuid4())
    background_tasks.add_task(_run_stream_ingest, request, job_id, author)
    logger.info("Queued stream ingest job %s for agent %s", job_id, request.agent_id)
    return {"job_id": job_id, "agent_id": request.agent_id, "status": "processing"}


@router.post("/file/stream", status_code=202, responses=HELD)
async def ingest_file_stream(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    agent_id: str = Form(default="default"),
    source: Optional[str] = Form(None),
    auth: Principal = Depends(get_principal),
):
    """Upload a .txt file for async streaming ingestion."""
    await authorize(auth, agent_id, Action.WRITE)
    if not file.filename.endswith(".txt"):
        raise HTTPException(status_code=400, detail="Only .txt files are supported")
    content = await file.read()
    text = content.decode("utf-8")
    req = IngestRequest(text=text, agent_id=agent_id, source=source or file.filename)
    refuse_secrets(req.text)
    author = await author_for(auth, agent_id)
    if author.needs_review:
        return await hold(agent_id, author, [text_draft(req.text, req.source)])
    job_id = str(uuid.uuid4())
    background_tasks.add_task(_run_stream_ingest, req, job_id, author)
    return {"job_id": job_id, "agent_id": agent_id, "status": "processing"}


@router.post(
    "/file",
    response_model=IngestSyncResponse,
    responses=HELD,
    summary="Upload a single file for synchronous ingestion (PDF, DOCX, PPTX, HTML, MD, TXT)",
    description=(
        "Thin wrapper around the Upload Connector. Accepts any supported document format — "
        "PDF, DOCX, PPTX, HTML, Markdown, and plain text — via `multipart/form-data`.\n\n"
        "Internally delegates to `UploadConnector` → `parser_service.parse()` → "
        "full extraction pipeline. The response shape is identical to `/ingest/sync` "
        "for backward compatibility."
    ),
)
async def ingest_file_sync(
    file: UploadFile = File(...),
    agent_id: str = Form(default="default"),
    source: Optional[str] = Form(None),
    auth: Principal = Depends(get_principal),
):
    """
    Legacy single-file upload — now delegates to the Upload Connector so all
    supported MIME types (PDF, DOCX, PPTX, HTML, Markdown, TXT) are accepted.
    Previously restricted to .txt; that guard is removed here.
    """
    await authorize(auth, agent_id, Action.WRITE)
    content = await file.read()
    filename = file.filename or "upload"
    mime_type = file.content_type or "text/plain"

    records = []
    async for record in _upload_connector.run(
        agent_id,
        RunState(connector_id=_upload_connector.connector_id),
        files=[(filename, content, mime_type)],
    ):
        records.append(record)

    if not records:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Could not extract text from '{filename}'. "
                "Check that the file is not empty, password-protected, or an unsupported format."
            ),
        )

    # Single file → single record; delegate to the established sync pipeline.
    record = records[0]
    refuse_secrets(record.text, record.source_uri)
    req = IngestRequest(
        text=record.text,
        agent_id=agent_id,
        source=source or record.source_uri,
    )
    return await ingest_text_sync(req, auth=auth)


# ---------------------------------------------------------------------------
# Multi-file upload — (Document Connector)
# ---------------------------------------------------------------------------

@router.post(
    "/files",
    response_model=IngestSyncResponse,
    responses=HELD,
    summary="Upload multiple files for synchronous ingestion",
    description=(
        "Batch document upload. Accepts up to **20 files** per request in any "
        "supported format (PDF, DOCX, PPTX, HTML, Markdown, TXT).\n\n"
        "Each file is parsed independently by the Upload Connector. A parse failure "
        "on one file is routed to the DLQ and does not abort the remaining files.\n\n"
        "All successfully parsed files are extracted **concurrently** via "
        "`asyncio.gather` — a batch of N files completes in roughly the time of one. "
        "Counts in the response are aggregated across all files."
    ),
)
async def ingest_files_multi(
    files: List[UploadFile] = File(...),
    agent_id: str = Form(default="default"),
    auth: Principal = Depends(get_principal),
):
    """Upload multiple files and ingest all of them in one request."""
    await authorize(auth, agent_id, Action.WRITE)
    if len(files) > 20:
        raise HTTPException(
            status_code=422,
            detail="Maximum 20 files per request. Split your upload into smaller batches.",
        )

    t0 = time.perf_counter()

    # Read all files into memory before streaming the async generator so we
    # release the HTTP connection as early as possible.
    file_tuples: list[tuple[str, bytes, str]] = []
    for uf in files:
        content = await uf.read()
        file_tuples.append((
            uf.filename or "upload",
            content,
            uf.content_type or "text/plain",
        ))

    # Parse all files through the Upload Connector.
    records = []
    async for record in _upload_connector.run(
        agent_id,
        RunState(connector_id=_upload_connector.connector_id),
        files=file_tuples,
    ):
        records.append(record)

    if not records:
        raise HTTPException(
            status_code=422,
            detail="No text could be extracted from any of the uploaded files.",
        )

    logger.info(
        "ingest_files_multi: agent=%s files=%d parsed=%d — running concurrent extraction",
        agent_id, len(file_tuples), len(records),
    )

    refuse_secrets(*(part for r in records for part in (r.text, r.source_uri)))
    author = await author_for(auth, agent_id)
    if author.needs_review:
        return await hold(agent_id, author, [text_draft(r.text, r.source_uri) for r in records])

    # Run the full ingest pipeline for each record concurrently.
    ingest_requests = [
        IngestRequest(text=r.text, agent_id=agent_id, source=r.source_uri)
        for r in records
    ]
    responses: list[IngestSyncResponse] = await asyncio.gather(
        *[ingest_text_sync(req, auth=auth) for req in ingest_requests]
    )

    # Aggregate counts and node/edge lists across all per-file responses.
    latency_ms = (time.perf_counter() - t0) * 1000
    record_connector_run(_upload_connector.connector_id, records_processed=len(records))
    return IngestSyncResponse(
        success=True,
        agent_id=agent_id,
        nodes_created=sum(r.nodes_created for r in responses),
        nodes_merged=sum(r.nodes_merged for r in responses),
        edges_created=sum(r.edges_created for r in responses),
        edges_merged=sum(r.edges_merged for r in responses),
        nodes=[n for r in responses for n in r.nodes],
        edges=[e for r in responses for e in r.edges],
        latency_ms=round(latency_ms, 2),
    )


# ---------------------------------------------------------------------------
# URL ingest — (URL Connector with incremental sync)
# ---------------------------------------------------------------------------

class _IngestURLRequest(_BaseModel):
    urls: Annotated[
        list[str],
        Field(
            min_length=1,
            max_length=20,
            description="Absolute HTTP/HTTPS URLs to fetch and ingest (max 20 per request).",
        ),
    ]
    agent_id: str = Field(default="default", description="Target agent namespace.")


@router.post(
    "/url",
    response_model=IngestSyncResponse,
    responses=HELD,
    summary="Fetch one or more URLs and ingest their content",
    description=(
        "Fetches each URL via `httpx` (15 s timeout) and parses the response with "
        "Trafilatura for precision boilerplate removal.\n\n"
        "**Incremental sync:** conditional HTTP headers (`If-None-Match` / "
        "`If-Modified-Since`) are sent on repeat calls for the same URL. "
        "A `304 Not Modified` response yields zero records for that URL with no "
        "graph write — perfect for scheduled re-crawls.\n\n"
        "RunState (ETags / Last-Modified values) is stored in-process and survives "
        "across requests for the lifetime of the server. Persist to Redis for "
        "multi-process or restart-durable incremental sync.\n\n"
        "Failed URLs (4xx, 5xx, timeout, parse error) are routed to the DLQ and do "
        "not abort the remaining URLs in the batch."
    ),
)
async def ingest_url(request: _IngestURLRequest, auth: Principal = Depends(get_principal)):
    """Fetch URLs, parse with Trafilatura, ingest via the standard extraction pipeline."""
    await authorize(auth, request.agent_id, Action.WRITE)
    t0 = time.perf_counter()

    # Retrieve (or create) the persistent RunState for this agent so ETags
    # from previous calls are forwarded as conditional request headers.
    run_state = await _get_run_state(_url_connector.connector_id, request.agent_id)

    records = []
    with _connector_guard():
        async for record in _url_connector.run(
            request.agent_id,
            run_state,
            urls=request.urls,
        ):
            records.append(record)

    # Persist updated ETags / Last-Modified entries for the next call.
    await _save_run_state(
        _url_connector.connector_id, request.agent_id, run_state,
    )

    # All URLs returned 304 or failed — return a zero-count 200 (not an error;
    # the caller's data is simply already up to date).
    if not records:
        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "ingest_url: agent=%s urls=%d — all cached/failed, nothing to ingest (%.1fms)",
            request.agent_id, len(request.urls), latency_ms,
        )
        return IngestSyncResponse(
            success=True,
            agent_id=request.agent_id,
            nodes_created=0,
            nodes_merged=0,
            edges_created=0,
            edges_merged=0,
            nodes=[],
            edges=[],
            latency_ms=round(latency_ms, 2),
        )

    logger.info(
        "ingest_url: agent=%s urls=%d fetched=%d — running concurrent extraction",
        request.agent_id, len(request.urls), len(records),
    )

    refuse_secrets(*(part for r in records for part in (r.text, r.source_uri)))
    author = await author_for(auth, request.agent_id)
    if author.needs_review:
        return await hold(request.agent_id, author, [text_draft(r.text, r.source_uri) for r in records])
    ingest_requests = [
        IngestRequest(text=r.text, agent_id=request.agent_id, source=r.source_uri)
        for r in records
    ]
    responses: list[IngestSyncResponse] = await asyncio.gather(
        *[ingest_text_sync(req, auth=auth) for req in ingest_requests]
    )

    latency_ms = (time.perf_counter() - t0) * 1000
    record_connector_run(_url_connector.connector_id, records_processed=len(records))
    return IngestSyncResponse(
        success=True,
        agent_id=request.agent_id,
        nodes_created=sum(r.nodes_created for r in responses),
        nodes_merged=sum(r.nodes_merged for r in responses),
        edges_created=sum(r.edges_created for r in responses),
        edges_merged=sum(r.edges_merged for r in responses),
        nodes=[n for r in responses for n in r.nodes],
        edges=[e for r in responses for e in r.edges],
        latency_ms=round(latency_ms, 2),
    )


# ---------------------------------------------------------------------------
# MCP — Model Context Protocol resource ingest
# Streams resources from any MCP-compliant server (stdio or SSE) into the
# agent's knowledge graph through the standard extraction pipeline.
# ---------------------------------------------------------------------------


class _IngestMCPRequest(_BaseModel):
    agent_id: str = Field(default="default", description="Target agent namespace.")
    # stdio transport
    command: Optional[str] = Field(
        default=None,
        description=(
            "Executable for stdio transport (e.g. `uvx`, `node`). Mutually "
            "exclusive with `server_url`."
        ),
    )
    args: Optional[list[str]] = Field(
        default=None,
        description="Arguments to the stdio command (e.g. `[\"mcp-server-fetch\"]`).",
    )
    env: Optional[dict[str, str]] = Field(
        default=None,
        description="Environment overrides for the stdio subprocess.",
    )
    # SSE transport
    server_url: Optional[str] = Field(
        default=None,
        description=(
            "Absolute URL of an HTTP/SSE MCP server. Mutually exclusive "
            "with `command`."
        ),
    )
    headers: Optional[dict[str, str]] = Field(
        default=None,
        description="Extra HTTP headers for the SSE connection (auth tokens, etc.).",
    )
    source_label: Optional[str] = Field(
        default=None,
        description="Human label for provenance metadata on every ingested record.",
    )


@router.post(
    "/mcp",
    response_model=IngestSyncResponse,
    responses=HELD,
    summary="Ingest resources from an MCP server (stdio or SSE)",
    description=(
        "Connects to a Model Context Protocol server, pages through "
        "`list_resources`, and ingests each resource whose content has "
        "changed since the last run for this agent.\n\n"
        "**Transports:** exactly one of `command` (stdio subprocess) or "
        "`server_url` (SSE) must be set.\n\n"
        "**Incremental sync:** identical to `/ingest/url` — RunState is "
        "stored per `(connector_id, agent_id)` in process. Resources whose "
        "`lastModified` matches the stored value are fast-skipped (no "
        "read). Otherwise SHA-256 hashing decides whether to ingest. \n\n"
        "Failed resources are routed to the DLQ; one bad resource never "
        "aborts the rest of the run."
    ),
)
async def ingest_mcp(request: _IngestMCPRequest, auth: Principal = Depends(get_principal)):
    """Stream MCP resources, parse with parser_service, ingest via standard pipeline."""
    await authorize(auth, request.agent_id, Action.WRITE)
    t0 = time.perf_counter()
    run_state = await _get_run_state(_mcp_connector.connector_id, request.agent_id)

    records = []
    with _connector_guard():
        async for record in _mcp_connector.run(
            request.agent_id,
            run_state,
            command=request.command,
            args=request.args,
            env=request.env,
            server_url=request.server_url,
            headers=request.headers,
            source_label=request.source_label,
        ):
            records.append(record)

    # Persist per-resource hashes / lastModified for the next call.
    await _save_run_state(
        _mcp_connector.connector_id, request.agent_id, run_state,
    )

    if not records:
        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "ingest_mcp: agent=%s — no changed resources (%.1fms)",
            request.agent_id, latency_ms,
        )
        return IngestSyncResponse(
            success=True,
            agent_id=request.agent_id,
            nodes_created=0,
            nodes_merged=0,
            edges_created=0,
            edges_merged=0,
            nodes=[],
            edges=[],
            latency_ms=round(latency_ms, 2),
        )

    logger.info(
        "ingest_mcp: agent=%s changed=%d — running concurrent extraction",
        request.agent_id, len(records),
    )

    refuse_secrets(*(part for r in records for part in (r.text, r.source_uri)))
    author = await author_for(auth, request.agent_id)
    if author.needs_review:
        return await hold(request.agent_id, author, [text_draft(r.text, r.source_uri) for r in records])
    ingest_requests = [
        IngestRequest(text=r.text, agent_id=request.agent_id, source=r.source_uri)
        for r in records
    ]
    responses: list[IngestSyncResponse] = await asyncio.gather(
        *[ingest_text_sync(req, auth=auth) for req in ingest_requests]
    )

    latency_ms = (time.perf_counter() - t0) * 1000
    record_connector_run(_mcp_connector.connector_id, records_processed=len(records))
    return IngestSyncResponse(
        success=True,
        agent_id=request.agent_id,
        nodes_created=sum(r.nodes_created for r in responses),
        nodes_merged=sum(r.nodes_merged for r in responses),
        edges_created=sum(r.edges_created for r in responses),
        edges_merged=sum(r.edges_merged for r in responses),
        nodes=[n for r in responses for n in r.nodes],
        edges=[e for r in responses for e in r.edges],
        latency_ms=round(latency_ms, 2),
    )


# ---------------------------------------------------------------------------
# SQL — stream rows from any SQLAlchemy DSN
# ---------------------------------------------------------------------------


class _IngestSQLRequest(_BaseModel):
    agent_id: str = Field(default="default", description="Target agent namespace.")
    dsn: str = Field(
        ...,
        description=(
            "SQLAlchemy DSN (e.g. `postgresql+asyncpg://user:pass@host/db`, "
            "`sqlite+aiosqlite:///path/to/db`). Plaintext for v1 — secrets-"
            "service backed DSNs are a follow-up."
        ),
    )
    query: str = Field(
        ...,
        description=(
            "Arbitrary SELECT/WITH query. Wrapped in a subquery before pagination "
            "so it can include GROUP BY / HAVING / ORDER BY / LIMIT."
        ),
    )
    cursor_column: str = Field(default="id", description="Monotonic cursor column.")
    content_columns: Optional[list[str]] = Field(
        default=None,
        description="Columns concatenated into record.text. Empty/None = all non-cursor columns.",
    )
    title_column: Optional[str] = Field(default=None)
    id_column: Optional[str] = Field(default=None)
    batch_size: int = Field(default=1000, ge=1, le=50_000)
    initial_cursor: Optional[Any] = Field(
        default=None,
        description="Resume value. None = use stored RunState cursor or sentinel.",
    )
    source_label: str = Field(default="sql")


@router.post(
    "/sql",
    response_model=IngestSyncResponse,
    responses=HELD,
    summary="Stream rows from any SQLAlchemy DSN and ingest each row as a record",
    description=(
        "Connects to the supplied DSN, runs the wrapped query with cursor-"
        "based pagination, and ingests each row as a record. Per-stream "
        "cursor is persisted in RunState (`source_states[\"__sql_cursor__\"]`) "
        "so subsequent calls resume from where the previous one left off.\n\n"
        "**Supported dialects:** PostgreSQL (`postgresql+asyncpg://`), "
        "SQLite (`sqlite+aiosqlite:///`), and any other dialect SQLAlchemy "
        "supports as an async driver.\n\n"
        "**Security:** for v1, the DSN is plaintext on the wire. For "
        "scheduled / persisted SQL connectors, store credentials through "
        "SecretsService (separate follow-up).\n\n"
        "Per-row exceptions are logged and skipped (single bad row never "
        "aborts the stream)."
    ),
)
async def ingest_sql(request: _IngestSQLRequest, auth: Principal = Depends(get_principal)):
    """Stream SQL rows, ingest via the standard extraction pipeline."""
    await authorize(auth, request.agent_id, Action.WRITE)
    t0 = time.perf_counter()
    run_state = await _get_run_state(_sql_connector.connector_id, request.agent_id)

    records = []
    with _connector_guard():
        async for record in _sql_connector.run(
            request.agent_id,
            run_state,
            dsn=request.dsn,
            query=request.query,
            cursor_column=request.cursor_column,
            content_columns=request.content_columns,
            title_column=request.title_column,
            id_column=request.id_column,
            batch_size=request.batch_size,
            initial_cursor=request.initial_cursor,
            source_label=request.source_label,
        ):
            records.append(record)

    # Persist updated cursor for incremental sync on the next call.
    await _save_run_state(
        _sql_connector.connector_id, request.agent_id, run_state,
    )

    if not records:
        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "ingest_sql: agent=%s — no rows after cursor (%.1fms)",
            request.agent_id, latency_ms,
        )
        return IngestSyncResponse(
            success=True,
            agent_id=request.agent_id,
            nodes_created=0,
            nodes_merged=0,
            edges_created=0,
            edges_merged=0,
            nodes=[],
            edges=[],
            latency_ms=round(latency_ms, 2),
        )

    logger.info(
        "ingest_sql: agent=%s rows=%d — running concurrent extraction",
        request.agent_id, len(records),
    )

    refuse_secrets(*(part for r in records for part in (r.text, r.source_uri)))
    author = await author_for(auth, request.agent_id)
    if author.needs_review:
        return await hold(request.agent_id, author, [text_draft(r.text, r.source_uri) for r in records])
    ingest_requests = [
        IngestRequest(text=r.text, agent_id=request.agent_id, source=r.source_uri)
        for r in records
    ]
    responses: list[IngestSyncResponse] = await asyncio.gather(
        *[ingest_text_sync(req, auth=auth) for req in ingest_requests]
    )

    latency_ms = (time.perf_counter() - t0) * 1000
    record_connector_run(_sql_connector.connector_id, records_processed=len(records))
    return IngestSyncResponse(
        success=True,
        agent_id=request.agent_id,
        nodes_created=sum(r.nodes_created for r in responses),
        nodes_merged=sum(r.nodes_merged for r in responses),
        edges_created=sum(r.edges_created for r in responses),
        edges_merged=sum(r.edges_merged for r in responses),
        nodes=[n for r in responses for n in r.nodes],
        edges=[e for r in responses for e in r.edges],
        latency_ms=round(latency_ms, 2),
    )


# ---------------------------------------------------------------------------
# BYOV — Bring Your Own Vectors
# Clients supply a fully-formed GraphPayload instead of raw text, bypassing
# the LLM extraction phase entirely.  Pre-computed embeddings on Node objects
# are respected by EntityResolver (BYOV support).
# ---------------------------------------------------------------------------

class _IngestGraphRequest(GraphPayload):
    """
    GraphPayload extended with routing metadata for direct graph ingest.
    ``agent_id`` determines which agent's namespace receives the nodes/edges.
    """
    agent_id: str = Field(default="default", description="Target agent namespace.")


@router.post(
    "/graph",
    response_model=IngestSyncResponse,
    responses=HELD,
    summary="Direct GraphPayload ingest (BYOV)",
    description=(
        "Push a fully-formed `GraphPayload` directly into the knowledge graph, "
        "**bypassing the LLM text-extraction phase entirely**.\n\n"
        "This endpoint is designed for clients that already hold structured entity/relation "
        "data or have pre-computed their own embeddings (Bring Your Own Vectors).\n\n"
        "**BYOV behaviour** (inherited from `EntityResolver`):\n"
        "- Node carries a valid embedding of the correct dimension → preserved as-is (zero embedding cost).\n"
        "- Node carries an embedding with the wrong dimension → HTTP 422 raised immediately.\n"
        "- Node has no embedding → embedded automatically by the service.\n\n"
        "Deduplication against the existing agent graph is always performed via "
        "`EntityResolver` before writing to Neo4j."
    ),
)
async def ingest_graph(
    request: _IngestGraphRequest,
    auth: Principal = Depends(get_principal),
) -> IngestSyncResponse:
    await authorize(auth, request.agent_id, Action.WRITE)
    t0 = time.perf_counter()

    try:
        # Stamp agent_id onto every node and edge supplied by the client.
        for node in request.nodes:
            node.agent_id = request.agent_id
        for edge in request.edges:
            edge.agent_id = request.agent_id

        payload = GraphPayload(nodes=request.nodes, edges=request.edges)

        # Resolve / deduplicate; raises HTTP 422 on embedding dimension mismatch.
        author = await author_for(auth, request.agent_id)
        if author.needs_review:
            return await hold(request.agent_id, author, [graph_draft(payload)])
        outcome = await _pipeline().ingest_payload(request.agent_id, payload, author=author)
        resolved, result = outcome.payload, outcome.result

        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "BYOV graph ingest: agent=%s nodes_created=%d nodes_merged=%d "
            "edges_created=%d latency=%.1fms",
            request.agent_id,
            result.nodes_created,
            result.nodes_merged,
            result.edges_created,
            latency_ms,
        )

        slim_nodes = [
            SlimNode(
                id=n.id,
                label=n.label,
                type=n.type,
                properties={k: v for k, v in (n.properties or {}).items() if k != "embedding"},
                agent_id=n.agent_id,
            )
            for n in resolved.nodes
        ]
        slim_edges = [
            SlimEdge(
                id=e.id,
                source=e.source_id,
                target=e.target_id,
                relation=e.relation,
                agent_id=e.agent_id,
            )
            for e in resolved.edges
        ]

        return IngestSyncResponse(
            success=True,
            agent_id=request.agent_id,
            nodes_created=result.nodes_created,
            nodes_merged=result.nodes_merged,
            edges_created=result.edges_created,
            edges_merged=result.edges_merged,
            nodes=slim_nodes,
            edges=slim_edges,
            latency_ms=round(latency_ms, 2),
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Unexpected error during BYOV graph ingest")
        raise failure(exc)


class _BatchBody(_BaseModel):
    agent_id: str = Field(default="default", description="Target agent namespace.")
    payloads: Annotated[
        list[GraphPayload],
        Field(max_length=100, description="List of GraphPayload objects to ingest (max 100)."),
    ]


class _BatchIngestResponse(_BaseModel):
    success: bool
    agent_id: str
    payloads_processed: int
    nodes_created: int
    nodes_merged: int
    edges_created: int
    edges_merged: int
    latency_ms: float


@router.post(
    "/graph/batch",
    response_model=_BatchIngestResponse,
    responses=HELD,
    summary="Batch GraphPayload ingest (BYOV)",
    description=(
        "Push up to **100** `GraphPayload` objects in a single request, "
        "bypassing the LLM extraction phase.\n\n"
        "All payloads are resolved concurrently via `asyncio.gather` — each "
        "payload's deduplication and (optional) embedding call runs in parallel, "
        "so a batch of N payloads completes in roughly the time of one rather "
        "than N × one.\n\n"
        "After resolution the entire batch is written to Neo4j in a **single "
        "transaction** via `GraphService.write_graph_batch()` for maximum "
        "throughput.\n\n"
        "**Limits:** maximum 100 payloads per request (HTTP 422 if exceeded).\n\n"
        "**BYOV behaviour** is identical to `POST /ingest/graph`: correct-dimension "
        "embeddings are preserved; wrong-dimension embeddings raise HTTP 422 immediately."
    ),
)
async def ingest_graph_batch(
    body: _BatchBody,
    auth: Principal = Depends(get_principal),
) -> _BatchIngestResponse:
    await authorize(auth, body.agent_id, Action.WRITE)
    t0 = time.perf_counter()

    if not body.payloads:
        raise HTTPException(status_code=422, detail="payloads must not be empty.")

    try:
        # Stamp agent_id onto all nodes/edges in every payload.
        for payload in body.payloads:
            for node in payload.nodes:
                node.agent_id = body.agent_id
            for edge in payload.edges:
                edge.agent_id = body.agent_id

        # Resolve concurrently, then write everything in one Neo4j transaction.
        pipeline = _pipeline()
        author = await author_for(auth, body.agent_id)
        if author.needs_review:
            merged = GraphPayload(
                nodes=[node for p in body.payloads for node in p.nodes],
                edges=[edge for p in body.payloads for edge in p.edges],
            )
            return await hold(body.agent_id, author, [graph_draft(merged)])
        prepared = await asyncio.gather(
            *[pipeline.prepare_payload(body.agent_id, p, author=author) for p in body.payloads]
        )
        resolved_payloads: list[GraphPayload] = [item.payload for item in prepared]
        result = await pipeline.commit_many(list(prepared))

        latency_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "BYOV batch ingest: agent=%s payloads=%d nodes_created=%d "
            "nodes_merged=%d edges_created=%d latency=%.1fms",
            body.agent_id,
            len(body.payloads),
            result.nodes_created,
            result.nodes_merged,
            result.edges_created,
            latency_ms,
        )

        return _BatchIngestResponse(
            success=True,
            agent_id=body.agent_id,
            payloads_processed=len(resolved_payloads),
            nodes_created=result.nodes_created,
            nodes_merged=result.nodes_merged,
            edges_created=result.edges_created,
            edges_merged=result.edges_merged,
            latency_ms=round(latency_ms, 2),
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Unexpected error during BYOV batch graph ingest")
        raise failure(exc)
