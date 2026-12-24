"""
Is this still true?

A fact that was right two years ago may be wrong today, and nothing in the memory
says so. Deleting it after a while would lose what still holds, so this only
lists the facts that nobody wrote, confirmed or used for a long time, and a
person says what is with them: keep it, or retire it. Both are recorded like
any other decision, and can be undone.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, status

from app.config import settings
from app.core.authorship import Author
from app.core.authz import Principal
from app.core.kv import bump_cache_generation
from app.services.changes import RETIRE, ChangeLog
from app.services.provenance import origins
from app.services.supersession import retire

CHECK = "check"
_MOST = 200

_OLD = """
MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'})
WHERE NOT coalesce(f.superseded, false) AND coalesce(f.status, 'active') = 'active'
  AND coalesce(f.clearance_level, 1) <= $clearance
  AND f.created_at < $cutoff
  AND coalesce(toString(f.confirmed_at), '') < $cutoff
  AND coalesce(toString(f.last_activation), '') < $cutoff
"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _rows(driver, cypher: str, **params) -> list[dict]:
    async with driver.session() as session:
        return await (await session.run(cypher, **params)).data()


async def after_days(driver, agent_id: str) -> int:
    """After how many days without use a fact is asked about. 0 is never."""
    rows = await _rows(
        driver, "MATCH (a:SystemAgent {agent_id: $kb}) RETURN a.still_true_after_days AS days", kb=agent_id
    )
    days = rows[0]["days"] if rows else None
    return settings.still_true_after_days if days is None else int(days)


async def set_after_days(driver, agent_id: str, days: int) -> None:
    await _rows(
        driver, "MATCH (a:SystemAgent {agent_id: $kb}) SET a.still_true_after_days = $days RETURN a.agent_id AS id",
        kb=agent_id, days=days,
    )


async def questions(driver, principal: Principal, agent_id: str, limit: int) -> dict:
    """The oldest facts nobody touched for that long, and how many there are."""
    days = await after_days(driver, agent_id)
    if not days:
        return {"after_days": 0, "total": 0, "facts": []}
    scope = {
        "kb": agent_id, "clearance": principal.clearance_level, "cutoff": (_now() - timedelta(days=days)).isoformat()
    }
    [count] = await _rows(driver, f"{_OLD} RETURN count(f) AS n", **scope)
    rows = await _rows(
        driver,
        f"""
        {_OLD}
        RETURN f.id AS id, f.description AS text, toString(f.last_activation) AS last_used_at
        ORDER BY f.created_at LIMIT $limit
        """,
        limit=min(limit, _MOST), **scope,
    )
    known = await origins(driver, agent_id, [row["id"] for row in rows])
    return {
        "after_days": days, "total": count["n"], "facts": [{**row, **known.get(row["id"], {})} for row in rows],
    }


async def answer(
    driver, principal: Principal, agent_id: str, fact_id: str, *, still_true: bool, via: Optional[str] = None
) -> str:
    """Keep or retire a fact. Returns the id of the decision, which undoes it."""
    rows = await _rows(
        driver,
        """
        MATCH (f:SpaiderNode {id: $id, agent_id: $kb, type: 'FACT'})
        WHERE NOT coalesce(f.superseded, false) AND coalesce(f.clearance_level, 1) <= $clearance
        RETURN f.description AS text, f.episode_id AS episode, coalesce(f.clearance_level, 1) AS clearance
        """,
        id=fact_id, kb=agent_id, clearance=principal.clearance_level,
    )
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such fact, or it is no longer current.")
    fact, now = rows[0], _now().isoformat()
    decision = hashlib.sha256(f"{fact_id}\0{now}".encode()).hexdigest()[:10]
    author = Author(principal.id, principal.clearance_level, can_edit=True)
    await _rows(
        driver, "CREATE (p:Proposal {id: $id}) SET p += $fields RETURN p.id AS id", id=decision,
        fields={
            "agent_id": agent_id, "kind": CHECK, "status": "accepted", "content": json.dumps({"text": fact["text"]}),
            "digest": f"check:{decision}", "clearance": fact["clearance"], "created_by": principal.id,
            "created_at": now, "decided_by": principal.id, "decided_at": now, "via": via,
            "author": json.dumps(author.as_dict()),
            "result": json.dumps({"kept" if still_true else "replaced": [fact["text"]]}),
        },
    )
    if still_true:
        log = ChangeLog(agent_id, decision, RETIRE, decision)
        async with driver.session() as session:
            await log.touch(session, "node", [fact_id])
            await (await session.run(
                "MATCH (f:SpaiderNode {id: $id, agent_id: $kb}) SET f.confirmed_at = $now, f.confirmed_by = $by",
                id=fact_id, kb=agent_id, now=now, by=principal.id,
            )).consume()
            await log.save(session)
    else:
        episodes = [fact["episode"]] if fact["episode"] else []
        await retire(
            driver, agent_id, decision,
            [{"edge_id": fact_id, "text": fact["text"], "episode_ids": episodes, "new_at": now, "new_episode_ids": []}],
            author, decision=decision,
        )
    await bump_cache_generation(agent_id)
    return decision
