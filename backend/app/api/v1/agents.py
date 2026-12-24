"""
Agents API endpoints: create and manage agent namespaces with API keys.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import AsyncIterator, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import settings
from app.core.authz import (
    Action,
    KBRole,
    OrgAction,
    Principal,
    accessible_kbs,
    authorize,
    get_principal,
    kb_actions,
    require_org,
)
from app.core.kv import bump_cache_generation
from app.models.requests import AgentCreateRequest
from app.models.responses import (
    AgentImportResponse,
    AgentListResponse,
    AgentResponse,
    APIResponse,
    DeleteInteractionsResponse,
    RotateKeyResponse,
)
from app.models.schemas import Agent
from app.services.archive import Importer, export_lines, restore_settings
from app.services.audit_store import AuditStore
from app.services.embedding_service import EmbeddingService
from app.services.identity_service import get_identity_service
from app.services.purge_service import purge_clickhouse, purge_kb
from app.services.sleep_service import SleepBusy, SleepOrchestrator, latest_report

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Lazy singletons
# ---------------------------------------------------------------------------

def _get_graph_service():
    from app.services.graph_service import get_graph_service

    return get_graph_service()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _save_agent(agent: Agent) -> None:
    async with _get_graph_service()._driver.session() as session:
        await session.run(
            """
            MERGE (a:SystemAgent {agent_id: $id})
            ON CREATE SET a.created_at = $created_at
            SET a.name = $name, a.description = $description, a.tenant_id = $tenant_id,
                a.clearance_level = $clearance_level, a.interaction_memory = $interaction_memory
            """,
            id=agent.id,
            created_at=agent.created_at.isoformat(),
            name=agent.name,
            description=agent.description,
            tenant_id=agent.tenant_id,
            clearance_level=agent.clearance_level,
            interaction_memory=agent.interaction_memory,
        )


def _record_to_agent(props: dict) -> Agent:
    return Agent(
        id=props["agent_id"],
        name=props.get("name") or props["agent_id"],
        description=props.get("description"),
        tenant_id=props.get("tenant_id") or "default",
        clearance_level=int(props.get("clearance_level") or 1),
        interaction_memory=bool(props.get("interaction_memory", False)),
        created_at=props.get("created_at") or datetime.now(timezone.utc),
        memory_mode=props.get("memory_mode") or settings.default_memory_mode,
        supersede=bool(props.get("supersede", settings.default_supersession)),
        consolidation_interval_hours=int(props.get("consolidation_interval_hours") or 0),
    )


async def _load_agent(agent_id: str) -> Optional[Agent]:
    async with _get_graph_service()._driver.session() as session:
        result = await session.run(
            "MATCH (a:SystemAgent {agent_id: $id}) RETURN properties(a) AS p", id=agent_id
        )
        record = await result.single()
    return _record_to_agent(record["p"]) if record else None


async def _attach_to_org(auth: Principal, agent_id: str) -> None:
    """Put a new KB in the caller's org and make the caller its steward."""
    identity = get_identity_service()
    if auth.insecure:
        await identity.ensure_org(auth.org_id)
    await identity.attach_kb(auth.org_id, agent_id, creator_id=None if auth.insecure else auth.id)


async def _issue_kb_key(auth: Principal, agent: Agent, role: str) -> str:
    created = await get_identity_service().create_service_account(
        auth.org_id,
        agent.id,
        f"{agent.name}-key",
        role=role,
        clearance_level=agent.clearance_level,
        created_by=auth.id,
        kb_default=True,
    )
    return created["api_key"]


