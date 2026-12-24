"""
Replay API endpoints: fetch workflow event logs for deterministic replay and auditing.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.config import settings
from app.core.authz import (
    Action,
    Principal,
    accessible_kbs,
    authorize,
    can,
    get_principal,
    has_org_wide_access,
    resolve_kb,
)
from app.services.audit_result import AuditResult, AuditStoreUnavailable, Before
from app.services.identity_service import get_identity_service

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------


class RecordEventRequest(BaseModel):
    workflow_id: str = Field(..., min_length=1)
    agent_id: Optional[str] = Field(default=None)
    event_type: str = Field(..., min_length=1)
    payload: dict = Field(default_factory=dict)
    graph_state_hash: Optional[str] = None


class RecordEventResponse(BaseModel):
    event_id: str
    workflow_id: str


class WorkflowEventsResponse(BaseModel):
    workflow_id: str
    events: list[dict]
    total: int
    # "kafka" and complete=False mean ClickHouse could not answer and this is
    # only what Kafka still retains.
    source: str = "clickhouse"
    complete: bool = True


class WorkflowSummary(BaseModel):
    workflow_id: str
    agent_id: str
    first_event: str
    last_event: str
    event_count: int
    last_type: Optional[str] = Field(default=None, description="What happened last, as an event type.")
    source: Optional[str] = Field(default=None, description="Where the text came from, if the run stored one.")
    by: Optional[str] = Field(default=None, description="Who did it, or decided it last. Recorded since 0.7.0.")
    by_name: Optional[str] = None


class WorkflowListResponse(BaseModel):
    workflows: list[WorkflowSummary]
    total: int = Field(description="How many runs this answer holds.")
    next: Optional[str] = Field(default=None, description="Pass it as `before` to get older runs. Null at the end.")
    source: str = "clickhouse"
    complete: bool = True


# ---------------------------------------------------------------------------
# Lazy-initialised singleton (concurrency-safe)
# ---------------------------------------------------------------------------

_STORE_UNAVAILABLE = "The audit store is unavailable. Try again shortly."

_replay_service = None
_replay_service_lock = asyncio.Lock()
_replay_unavailable_until: float = 0.0   # monotonic epoch; 0 = never backed off
_REPLAY_RETRY_COOLDOWN = 60.0            # seconds between Kafka reconnect attempts


async def _get_replay_service():
    global _replay_service, _replay_unavailable_until
    async with _replay_service_lock:
        if _replay_service is not None:
            return _replay_service
        import time as _time
        if _time.monotonic() < _replay_unavailable_until:
            # Still within cooldown — skip silently to avoid connection spam
            return None
        try:
            if settings.kafka_bootstrap_servers:
                from app.services.replay_service import ReplayService
                svc = ReplayService()
            else:
                from app.services.audit_store import AuditStore
                from app.services.graph_service import get_graph_service
                svc = AuditStore(get_graph_service()._driver)
            await svc.start()
            _replay_service = svc
            _replay_unavailable_until = 0.0
            logger.info("Replay service initialised")
        except Exception as exc:
            _replay_unavailable_until = _time.monotonic() + _REPLAY_RETRY_COOLDOWN
            logger.debug(
                "Replay service unavailable (retry in %.0fs): %s",
                _REPLAY_RETRY_COOLDOWN, exc,
            )
    return _replay_service


async def shutdown_replay_service() -> None:
    """Stop the replay service producer. Called from app lifespan shutdown."""
    global _replay_service
    async with _replay_service_lock:
        if _replay_service is not None:
            await _replay_service.stop()
            _replay_service = None


async def get_replay_service():
    """Public accessor for the replay service singleton.

    Importable by other modules (ingest, query) so they can emit workflow
    events directly without going through the HTTP endpoint.  Returns None
    when Kafka is unavailable — callers must treat that as a no-op.
    """
    return await _get_replay_service()


def _local_store():
    from app.services.audit_store import AuditStore
    from app.services.graph_service import get_graph_service

    return AuditStore(get_graph_service()._driver)


async def _from_every_store(read: Callable[[Any], Awaitable[list]]) -> AuditResult:
    """What ``read`` finds in the audit log.

    With Kafka, ingests and queries are in ClickHouse, but decisions of people (reviews, deletions,
    grants, imports) are always written to Neo4j, in the same place as what they decided about.
    """
    from app.services.audit_store import AuditStore

    service = await _get_replay_service()
    if isinstance(service, AuditStore):
        return AuditResult(await read(service))
    try:
        if service is None:
            raise AuditStoreUnavailable("no connection")
        streamed = await read(service)
        source, complete = getattr(streamed, "source", "clickhouse"), getattr(streamed, "complete", True)
    except AuditStoreUnavailable:
        streamed, source, complete = [], "neo4j", False
    local = await read(_local_store())
    if not complete and not streamed and not local:
        # An empty list would be a guess that looks like an answer.
        raise HTTPException(status_code=503, detail=_STORE_UNAVAILABLE)
    return AuditResult([*streamed, *local], source=source, complete=complete)


async def usage_from_every_store(agent_id: str, since: str) -> tuple[list[dict], bool]:
    """Counts of use from the same places as the log itself, and whether all of them answered."""
    from app.services.audit_store import AuditStore

    service = await _get_replay_service()
    if isinstance(service, AuditStore):
        return await service.usage(agent_id, since), True
    local = await _local_store().usage(agent_id, since)
    try:
        if service is None:
            raise AuditStoreUnavailable("no connection")
        return [*await service.usage(agent_id, since), *local], True
    except AuditStoreUnavailable:
        return local, False


def _moment(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _parse_before(value: Optional[str]) -> Before:
    if not value:
        return None
    at, _, workflow_id = value.partition("|")
    try:
        return _moment(at).astimezone(timezone.utc).isoformat(), workflow_id
    except ValueError:
        raise HTTPException(status_code=422, detail="before must be the `next` of an earlier answer.")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("/events", response_model=RecordEventResponse, status_code=201)
async def record_event(
    request: RecordEventRequest,
    auth: Principal = Depends(get_principal),
):
    """Record a workflow event for later replay/audit."""
    svc = await _get_replay_service()
    if svc is None:
        raise HTTPException(status_code=503, detail="Replay service unavailable.")

    target = resolve_kb(auth, request.agent_id)
    if target is not None:
        # Audit history is only as good as who can add to it.
        await authorize(auth, target, Action.MANAGE)
    effective_agent_id = target or settings.kafka_agent_namespace
    try:
        event_id = await svc.record_event(
            workflow_id=request.workflow_id,
            agent_id=effective_agent_id,
            event_type=request.event_type,
            payload=request.payload,
            graph_state_hash=request.graph_state_hash,
        )
        return RecordEventResponse(event_id=event_id, workflow_id=request.workflow_id)
    except Exception as exc:
        logger.error("Failed to record event: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/workflows", response_model=WorkflowListResponse)
async def list_workflows(
    agent_id: Optional[str] = Query(None, description="Filter by agent ID"),
    limit: int = Query(50, ge=1, le=200),
    before: Optional[str] = Query(None, description="`next` of the previous page, for older runs."),
    auth: Principal = Depends(get_principal),
):
    """List what happened, newest first: ingests, questions, reviews, deletions, grants.

    Requires the audit permission on the KB. An omitted ``agent_id`` means the
    caller's default KB or, for a key without one, every KB it can audit.
    """
    start = _parse_before(before)
    allowed: Optional[list[str]] = None
    if agent_id is None and auth.default_kb is None and not auth.insecure:
        allowed = await accessible_kbs(auth, Action.AUDIT)
        if not allowed and not has_org_wide_access(auth, Action.AUDIT):
            # An empty list would read as "no runs yet" to someone who simply may not look.
            raise HTTPException(
                status_code=403,
                detail=(
                    "You do not have access to the audit log of any knowledge base. "
                    "Ask a steward to make you an auditor."
                ),
            )
    else:
        agent_id = resolve_kb(auth, agent_id)
    if agent_id is not None:
        await authorize(auth, agent_id, Action.AUDIT)
        allowed = [agent_id]

    try:
        # One more than asked for shows whether there is another page.
        found = await _from_every_store(
            lambda store: store.list_workflows(agent_ids=allowed, limit=limit + 1, before=start)
        )
        runs = sorted(found, key=lambda run: (_moment(run["last_event"]), run["workflow_id"]), reverse=True)
        shown = runs[:limit]
        names = await get_identity_service().names([run.get("by") for run in shown])
        shown = [{**run, "by_name": names.get(run.get("by") or "")} for run in shown]
        return WorkflowListResponse(
            workflows=shown,
            total=len(shown),
            next=f"{shown[-1]['last_event']}|{shown[-1]['workflow_id']}" if len(runs) > limit else None,
            source=found.source,
            complete=found.complete,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Failed to list workflows: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/workflows/{workflow_id}/events", response_model=WorkflowEventsResponse)
async def get_workflow_events(
    workflow_id: str,
    start_time: Optional[datetime] = Query(None, description="Filter events after this ISO timestamp"),
    end_time: Optional[datetime] = Query(None, description="Filter events before this ISO timestamp"),
    event_types: Optional[str] = Query(None, description="Comma-separated event type filter"),
    limit: int = Query(1000, ge=1, le=10000),
    auth: Principal = Depends(get_principal),
):
    """Fetch the complete event log for a specific workflow run.

    Events on KBs the caller cannot audit are filtered out, so a foreign or
    guessed ``workflow_id`` yields an empty log.
    """
    type_filter = None
    if event_types:
        type_filter = [t.strip() for t in event_types.split(",") if t.strip()]

    try:
        found = await _from_every_store(
            lambda store: store.get_workflow_events(
                workflow_id=workflow_id,
                start_time=start_time,
                end_time=end_time,
                event_types=type_filter,
                limit=limit,
            )
        )
        allowed = {
            kb for kb in {e.get("agent_id") or "" for e in found}
            if await can(auth, kb, Action.AUDIT)
        }
        events = [e for e in found if (e.get("agent_id") or "") in allowed]
        actors = [(e.get("payload") or {}).get("actor_id") for e in events]
        names = await get_identity_service().names(actors)
        events = [{**event, "by_name": names.get(actor or "")} for event, actor in zip(events, actors)]
        return WorkflowEventsResponse(
            workflow_id=workflow_id,
            events=events,
            total=len(events),
            source=found.source,
            complete=found.complete,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Failed to fetch workflow events: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))
