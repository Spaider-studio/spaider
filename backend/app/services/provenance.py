"""
Where a statement comes from: when it was written, by whom, and whether a person approved it.

An answer is only worth as much as what it rests on, so recall, query and the
MCP tools say this with every statement. Names are given for the knowledge base
that is asked. Through a grant, another one only tells the date and that somebody
approved it.
"""
from __future__ import annotations

import logging
from typing import Iterable

logger = logging.getLogger(__name__)

_ORIGIN = """
UNWIND $ids AS id
OPTIONAL MATCH (n:SpaiderNode {id: id})
OPTIONAL MATCH (e:Episode) WHERE e.id = coalesce(n.episode_id, id)
WITH id, n, e, coalesce(n.agent_id, e.agent_id) AS kb WHERE kb IS NOT NULL
// What an approval wrote, and who gave it. Undoing one closes its record.
OPTIONAL MATCH (c:MemoryChange {agent_id: kb, role: 'write'}) WHERE c.item IN [id, e.id] AND c.active
OPTIONAL MATCH (p:Proposal {id: c.cause, status: 'accepted'})
WITH id, n, e, kb, head(collect(p)) AS p
OPTIONAL MATCH (author:Principal {id: coalesce(n.author_id, e.author_id)})
OPTIONAL MATCH (approver:Principal {id: p.decided_by})
OPTIONAL MATCH (confirmer:Principal {id: n.confirmed_by})
RETURN id, kb, coalesce(n.created_at, e.occurred_at, e.recorded_at) AS written_at, author.name AS written_by,
       e.source AS source, p.decided_at AS approved_at, approver.name AS approved_by,
       toString(n.confirmed_at) AS confirmed_at, confirmer.name AS confirmed_by
"""
_NAMES = ("written_by", "source", "approved_by", "confirmed_by")
FIELDS = ("written_at", "written_by", "source", "approved_at", "approved_by", "confirmed_at", "confirmed_by")


async def origins(driver, agent_id: str, ids: Iterable[str]) -> dict[str, dict]:
    """By id of a node or an episode. What is unknown is None. Never the reason why something fails."""
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    try:
        async with driver.session() as session:
            rows = await (await session.run(_ORIGIN, ids=wanted)).data()
    except Exception as exc:  # noqa: BLE001 — the statement is still the statement
        logger.warning("Origin of %d statements unknown: %s", len(wanted), type(exc).__name__)
        return {}
    return {
        row["id"]: {name: None if name in _NAMES and row["kb"] != agent_id else row[name] for name in FIELDS}
        for row in rows
    }


def for_an_agent(origin: dict, reviewed: bool) -> dict:
    """What is known of it, and nothing about the rest.

    An agent reads ``"approved_by": null`` as a warning and passes it on with every answer. Where nobody is asked
    to approve anything, a missing approval means nothing. Where it is asked for (``reviewed``), it says so.
    """
    known = {name: value for name, value in origin.items() if name not in FIELDS or value is not None}
    if reviewed and not origin.get("approved_at"):
        known["approved"] = False
    return known


def in_words(origin: dict, reviewed: bool = False) -> str:
    """"written 2026-12-24 by claude-code, approved by Ana", for an agent. See ``for_an_agent``."""
    parts = []
    if origin.get("written_at"):
        by = f" by {origin['written_by']}" if origin.get("written_by") else ""
        parts.append(f"written {str(origin['written_at'])[:10]}{by}")
    if origin.get("approved_at"):
        parts.append("approved by " + (origin.get("approved_by") or "a person"))
    elif reviewed:
        parts.append("not approved by anyone")
    if origin.get("confirmed_at"):
        parts.append(f"confirmed {str(origin['confirmed_at'])[:10]}")
    return ", ".join(parts)