# Bytes read from an uploaded file at a time.
_IMPORT_CHUNK_SIZE = 65_536


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("", response_model=AgentResponse, status_code=201)
async def create_agent(
    request: AgentCreateRequest,
    auth: Principal = Depends(get_principal),
):
    """
    Create a knowledge base. The caller becomes its steward, and the response
    carries a key for a service account bound to it, shown only once.

    Nobody can create a KB above their own clearance.
    """
    await require_org(auth, OrgAction.CREATE_KB)
    if request.clearance_level > auth.clearance_level:
        raise HTTPException(status_code=403, detail="Cannot exceed your own clearance level.")

    agent = Agent(
        name=request.name,
        description=request.description,
        tenant_id=request.tenant_id,
        clearance_level=request.clearance_level,
        interaction_memory=request.interaction_memory,
        created_at=datetime.now(timezone.utc),
    )
    graph = _get_graph_service()
    try:
        await graph.create_agent_node(agent_id=agent.id, name=agent.name)
        await _save_agent(agent)
        async with graph._driver.session() as _session:
            await _session.run(
                "MATCH (a:SystemAgent {agent_id: $aid}) "
                "SET a.memory_mode = $mode, "
                "    a.consolidation_interval_hours = $interval, a.supersede = $supersede, "
                "    a.supersede_with_reviews = $with_reviews",
                aid=agent.id,
                mode=settings.default_memory_mode,
                interval=settings.default_consolidation_interval_hours,
                supersede=bool(settings.default_supersession),
                with_reviews=settings.default_supersession is None or None,
            )
        await _attach_to_org(auth, agent.id)
        raw_key = await _issue_kb_key(auth, agent, request.key_role.value)
    except Exception as exc:
        logger.exception("Failed to create agent %s: %s", agent.id, exc)
        raise HTTPException(status_code=500, detail="Failed to create the knowledge base.")

    logger.info("Created agent %s (%s)", agent.id, agent.name)
    return AgentResponse(success=True, agent=agent.model_copy(update={"api_key": raw_key}))


class MemoryModeUpdate(BaseModel):
    memory_mode: str  # "off" | "on"


