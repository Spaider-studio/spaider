"""
What a change to the memory did, field by field, so that it can be undone.

Two kinds of change are recorded. A ``write`` is what an approved proposal added,
and its ``cause`` is that proposal. A ``retire`` is what stopped being current,
and its ``cause`` is the edge, fact or episode that took its place. That is
recorded whether or not anyone reviewed the new statement.

Undoing walks this record backwards. Where something changed again since:

* If the new statement was itself replaced, what it had replaced stays retired,
  and now belongs to the replacement. Undoing that one brings it back.
* A text that lost further sentences since gets back only the one in question.
* A field someone edited since keeps the edit, and is reported.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

from app.core.hashing import hash_embed
from app.core.kb_lock import kb_write_lock
from app.services import text_origin

WRITE, RETIRE = "write", "retire"

_MATCH = {
    "node": "MATCH (x:SpaiderNode {agent_id: $kb}) WHERE x.id IN $ids",
    "edge": "UNWIND $ids AS wanted MATCH ()-[x:RELATION {id: wanted, agent_id: $kb}]->()",
    "episode": "MATCH (x:Episode {agent_id: $kb}) WHERE x.id IN $ids",
}
# Only what a write or a retirement changes. Scores and processing state move on
# their own and must not count as an edit.
_FIELDS = {
    "node": (
        "label", "type", "description", "source_text", "aliases_text", "properties", "embedding", "superseded",
        "superseded_by", "superseded_at", "original_description", "original_label", "redacted_at", "disputed_by",
        "disputed_by_author", "disputed_at", "confirmed_at", "confirmed_by", *text_origin.FIELDS,
    ),
    "edge": (
        "relation", "properties", "valid_from", "valid_to", "superseded", "superseded_by", "expired_at",
        "texts_retired", "disputed_by", "disputed_by_author", "disputed_at",
    ),
    "episode": ("content", "original_content", "redacted_at", "superseded", "superseded_by", "superseded_at"),
}
_TEXT = {"node": "description", "episode": "content"}


async def _rows(runner, cypher: str, **params) -> list[dict]:
    return await (await runner.run(cypher, **params)).data()


async def _read(runner, kb: str, kind: str, ids: Iterable[str]) -> dict[str, dict]:
    rows = await _rows(runner, f"{_MATCH[kind]} RETURN x.id AS id, properties(x) AS p", kb=kb, ids=list(ids))
    return {row["id"]: {name: row["p"].get(name) for name in _FIELDS[kind]} for row in rows}


class ChangeLog:
    """Call ``touch`` before writing an item and ``save`` once everything is written."""

    def __init__(self, kb: str, cause: str, role: str, decision: Optional[str] = None) -> None:
        self._kb = kb
        self._cause = cause
        self._role = role
        self._decision = decision
        self._before: dict[tuple[str, str], Optional[dict]] = {}
        self._statements: dict[tuple[str, str], list[str]] = {}

    async def touch(self, session, kind: str, ids: Iterable[str], statement: Optional[str] = None) -> None:
        ids = list(ids)
        unseen = [item for item in ids if (kind, item) not in self._before]
        found = await _read(session, self._kb, kind, unseen) if unseen else {}
        for item in unseen:
            self._before[(kind, item)] = found.get(item)
        if statement:
            for item in ids:
                self._statements.setdefault((kind, item), []).append(statement)

    def created(self, kind: str, item: str) -> None:
        self._before[(kind, item)] = None

    async def save(self, session) -> None:
        rows, order = [], time.time_ns()
        for kind in _MATCH:
            ids = [item for seen, item in self._before if seen == kind]
            after = await _read(session, self._kb, kind, ids) if ids else {}
            for item in ids:
                if item not in after:
                    continue
                before, now = self._before[(kind, item)], after[item]
                changed = [name for name in now if before is not None and before[name] != now[name]]
                if before is not None and not changed:
                    continue
                rows.append({
                    "id": str(uuid.uuid4()), "agent_id": self._kb, "cause": self._cause, "decision": self._decision,
                    "role": self._role, "kind": kind, "item": item, "created": before is None, "active": True,
                    "seq": order + len(rows),
                    "before": json.dumps({name: before[name] for name in changed}) if before is not None else "{}",
                    "after": json.dumps({name: now[name] for name in changed}),
                    "statements": self._statements.get((kind, item), []),
                    "at": datetime.now(timezone.utc).isoformat(),
                })
        if rows:
            await session.run("UNWIND $rows AS row CREATE (c:MemoryChange) SET c = row", rows=rows)


# ── Undoing ───────────────────────────────────────────────────────────────


@dataclass
class Undone:
    removed: int = 0
    restored: int = 0
    # The text of what is current again, and ``id.field`` of what was left alone.
    statements: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    still_replaced: int = 0


@dataclass
class _Change:
    id: str
    cause: str
    role: str
    kind: str
    item: str
    created: bool
    seq: int
    before: dict
    after: dict
    statements: list[str]


_CHANGE = ", ".join(f"c.{name.name} AS {name.name}" for name in fields(_Change))


def _change(row: dict) -> _Change:
    return _Change(**{**row, "before": json.loads(row["before"]), "after": json.loads(row["after"])})


async def undo(driver, kb: str, *, decision: str) -> Undone:
    """Take back everything the proposal ``decision`` wrote and retired, atomically."""

    async def _undo(tx) -> Undone:
        return await _Undo(tx, kb, decision).run()

    async with kb_write_lock(kb):
        async with driver.session() as session:
            return await session.execute_write(_undo)


class _Undo:
    def __init__(self, tx, kb: str, decision: str) -> None:
        self._tx = tx
        self._kb = kb
        self._decision = decision
        self._done = Undone()

    async def _changes(self, where: str, **params) -> list[_Change]:
        rows = await _rows(
            self._tx,
            f"MATCH (c:MemoryChange {{agent_id: $kb, active: true}}) WHERE {where} RETURN {_CHANGE} ORDER BY c.seq",
            kb=self._kb, **params,
        )
        return [_change(row) for row in rows]

    async def run(self) -> Undone:
        from app.services.retirement import erase_entity_copies

        writes = await self._changes("c.cause = $id AND c.role = 'write'", id=self._decision)
        episodes = [item.item for item in writes if item.kind == "episode" and item.created]
        # Sleep may have extracted an approved episode later, so look for what
        # came from it and not only at what was written on approval.
        derived = await _rows(
            self._tx,
            """
            MATCH ()-[r:RELATION {agent_id: $kb}]->() WHERE any(id IN r.episode_ids WHERE id IN $episodes)
            RETURN r.id AS id
            """,
            kb=self._kb, episodes=episodes,
        ) if episodes else []
        edges = {row["id"] for row in derived} | {c.item for c in writes if c.kind == "edge" and c.created}
        nodes = {c.item for c in writes if c.kind == "node" and c.created}
        own = [*edges, *nodes, *episodes]
        decided = await self._changes("c.role = 'retire' AND c.decision = $id", id=self._decision)

        await self._hand_over(await self._replaced_since(list({*own, *(change.cause for change in decided)})))
        retired = await self._changes(
            "c.role = 'retire' AND (c.cause IN $own OR c.decision = $id)", own=own, id=self._decision
        )
        for change in reversed(retired):
            await self._restore(change)
        for change in reversed([c for c in writes if not c.created]):
            await self._restore(change)
        await self._remove(episodes, edges, nodes, [c for c in writes if c.created])
        # Another text of this episode may have come forward since, when an older one was deleted.
        await erase_entity_copies(
            self._tx, self._kb, [c.item for c in writes if c.kind == "node" and not c.created], [], episodes,
            unknown=False,
        )
        await self._tx.run(
            """
            MATCH ()-[r:RELATION {agent_id: $kb}]->() WHERE r.disputed_by IN $edges
            REMOVE r.disputed_by, r.disputed_by_author, r.disputed_at
            """,
            kb=self._kb, edges=[*edges, *nodes],
        )
        await self._tx.run(
            """
            MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'}) WHERE f.disputed_by IN $refs
            REMOVE f.disputed_by, f.disputed_by_author, f.disputed_at
            """,
            kb=self._kb, refs=[*edges, *nodes],
        )
        return self._done

    async def _replaced_since(self, ids: list[str]) -> dict[str, str]:
        found = {}
        for kind in _MATCH:
            for row in await _rows(
                self._tx, f"{_MATCH[kind]} RETURN x.id AS id, x.superseded AS gone, x.superseded_by AS by",
                kb=self._kb, ids=ids,
            ):
                if row["gone"] and row["by"] and row["by"] not in ids:
                    found[row["id"]] = row["by"]
        return found

    async def _hand_over(self, replaced: dict[str, str]) -> None:
        rows = await _rows(
            self._tx,
            """
            UNWIND $pairs AS pair
            MATCH (c:MemoryChange {agent_id: $kb, cause: pair.old, role: 'retire', active: true})
            // Whatever undoes that replacement now brings back both.
            OPTIONAL MATCH (by:MemoryChange {agent_id: $kb, item: pair.old, cause: pair.new, role: 'retire'})
            WHERE by.active
            WITH c, pair, head(collect(by.decision)) AS decision
            SET c.cause = pair.new, c.decision = decision
            RETURN c.id AS id
            """,
            kb=self._kb, pairs=[{"old": old, "new": new} for old, new in replaced.items()],
        )
        self._done.still_replaced = len(rows)

    async def _later(self, change: _Change) -> list[_Change]:
        return await self._changes(
            "c.kind = $kind AND c.item = $item AND c.seq > $seq", kind=change.kind, item=change.item, seq=change.seq
        )

    async def _save(self, change: _Change) -> None:
        await self._tx.run(
            "MATCH (c:MemoryChange {id: $id}) SET c.before = $before, c.after = $after, c.created = $created",
            id=change.id, before=json.dumps(change.before), after=json.dumps(change.after), created=change.created,
        )

    async def _close(self, change: _Change) -> None:
        await self._tx.run("MATCH (c:MemoryChange {id: $id}) SET c.active = false", id=change.id)

    async def _restore(self, change: _Change) -> None:
        await self._close(change)
        current = (await _read(self._tx, self._kb, change.kind, [change.item])).get(change.item)
        if current is None:
            return
        later = await self._later(change)
        values: dict[str, Any] = {}
        text_field = _TEXT.get(change.kind)
        cuts = [item for item in later if item.statements and text_field in item.before]
        if change.statements and text_field in change.before and cuts:
            self._restore_text(change, cuts, current, values)
        else:
            for name, was in change.before.items():
                heir = next((item for item in later if name in item.before), None)
                if heir is not None:
                    heir.before[name] = was
                    await self._save(heir)
                elif current[name] == change.after[name]:
                    values[name] = was
                else:
                    self._done.skipped.append(f"{change.item}.{name}")
        for item in cuts:
            await self._save(item)
        if not values:
            return
        if change.kind == "episode" and "content" in values:
            values["hash_embedding"] = hash_embed(values["content"] or "")
        await self._tx.run(f"{_MATCH[change.kind]} SET x += $values", kb=self._kb, ids=[change.item], values=values)
        self._done.restored += 1
        self._done.statements += [text for text in change.statements if text not in self._done.statements]

    def _restore_text(self, change: _Change, cuts: list[_Change], current: dict, values: dict) -> None:
        """Put one sentence back into a text that has since lost others."""
        from app.services.retirement import fact_label, without

        name = _TEXT[change.kind]
        if current[name] != cuts[-1].after[name]:
            self._done.skipped.append(f"{change.item}.{name}")
            return
        text = change.before[name]
        for cut in cuts:
            cut.before[name] = text
            for statement in cut.statements:
                rest = without(text or "", statement)
                text = text if rest is None else rest
            cut.after[name] = text
        # The first cut keeps the original for as_of reads. That is now the next one.
        for extra in (f"original_{name}", "original_label", "redacted_at"):
            if extra in change.before:
                cuts[0].before[extra] = change.before[extra]
                cuts[0].after.setdefault(extra, change.after[extra])
        values[name] = text
        if change.kind == "node":
            values["label"] = fact_label(text or "")
            for cut in cuts:
                cut.after["label"] = fact_label(cut.after[name] or "")
                cut.before["label"] = fact_label(cut.before[name] or "")

    async def _remove(self, episodes: list[str], edges: set[str], nodes: set[str], created: list[_Change]) -> None:
        from app.services.retirement import drop_answers, erase_entity_copies, reopen_summaries

        # A later approval that builds on one of these keeps it, and becomes its origin.
        for change in created:
            await self._close(change)
            heir = next((item for item in await self._later(change) if item.role == WRITE), None)
            if heir is not None:
                heir.created = True
                await self._save(heir)
                edges.discard(change.item)
                nodes.discard(change.item)

        texts = [row["text"] for row in await _rows(
            self._tx, f"{_MATCH['episode']} RETURN x.content AS text", kb=self._kb, ids=episodes
        )]
        for row in await _rows(self._tx, f"{_MATCH['edge']} RETURN x.properties AS p", kb=self._kb, ids=list(edges)):
            texts.append(json.loads(row["p"] or "{}").get("source_text"))
        await self._tx.run(
            """
            MATCH ()-[r:RELATION {agent_id: $kb}]->() WHERE r.id IN $edges
            WITH r, [id IN coalesce(r.episode_ids, []) WHERE NOT id IN $episodes] AS others
            FOREACH (_ IN CASE WHEN size(others) > 0 THEN [1] ELSE [] END | SET r.episode_ids = others)
            WITH r, others WHERE size(others) = 0
            DELETE r
            """,
            kb=self._kb, edges=list(edges), episodes=episodes,
        )
        # Whatever someone else also stated stays, on their account.
        rows = await _rows(
            self._tx,
            """
            MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $nodes OR n.episode_id IN $episodes
            OPTIONAL MATCH (e:Episode {agent_id: $kb})
            WHERE n.type = 'FACT' AND e.content = n.description AND NOT e.id IN $episodes
              AND NOT e.kind IN ['query', 'answer', 'compaction']
            WITH n, head(collect(e.id)) AS other
            SET n.episode_id = CASE WHEN n.episode_id IN $episodes THEN other ELSE n.episode_id END
            RETURN n.id AS id, coalesce(n.type, '') = 'FACT' AS fact, other
            """,
            kb=self._kb, nodes=list(nodes), episodes=episodes,
        )
        facts = [row["id"] for row in rows if row["fact"] and not row["other"]]
        entities = [row["id"] for row in rows if not row["fact"]]
        now = datetime.now(timezone.utc).isoformat()
        await drop_answers(self._tx, self._kb, facts, now)
        await reopen_summaries(self._tx, episodes)
        await self._delete_nodes(facts)
        orphans = [row["id"] for row in await _rows(
            self._tx,
            """
            MATCH (n:SpaiderNode {agent_id: $kb})
            WHERE n.id IN $ids AND NOT EXISTS { (n)-[r:RELATION]-() WHERE r.relation <> 'LEARNED_FROM' }
            RETURN n.id AS id
            """,
            kb=self._kb, ids=entities,
        )]
        await self._delete_nodes(orphans)
        await erase_entity_copies(
            self._tx, self._kb, [item for item in entities if item not in orphans], [text for text in texts if text],
            episodes,
        )
        await self._tx.run(f"{_MATCH['episode']} DETACH DELETE x", kb=self._kb, ids=episodes)
        self._done.removed = len(facts) + len(orphans) + len(episodes)

    async def _delete_nodes(self, ids: list[str]) -> None:
        await self._tx.run(f"{_MATCH['node']} DETACH DELETE x", kb=self._kb, ids=ids)


# ── Erasing ───────────────────────────────────────────────────────────────


async def forget(session, kb: str, items: list[str], texts: list[str]) -> None:
    """Remove deleted items, and any copy of the deleted text, from the record."""
    quoted = [json.dumps(text)[1:-1] for text in texts if text]
    await session.run(
        """
        MATCH (c:MemoryChange {agent_id: $kb})
        WHERE c.item IN $items
           OR any(text IN $quoted WHERE c.before CONTAINS text OR c.after CONTAINS text)
           OR any(said IN c.statements WHERE any(text IN $texts WHERE said CONTAINS text OR text CONTAINS said))
        DETACH DELETE c
        """,
        kb=kb, items=items, quoted=quoted, texts=[text for text in texts if text],
    )


async def scrub(session, kb: str, node_id: str, clean: Callable[[dict], dict]) -> None:
    """Take texts out of the record of one entity, so that undoing something else does not restore them.

    ``clean`` gets recorded fields and returns those that have to change.
    """
    rows = await _rows(
        session,
        """
        MATCH (c:MemoryChange {agent_id: $kb, kind: 'node', item: $id})
        RETURN c.id AS id, c.before AS before, c.after AS after
        """,
        kb=kb, id=node_id,
    )
    for row in rows:
        sides = {}
        for side in ("before", "after"):
            was = json.loads(row[side])
            changes = {name: value for name, value in clean(was).items() if name in was}
            if changes:
                sides[side] = json.dumps({**was, **changes})
        if sides:
            await session.run("MATCH (c:MemoryChange {id: $id}) SET c += $sides", id=row["id"], sides=sides)
