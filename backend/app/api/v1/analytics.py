"""
Analytics API: ClickHouse-backed time-series and aggregate stats.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.authz import Action, OrgAction, Principal, accessible_kbs, authorize, get_principal, require_org
from app.services.audit_result import USE

logger = logging.getLogger(__name__)
router = APIRouter()


def _get_analytics() -> "AnalyticsService | None":  # noqa: F821
    """The service the app connected at startup, the one ingest and query record into.

    A second instance made here was never connected, so every read answered 503.
    """
    import app.main as main

    return getattr(main, "_analytics_service", None)


def _svc():
    svc = _get_analytics()
    if svc is None or not svc._ready:
        raise HTTPException(
            status_code=503,
            detail="Analytics service unavailable. Is ClickHouse running?",
        )
    return svc


@router.get("/overview")
async def overview(
    agent_id: str = Query(default="default"),
    auth: Principal = Depends(get_principal),
):
    """Aggregate totals: ingests, nodes created, queries, latencies."""
    await authorize(auth, agent_id, Action.AUDIT)
    return await _svc().get_overview(agent_id)


@router.get("/ingest")
async def ingest_timeseries(
    agent_id: str = Query(default="default"),
    days: int = Query(default=7, ge=1, le=90),
    auth: Principal = Depends(get_principal),
):
    """Hourly ingest volume, node/edge counts, and avg latency for the last N days."""
    await authorize(auth, agent_id, Action.AUDIT)
    return {"timeseries": await _svc().get_ingest_timeseries(agent_id, days)}


@router.get("/query")
async def query_timeseries(
    agent_id: str = Query(default="default"),
    days: int = Query(default=7, ge=1, le=90),
    auth: Principal = Depends(get_principal),
):
    """Hourly query volume, avg latency, and nodes returned for the last N days."""
    await authorize(auth, agent_id, Action.AUDIT)
    return {"timeseries": await _svc().get_query_timeseries(agent_id, days)}


@router.get("/top-agents")
async def top_agents(
    limit: int = Query(default=10, ge=1, le=100),
    auth: Principal = Depends(get_principal),
):
    """Most active knowledge bases of the caller's organization by ingest count. Admin-only."""
    await require_org(auth, OrgAction.ADMIN)
    return {"agents": await _svc().get_top_agents(limit, await accessible_kbs(auth))}


@router.get("/usage")
async def usage(
    agent_id: str = Query(...),
    days: int = Query(default=30, ge=1, le=365),
    auth: Principal = Depends(get_principal),
):
    """How often a knowledge base was written to and asked, by day and by whom, from the audit log.

    Works without ClickHouse. Holds counts only, no text. `complete` is false if a part of the log could not be read.
    """
    from app.api.v1.replay import usage_from_every_store
    from app.services.identity_service import get_identity_service

    await authorize(auth, agent_id, Action.AUDIT)
    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=days - 1)
    rows, complete = await usage_from_every_store(agent_id, f"{first.isoformat()}T00:00:00+00:00")
    by_day = {
        (first + timedelta(days=offset)).isoformat(): {"written": 0, "asked": 0} for offset in range(days)
    }
    people: dict[Optional[str], dict] = {}
    for row in rows:
        what, count = USE[row["type"]], int(row["n"])
        if row["day"] in by_day:
            by_day[row["day"]][what] += count
        person = people.setdefault(row["by"] or None, {"written": 0, "asked": 0, "last_day": ""})
        person[what] += count
        person["last_day"] = max(person["last_day"], row["day"])
    names = await get_identity_service().names(people)
    return {
        "agent_id": agent_id,
        "complete": complete,
        "days": [{"day": day, **counts} for day, counts in by_day.items()],
        "people": sorted(
            ({"id": who, "name": names.get(who or ""), **counts} for who, counts in people.items()),
            key=lambda item: -(item["written"] + item["asked"]),
        ),
    }