@router.post("/{agent_id}/memory-mode", response_model=APIResponse)
async def set_memory_mode(
    agent_id: str,
    body: MemoryModeUpdate,
    auth: Principal = Depends(get_principal),
):
    """
    Switch an agent's memory mode at any time.

    - ``on``  synaptic retrieval that learns from usage (auto-reinforcement +
              decay) and still accepts explicit spaider.feedback.
    - ``off`` classic retrieval, no synaptic scoring or auto-reinforcement.

    Takes effect on the next query. Existing ``utility_weight`` values are
    preserved across a switch (turning off freezes them; turning on resumes).
    """
    await authorize(auth, agent_id, Action.EDIT)
    mode = body.memory_mode
    if mode not in ("off", "on"):
        raise HTTPException(status_code=422, detail="memory_mode must be 'off' or 'on'.")
    try:
        graph = _get_graph_service()
        async with graph._driver.session() as _session:
            result = await _session.run(
                "MERGE (a:SystemAgent {agent_id: $aid}) SET a.memory_mode = $mode "
                "RETURN a.agent_id AS aid",
                aid=agent_id,
                mode=mode,
            )
            record = await result.single()
        if record is None:
            raise HTTPException(
                status_code=404, detail=f"No SystemAgent node for agent {agent_id}."
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not set memory_mode: {exc}")

    logger.info("Set memory_mode=%s for agent %s", mode, agent_id)
    return APIResponse(
        success=True,
        message=f"memory_mode set to '{mode}'",
        data={"memory_mode": mode},
    )


@router.get("/{agent_id}/memory-mode", response_model=APIResponse)
async def get_memory_mode(agent_id: str, auth: Principal = Depends(get_principal)):
    """
    Read an agent's current memory mode (``off`` | ``on``).

    Falls back to the configured default when the SystemAgent node carries no
    explicit value (e.g. an agent created before this field existed).
    """
    await authorize(auth, agent_id, Action.READ)
    try:
        graph = _get_graph_service()
        async with graph._driver.session() as _session:
            result = await _session.run(
                "MATCH (a:SystemAgent {agent_id: $aid}) "
                "RETURN coalesce(a.memory_mode, $default) AS mode",
                aid=agent_id,
                default=settings.default_memory_mode,
            )
            record = await result.single()
        mode = record["mode"] if record else settings.default_memory_mode
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not read memory_mode: {exc}")

    return APIResponse(success=True, message=mode, data={"memory_mode": mode})


# ---------------------------------------------------------------------------
# Per-agent hibernation (autonomous consolidation cadence)
# ---------------------------------------------------------------------------


class ConsolidationConfigUpdate(BaseModel):
    interval_hours: int  # 0 = off; 1 = hourly, 24 = daily, 168 = weekly


@router.get("/{agent_id}/consolidation", response_model=APIResponse)
async def get_consolidation_config(agent_id: str, auth: Principal = Depends(get_principal)):
    """
    Read an agent's hibernation cadence.

    Returns ``interval_hours`` (0 = off) and ``last_consolidated_at`` (ISO
    string or null). Falls back to the configured default when unset.
    """
    await authorize(auth, agent_id, Action.READ)
    try:
        graph = _get_graph_service()
        async with graph._driver.session() as _session:
            result = await _session.run(
                "MATCH (a:SystemAgent {agent_id: $aid}) "
                "RETURN coalesce(a.consolidation_interval_hours, $default) AS interval_hours, "
                "       toString(a.last_consolidated_at) AS last_consolidated_at",
                aid=agent_id,
                default=settings.default_consolidation_interval_hours,
            )
            record = await result.single()
        if record is None:
            interval_hours = settings.default_consolidation_interval_hours
            last = None
        else:
            interval_hours = int(record["interval_hours"])
            last = record["last_consolidated_at"]
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not read consolidation config: {exc}")

    return APIResponse(
        success=True,
        message=f"{interval_hours}h",
        data={"interval_hours": interval_hours, "last_consolidated_at": last},
    )


@router.post("/{agent_id}/consolidation", response_model=APIResponse)
async def set_consolidation_config(
    agent_id: str,
    body: ConsolidationConfigUpdate,
    auth: Principal = Depends(get_principal),
):
    """
    Set an agent's hibernation cadence.

    ``interval_hours``: 0 = off, 1 = hourly, 24 = daily, 168 = weekly (any
    value in [0, 8760] is accepted). The scheduler runs a per-agent pass once
    the interval has elapsed since ``last_consolidated_at``.
    """
    await authorize(auth, agent_id, Action.EDIT)
    hours = body.interval_hours
    if hours < 0 or hours > 8760:
        raise HTTPException(status_code=422, detail="interval_hours must be between 0 and 8760.")
    try:
        graph = _get_graph_service()
        async with graph._driver.session() as _session:
            result = await _session.run(
                "MERGE (a:SystemAgent {agent_id: $aid}) "
                "SET a.consolidation_interval_hours = $hours "
                "RETURN a.agent_id AS aid",
                aid=agent_id,
                hours=hours,
            )
            record = await result.single()
        if record is None:
            raise HTTPException(
                status_code=404, detail=f"No SystemAgent node for agent {agent_id}."
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not set consolidation config: {exc}")

    logger.info("Set consolidation_interval_hours=%d for agent %s", hours, agent_id)
    return APIResponse(
        success=True,
        message=f"cadence set to {hours}h",
        data={"interval_hours": hours},
    )


@router.post("/{agent_id}/consolidate-now", response_model=APIResponse)
async def consolidate_now(agent_id: str, auth: Principal = Depends(get_principal)):
    """
    Run a consolidation (hibernation) pass for one agent immediately.

    Runs the same passes as the scheduled cadence (prune orphans, fuse
    duplicates, decay unused synapses, optional inverse-edge proposal) and
    stamps ``last_consolidated_at``.
    """
    await authorize(auth, agent_id, Action.EDIT)
    try:
        graph = _get_graph_service()
        from app.workers.rem_sleep_worker import REMSleepWorker
        worker = REMSleepWorker(graph._driver)
        report = await worker.consolidate_agent_now(agent_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Consolidation failed: {exc}")

    return APIResponse(success=True, message="consolidation complete", data=report)


@router.get("/{agent_id}/snapshot")
async def get_snapshot(
    agent_id: str,
    limit: int = Query(default=5000, ge=1, le=50000),
    auth: Principal = Depends(get_principal),
):
    """A compact copy of this KB's knowledge for offline use on a device."""
    await authorize(auth, agent_id, Action.READ)
    async with _get_graph_service()._driver.session() as session:
        result = await session.run(
            """
            MATCH (n:SpaiderNode {agent_id: $kb})
            WHERE coalesce(n.clearance_level, 1) <= $max_clearance
              AND NOT n:SystemAgent
              AND NOT coalesce(n.superseded, false)
              AND coalesce(n.status, 'active') = 'active'
            RETURN n.id AS id, n.label AS label, n.type AS type, n.description AS description
            ORDER BY coalesce(n.energy_level, 1.0) DESC, n.id LIMIT $limit
            """,
            kb=agent_id,
            max_clearance=auth.clearance_level,
            limit=limit,
        )
        nodes = [dict(record) async for record in result]
    return {"agent_id": agent_id, "nodes": nodes}


@router.post("/{agent_id}/sleep")
async def run_sleep(agent_id: str, auth: Principal = Depends(get_principal)):
    """Run the full sleep cycle for this KB now and return its report (counts only)."""
    await authorize(auth, agent_id, Action.MANAGE)
    try:
        report = await SleepOrchestrator(_get_graph_service()).run(agent_id)
    except SleepBusy:
        raise HTTPException(status_code=409, detail="This knowledge base is already sleeping.")
    return report


@router.get("/{agent_id}/sleep/report")
async def get_sleep_report(agent_id: str, auth: Principal = Depends(get_principal)):
    """The most recent sleep report for this KB."""
    await authorize(auth, agent_id, Action.READ)
    report = await latest_report(_get_graph_service()._driver, agent_id)
    if report is None:
        raise HTTPException(status_code=404, detail="This knowledge base has not slept yet.")
    return report


# ---------------------------------------------------------------------------
# Per-agent supersession (contradiction / update resolution)
# ---------------------------------------------------------------------------


class SupersedeUpdate(BaseModel):
    supersede: bool


@router.get("/{agent_id}/supersession", response_model=APIResponse)
async def get_supersession(agent_id: str, auth: Principal = Depends(get_principal)):
    """Read whether this agent supersedes updated facts (archive off | working on)."""
    await authorize(auth, agent_id, Action.READ)
    try:
        graph = _get_graph_service()
        async with graph._driver.session() as _session:
            result = await _session.run(
                "MATCH (a:SystemAgent {agent_id: $aid}) "
                "RETURN coalesce(a.supersede, $d) AS supersede",
                aid=agent_id,
                d=bool(settings.default_supersession),
            )
            record = await result.single()
        supersede = bool(record["supersede"]) if record else bool(settings.default_supersession)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not read supersede: {exc}")

    return APIResponse(success=True, message=str(supersede), data={"supersede": supersede})


@router.post("/{agent_id}/supersession", response_model=APIResponse)
async def set_supersession(
    agent_id: str,
    body: SupersedeUpdate,
    auth: Principal = Depends(get_principal),
):
    """
    Turn supersession on/off for an agent.

    - ``on``  working memory: a fact that updates a functional attribute (new
              CEO, moved HQ) supersedes the prior one, so retrieval returns the
              current value.
    - ``off`` archive memory: keep the full history; nothing is superseded.
    """
    await authorize(auth, agent_id, Action.EDIT)
    try:
        graph = _get_graph_service()
        async with graph._driver.session() as _session:
            result = await _session.run(
                "MERGE (a:SystemAgent {agent_id: $aid}) SET a.supersede = $supersede "
                "REMOVE a.supersede_with_reviews "  # somebody has chosen
                "RETURN a.agent_id AS aid",
                aid=agent_id,
                supersede=body.supersede,
            )
            record = await result.single()
        if record is None:
            raise HTTPException(
                status_code=404, detail=f"No SystemAgent node for agent {agent_id}."
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not set supersede: {exc}")

    logger.info("Set supersede=%s for agent %s", body.supersede, agent_id)
    return APIResponse(
        success=True,
        message=f"supersede set to {body.supersede}",
        data={"supersede": body.supersede},
    )


async def _lines(file: UploadFile) -> AsyncIterator[str]:
    """The lines of an upload, holding one chunk and one unfinished line in memory."""
    buffer = b""
    while chunk := await file.read(_IMPORT_CHUNK_SIZE):
        *complete, buffer = (buffer + chunk).split(b"\n")
        for line in complete:
            yield line.decode("utf-8", errors="replace").strip()
    yield buffer.decode("utf-8", errors="replace").strip()


async def _import_target(
    auth: Principal, metadata: dict, merge: bool, target_agent_id: Optional[str]
) -> tuple[str, str]:
    """The KB a file goes into, created if need be, and the key issued for a new one."""
    if target_agent_id:
        if await _load_agent(target_agent_id) is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"target_agent_id '{target_agent_id}' not found. Create the agent first via POST /agents, "
                    "or omit target_agent_id to create a new agent from the file."
                ),
            )
        await authorize(auth, target_agent_id, Action.MANAGE)
        return target_agent_id, ""

    agent_id = metadata.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id:
        raise HTTPException(status_code=400, detail="Malformed NDJSON: metadata line missing agent_id.")
    if await _load_agent(agent_id) is not None:
        if not merge:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Agent '{agent_id}' already exists. Pass ?merge=true to merge into the existing namespace, "
                    "or ?target_agent_id=<id> to import into a different agent."
                ),
            )
        # The id comes from the uploaded file, so it could name anyone's KB.
        await authorize(auth, agent_id, Action.MANAGE)
        return agent_id, ""

    agent = Agent(
        id=agent_id,
        name=metadata.get("agent_name") or "Imported Agent",
        description=metadata.get("agent_description"),
        tenant_id=metadata.get("tenant_id") or "default",
        clearance_level=min(int(metadata.get("clearance_level") or 1), auth.clearance_level),
        interaction_memory=bool(metadata.get("interaction_memory", False)),
        created_at=datetime.now(timezone.utc),
    )
    graph = _get_graph_service()
    await graph.create_agent_node(agent_id=agent_id, name=agent.name)
    await _save_agent(agent)
    await restore_settings(graph._driver, agent_id, metadata)
    await _attach_to_org(auth, agent_id)
    return agent_id, await _issue_kb_key(auth, agent, KBRole.EDITOR.value)


