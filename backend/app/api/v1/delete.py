"""
A single node: read it, or delete it for good with an entry in the audit log.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.authz import Action, Principal, authorize, get_principal, resolve_kb
from app.core.clickhouse import erase_answers
from app.core.jobs import spawn
from app.core.kv import bump_cache_generation
from app.models.responses import DeleteNodeResponse, NodeResponse
from app.services.audit_store import AuditStore
from app.services.retirement import Erased, erase_fact, reembed, remaining_mentions

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Lazy singletons
# ---------------------------------------------------------------------------

def _get_graph_service():
    from app.services.graph_service import get_graph_service

    return get_graph_service()


async def _reembed(driver, kb: str, entity_ids: list[str]) -> None:
    from app.services.embedding_service import EmbeddingService

    try:
        await reembed(driver, kb, entity_ids, EmbeddingService().embed_batch)
    except Exception as exc:  # noqa: BLE001 — search by name still finds them
        logger.warning(
            "%d entities in %s have no vector now (%s). Repair with: python -m app.scripts.reembed_agent --agent-id %s",
            len(entity_ids), kb, type(exc).__name__, kb,
        )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/{node_id}", response_model=NodeResponse)
async def get_node(
    node_id: str,
    agent_id: Optional[str] = Query(default=None, description="KB that owns the node; defaults to the key's KB."),
    auth: Principal = Depends(get_principal),
):
    """
    One node of a knowledge base. A fact that was replaced has `superseded: true`.

    A node above your clearance is answered like one that does not exist.
    """
    kb = resolve_kb(auth, agent_id)
    if kb is not None:
        await authorize(auth, kb, Action.READ)
    node = await _get_graph_service().get_node_by_id(node_id, agent_id=kb)
    if node is None or int(node.properties.get("clearance_level") or 1) > auth.clearance_level:
        raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found")
    return NodeResponse(**node.model_dump(include=set(NodeResponse.model_fields)))


@router.delete("/{node_id}", response_model=DeleteNodeResponse)
async def delete_node(
    node_id: str,
    agent_id: Optional[str] = Query(default=None, description="KB that owns the node; defaults to the key's KB."),
    auth: Principal = Depends(get_principal),
):
    """
    Permanently delete a node and all its relationships.

    Deleting a FACT also deletes the raw episode it came from, the relations and
    descriptions extracted from it, and saved answers built on them. An entity
    whose description cannot be traced to a text loses it. Deleting an entity
    removes the entity only. ``remaining_mentions`` counts the stored texts that
    still contain the fact's wording or the entity's name.

    Requires the editor role on the KB that owns the node. Every deletion is
    written to the audit log, without the deleted text.
    """
    graph = _get_graph_service()
    agent_id = resolve_kb(auth, agent_id)

    # Verify the node exists before attempting deletion
    try:
        node = await graph.get_node_by_id(node_id, agent_id=agent_id)
    except Exception as exc:
        logger.error("Error looking up node %s: %s", node_id, exc)
        raise HTTPException(status_code=500, detail=str(exc))

    if not node:
        # Same response as a node the caller may not touch.
        if auth.insecure or auth.is_org_admin:
            raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found")
        raise HTTPException(status_code=403, detail="Not permitted on this knowledge base.")
    await authorize(auth, node.agent_id, Action.EDIT)

    # Older audit entries quote answers, and an answer may quote the fact.
    if node.type == "FACT" and (text := (node.description or node.label or "").strip()):
        try:
            await erase_answers(node.agent_id, text)
        except Exception as exc:  # noqa: BLE001 — nothing was deleted so far, so it can simply be tried again
            logger.error("ClickHouse did not erase answers with node %s: %s", node_id, exc)
            raise HTTPException(
                status_code=503, detail="The audit store is unavailable, so nothing was deleted. Try again."
            )
        await AuditStore(graph._driver).erase_answers(node.agent_id, text)

    # Perform cascade delete. delete_node_cascade returns a DeleteResult
    # object; extract the edge count as an int so it serialises into the
    # audit log, the log line, and the response model (passing the object
    # itself triggered a Pydantic "1 validation error" while the node was
    # already gone).
    is_fact = node.type == "FACT"
    erased = Erased()
    try:
        if is_fact:
            erased = await erase_fact(graph._driver, node.agent_id, node_id)
        result = await graph.delete_node_cascade(node_id, agent_id=node.agent_id)
        deleted_edges = int(getattr(result, "deleted_edges", result) or 0) + erased.edges
    except AttributeError:
        # Fallback to existing delete_node method if delete_node_cascade not yet implemented
        deleted_edges = int(await graph.delete_node(node_id) or 0)
    except Exception as exc:
        logger.exception("Error deleting node %s: %s", node_id, exc)
        raise HTTPException(status_code=500, detail=str(exc))

    try:
        # Answers built from this node must not be served from the cache.
        await bump_cache_generation(node.agent_id)
    except Exception as exc:  # noqa: BLE001 — the delete already happened
        logger.error("Cache generation not bumped after deleting %s: %s", node_id, type(exc).__name__)
    if erased.changed:
        spawn(_reembed(graph._driver, node.agent_id, erased.changed), name=f"reembed:{node.agent_id}")
    try:
        remaining = await remaining_mentions(
            graph._driver, node.agent_id, erased.text if is_fact else node.label, auth.clearance_level
        )
    except Exception as exc:  # noqa: BLE001 — a count, not the deletion
        logger.warning("Could not count remaining mentions of %s: %s", node_id, type(exc).__name__)
        remaining = 0

    # Build audit entry
    audit_entry = {
        "event": "node_deleted",
        "node_id": node_id,
        # A fact's label is its text, which the log must not keep.
        "node_label": "[deleted fact]" if is_fact else node.label,
        "node_type": node.type,
        "agent_id": node.agent_id,
        "actor_id": auth.id,
        "deleted_edges": deleted_edges,
        "deleted_episodes": erased.episodes,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    try:
        await AuditStore(graph._driver).record_event(
            workflow_id=f"delete:{node_id}",
            agent_id=node.agent_id,
            event_type="node_deleted",
            payload=audit_entry,
        )
    except Exception as exc:  # noqa: BLE001 — the delete already happened
        logger.error("Failed to persist delete audit for node %s: %s", node_id, exc)

    logger.info(
        "Node %s (%s) deleted by agent_id=%s, %d edges removed",
        node_id,
        audit_entry["node_label"],
        auth.id,
        deleted_edges,
    )

    return DeleteNodeResponse(
        success=True,
        deleted_node_id=node_id,
        deleted_edges=deleted_edges,
        deleted_episodes=erased.episodes,
        remaining_mentions=remaining,
        audit_entry=audit_entry,
    )