@router.post(
    "/import",
    response_model=AgentImportResponse,
    status_code=200,
    summary="Restore or copy a KB from an exported file",
    description=(
        "Reads a file written by `GET /{agent_id}/export`, line by line.\n\n"
        "Without parameters the KB is created again under its old id, with its settings and a new key "
        "(409 if it exists). `merge=true` adds what an existing KB is missing. `target_agent_id` copies "
        "the content into another existing KB, under new ids.\n\n"
        "Importing only adds: an entry that is already there keeps its present state, so an older file does "
        "not bring back what was retired since. It does bring back what was deleted since. Retired facts, dates "
        "and clearance levels are kept as they were. Nodes without a usable embedding get a new one.\n\n"
        "Past questions and answers are not imported and count as `skipped`. Imported content does not wait "
        "for review."
    ),
)
async def import_agent_graph(
    file: UploadFile = File(..., description=".ndjson file from GET /{agent_id}/export"),
    merge: bool = Query(False, description="Add to the KB the file came from if it still exists, instead of a 409."),
    target_agent_id: Optional[str] = Query(
        None, description="Copy into this existing KB instead. Doing it twice adds nothing the second time."
    ),
    auth: Principal = Depends(get_principal),
):
    # The file can create a KB and names it itself, so this is for org admins.
    await require_org(auth, OrgAction.ADMIN)

    importer: Optional[Importer] = None
    unreadable = 0
    agent_id = new_api_key = ""
    async for line in _lines(file):
        if not line:
            continue
        try:
            envelope = json.loads(line)
        except ValueError:
            envelope = None
        if not isinstance(envelope, dict):
            unreadable += 1
            continue
        kind, data = envelope.get("type"), envelope.get("data")
        if importer is None:
            if kind != "metadata" or not isinstance(data, dict):
                raise HTTPException(
                    status_code=400, detail="Malformed NDJSON: first non-blank line must be a metadata record."
                )
            agent_id, new_api_key = await _import_target(auth, data, merge, target_agent_id)
            importer = Importer(
                _get_graph_service()._driver,
                agent_id,
                format_version=str(data.get("format_version") or "1.0"),
                copy=bool(target_agent_id),
                embed=EmbeddingService().embed_batch,
            )
        elif kind == "metadata":
            raise HTTPException(status_code=400, detail="Malformed NDJSON: duplicate metadata line.")
        else:
            await importer.add(str(kind), data)

    if importer is None:
        raise HTTPException(status_code=400, detail="Empty or invalid NDJSON file — no metadata line found.")
    warnings = await importer.finish()
    await bump_cache_generation(agent_id)
    counts = {
        "nodes_restored": importer.added["node"],
        "edges_restored": importer.added["edge"],
        "episodes_restored": importer.added["episode"],
        "unchanged": importer.unchanged,
        "skipped": importer.skipped + unreadable,
    }
    await AuditStore(_get_graph_service()._driver).record_event(
        workflow_id=f"import:{agent_id}",
        agent_id=agent_id,
        event_type="kb_imported",
        payload={"actor_id": auth.id, "counts": counts},
    )
    logger.info("Imported into %s: %s", agent_id, counts)
    return AgentImportResponse(success=True, agent_id=agent_id, new_api_key=new_api_key, warnings=warnings, **counts)


@router.post("/{agent_id}/rotate-key", response_model=RotateKeyResponse)
async def rotate_api_key(
    agent_id: str,
    auth: Principal = Depends(get_principal),
) -> RotateKeyResponse:
    """
    Rotate the agent's API key: revoke the current credential and issue a new one.

    The Neo4j knowledge graph is keyed on ``agent_id``, so rotation leaves every
    node, edge, and embedding untouched by design — only the ``spaider:apikey:*``
    Redis slot changes.
    """
    await authorize(auth, agent_id, Action.MANAGE)
    existing = await _load_agent(agent_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    identity = get_identity_service()
    service_account = await identity.default_service_account(agent_id)
    if service_account is None:
        raw_api_key = await _issue_kb_key(auth, existing, KBRole.EDITOR.value)
    else:
        raw_api_key = await identity.rotate_key(service_account)

    logger.info("Rotated API key for agent %s", agent_id)
    return RotateKeyResponse(agent_id=agent_id, api_key=raw_api_key)


@router.get("", response_model=AgentListResponse)
async def list_agents(auth: Principal = Depends(get_principal)):
    """List the knowledge bases the caller can read, and what the caller may do with each."""
    ids = await accessible_kbs(auth)
    async with _get_graph_service()._driver.session() as session:
        result = await session.run(
            """
            MATCH (a:SystemAgent)
            WHERE $ids IS NULL OR a.agent_id IN $ids
            RETURN properties(a) AS p,
                   [(:Principal {id: $me})-[:IN_GROUP*0..1]->(:Principal)-[role:HAS_ROLE]->(a) | role.role] AS roles
            """,
            ids=ids,
            me=auth.id,
        )
        agents = [
            _record_to_agent(record["p"]).model_copy(update={"actions": kb_actions(auth, record["roles"])})
            async for record in result
        ]
    agents.sort(key=lambda a: a.created_at.isoformat())
    return AgentListResponse(agents=agents, total=len(agents))


@router.delete(
    "/{agent_id}/interactions",
    response_model=DeleteInteractionsResponse,
    summary="Wipe episodic memory for an agent",
    description=(
        "Hard-delete every `InteractionNode` that belongs to this agent. "
        "All associated `BELONGS_TO_AGENT` and `INFORMED_BY` relationships are "
        "removed automatically via `DETACH DELETE`.\n\n"
        "**SpaiderNodes are never affected** — only episodic memory records.\n\n"
        "Returns the count of deleted `InteractionNode` objects."
    ),
)
async def delete_agent_interactions(agent_id: str, auth: Principal = Depends(get_principal)):
    await authorize(auth, agent_id, Action.MANAGE)
    existing = await _load_agent(agent_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    graph = _get_graph_service()
    try:
        deleted_count = await graph.delete_agent_interactions(agent_id)
    except Exception as exc:
        logger.exception(
            "Failed to delete interactions for agent %s: %s", agent_id, exc
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete interaction memory: {exc}",
        )

    logger.info(
        "Wiped episodic memory for agent %s (%d nodes deleted)",
        agent_id, deleted_count,
    )
    return DeleteInteractionsResponse(
        success=True,
        agent_id=agent_id,
        deleted_count=deleted_count,
    )


@router.get(
    "/{agent_id}/export",
    summary="Save a KB to a file",
    description=(
        "Streams everything the caller's clearance allows as NDJSON: one `metadata` line with the KB's settings, "
        "then `node`, `edge`, `episode`, `interaction` and `informed_by` lines with every stored field, retired "
        "facts included.\n\n"
        "Proposals waiting for review are not part of it, nor is the record that lets an earlier decision be "
        "undone. With `include_embeddings=false` the file is about 6 KB per node smaller, and an import "
        "computes them again."
    ),
    response_class=StreamingResponse,
)
async def export_agent_graph_ndjson(
    agent_id: str,
    include_embeddings: bool = Query(True, description="Include embedding vectors."),
    auth: Principal = Depends(get_principal),
):
    await authorize(auth, agent_id, Action.MANAGE)
    agent = await _load_agent(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    return StreamingResponse(
        export_lines(
            _get_graph_service()._driver, agent, embeddings=include_embeddings, clearance=auth.clearance_level
        ),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="spaider_agent_{agent_id}.ndjson"'},
    )


@router.get("/{agent_id}", response_model=AgentResponse)
async def get_agent(agent_id: str, auth: Principal = Depends(get_principal)):
    """Retrieve agent details. API key is redacted."""
    await authorize(auth, agent_id, Action.READ)
    try:
        agent = await _load_agent(agent_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    agent.api_key = None
    return AgentResponse(success=True, agent=agent)


@router.put("/{agent_id}", response_model=AgentResponse)
async def update_agent(
    agent_id: str,
    request: AgentCreateRequest,
    auth: Principal = Depends(get_principal),
):
    """Update an existing agent's metadata."""
    await authorize(auth, agent_id, Action.EDIT)
    existing = await _load_agent(agent_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    # Update mutable fields; preserve id, api_key, and created_at
    existing.name = request.name
    existing.description = request.description
    existing.tenant_id = request.tenant_id
    existing.interaction_memory = request.interaction_memory
    # Clearance decides what the KB can see, so only org admins may change it,
    # and never beyond their own level.
    if auth.is_org_admin or auth.insecure:
        if request.clearance_level > auth.clearance_level:
            raise HTTPException(status_code=403, detail="Cannot exceed your own clearance level.")
        existing.clearance_level = request.clearance_level

    try:
        await _save_agent(existing)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    # Sync clearance_level to Neo4j SystemAgent node
    try:
        graph = _get_graph_service()
        async with graph._driver.session() as _session:
            await _session.run(
                "MATCH (a:SystemAgent {agent_id: $aid}) "
                "SET a.clearance_level = $level",
                aid=agent_id,
                level=existing.clearance_level,
            )
    except Exception as exc:
        logger.warning("Could not sync clearance_level to Neo4j for %s: %s", agent_id, exc)

    existing.api_key = None
    logger.info("Updated agent %s (clearance_level=%d)", agent_id, existing.clearance_level)
    return AgentResponse(success=True, agent=existing)


@router.delete("/{agent_id}", response_model=APIResponse)
async def delete_agent(agent_id: str, auth: Principal = Depends(get_principal)):
    """
    Delete an agent and its entire knowledge graph from Neo4j.
    This is irreversible.
    """
    await authorize(auth, agent_id, Action.MANAGE)
    existing = await _load_agent(agent_id)
    # Even if the agent record doesn't exist, we should try to clean up any orphaned graph data.
    # existing might be None if the agent was partially deleted before.

    try:
        await purge_clickhouse(agent_id)
    except Exception as exc:  # noqa: BLE001 — nothing was deleted so far, so it can simply be tried again
        logger.error("ClickHouse did not delete the rows of %s: %s", agent_id, exc)
        raise HTTPException(
            status_code=503, detail="The audit store is unavailable, so nothing was deleted. Try again."
        )

    # Roles and keys go first: if the purge below fails, nobody can keep using
    # a half-deleted KB, and the roles still exist only as long as the node does.
    await get_identity_service().detach_kb(agent_id)

    graph = _get_graph_service()
    try:
        await purge_kb(graph, agent_id, actor_id=auth.id)
        logger.info("Purged KB %s", agent_id)
    except Exception as exc:
        logger.exception("Could not delete graph data for agent %s: %s", agent_id, exc)
        # We must not proceed with agent record deletion if graph cleanup fails,
        # otherwise we leave ghost nodes in Neo4j that appear in the Multiverse view forever.
        raise HTTPException(status_code=500, detail="Failed to delete agent graph data. Please try again.")

    name = existing.name if existing else "Unknown"
    logger.info("Deleted agent %s (%s)", agent_id, name)
    return APIResponse(
        success=True,
        message=f"Agent '{agent_id}' and its graph data have been permanently deleted.",
    )
