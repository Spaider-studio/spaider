"""
Taking a statement out of circulation.

One sentence ends up in several places: the FACT node that keeps the ingested
text, the raw episode, a copy on every entity and edge extracted from it, a
compaction summary, and saved answers that cited it. Retiring only the edge
leaves the rest to be recalled, so this module follows all of them.

Retiring keeps history: retired items are flagged and dated, and a sentence cut
from a longer text stays in ``original_*`` for ``as_of`` reads. Erasing (a
delete request) keeps nothing.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from app.core.authorship import Author, clearance_of
from app.core.hashing import hash_embed
from app.services.changes import ChangeLog, forget

logger = logging.getLogger(__name__)

REMOVED = "[outdated statement removed]"
ERASE_PROPOSAL = "SET p.content = '{}', p.reason = null, p.result = null, p.erased = true"
# Extraction sometimes returns just a name as an edge's source text. Matching
# that against a whole KB would cut the name out of every document.
_MIN_WORDS = 3
_FACT_LABEL_PREVIEW_CHARS = 200
_WORD = re.compile(r"\w+", re.UNICODE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def fact_label(text: str) -> str:
    preview = text.strip().replace("\n", " ")[:_FACT_LABEL_PREVIEW_CHARS]
    return f"fact: {preview}" + ("…" if len(text) > _FACT_LABEL_PREVIEW_CHARS else "")


def _pattern(statement: str) -> Optional[re.Pattern]:
    """Matches ``statement`` whatever its case, spacing or final punctuation."""
    if len(_WORD.findall(statement)) < _MIN_WORDS:
        return None
    parts = [re.escape(part) for part in statement.strip().rstrip(".!?;,").split()]
    return re.compile(r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)[.!?;]*", re.IGNORECASE)


def without(text: str, statement: str) -> Optional[str]:
    """``text`` with ``statement`` cut out.

    ``None`` when the statement is not in there, ``""`` when nothing else is.
    """
    pattern = _pattern(statement)
    if not text or pattern is None or not pattern.search(text):
        return None
    rest = pattern.sub(REMOVED, text)
    return rest if _WORD.search(rest.replace(REMOVED, "")) else ""


def repeats(copy: Optional[str], statement: str) -> bool:
    """Whether ``copy``, a field derived from some text, says what ``statement`` says."""
    if not copy:
        return False
    if without(copy, statement) is not None:
        return True
    pattern = _pattern(copy)
    return bool(pattern and pattern.search(statement))


@dataclass
class Statement:
    edge_id: str
    text: str
    episode_ids: list[str] = field(default_factory=list)


@dataclass
class Retired:
    facts: int = 0
    trimmed: int = 0
    episodes: int = 0
    entities: int = 0
    answers: int = 0


async def _rows(session, cypher: str, **params) -> list[dict]:
    return await (await session.run(cypher, **params)).data()


class ChangedMeanwhile(RuntimeError):
    """Another process rewrote the text between reading and writing it."""


async def _write_once(session, cypher: str, **params) -> None:
    if not await _rows(session, cypher, **params):
        raise ChangedMeanwhile(params["id"])


# ── Finding the texts that carry a statement ──────────────────────────────

# Only texts from before the new fact: a later document that says the same thing
# again is a newer statement, not a copy of the old one.
_FACTS = """
MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'})
WHERE NOT coalesce(f.superseded, false)
  AND coalesce(f.clearance_level, 1) <= $clearance
  AND ($author IS NULL OR f.author_id = $author)
  AND coalesce(f.created_at, '') < $before
  AND (f.episode_id IN $episodes OR all(word IN $words WHERE toLower(f.description) CONTAINS word))
RETURN f.id AS id, f.description AS text, f.episode_id AS episode_id
"""

_EPISODES = """
MATCH (e:Episode {agent_id: $kb})
WHERE NOT coalesce(e.superseded, false)
  AND NOT e.kind IN ['query', 'answer', 'compaction']
  AND coalesce(e.clearance_level, 1) <= $clearance
  AND ($author IS NULL OR e.author_id = $author)
  AND NOT e.id IN $keep
  AND coalesce(e.extracted_at, e.recorded_at) < $before
  AND (e.id IN $episodes OR all(word IN $words WHERE toLower(e.content) CONTAINS word))
RETURN e.id AS id, e.content AS text, e.id AS episode_id
"""

_STILL_SAYS_SOMETHING = """
UNWIND $episodes AS episode_id
MATCH (:SpaiderNode {agent_id: $kb})-[r:RELATION]->(:SpaiderNode {agent_id: $kb})
WHERE episode_id IN r.episode_ids AND r.relation <> 'MENTIONS' AND NOT coalesce(r.superseded, false)
  AND NOT r.id IN $retiring
RETURN DISTINCT episode_id
"""


def _outcome(row: dict, statement: str, linked: set[str], live: set[str]) -> Optional[str]:
    """What remains of a text: its trimmed form, ``""`` to retire it, ``None`` to leave it."""
    rest = without(row["text"] or "", statement)
    if rest is not None:
        return rest
    # The extractor paraphrased, so the wording cannot be located. A single
    # sentence with no current relation left is retired; a longer text stays,
    # because hiding facts that still hold would be the larger error.
    if row["episode_id"] in linked and row["episode_id"] not in live:
        if len(_SENTENCE_END.split((row["text"] or "").strip())) == 1:
            return ""
        logger.warning("An outdated statement could not be located in %s; its text is unchanged", row["id"])
    return None


async def retire_statement(
    driver,
    kb: str,
    statement: Statement,
    *,
    retiring: list[str],
    replaced_by: str,
    before: str,
    keep_episodes: list[str],
    author: Optional[Author] = None,
    log: ChangeLog,
) -> Retired:
    """Stop serving ``statement`` everywhere ``author`` may change it.

    ``retiring`` are the edges going out of date with it, which the caller marks
    afterwards. ``before`` is when the replacement was written, and
    ``keep_episodes`` are the episodes that state it.
    """
    done, now = Retired(), _now()
    limited_to = None if author is None or author.can_edit else author.id
    linked = [item for item in statement.episode_ids if item not in keep_episodes]
    usable = _pattern(statement.text) is not None
    scope = {
        "kb": kb,
        "clearance": clearance_of(author),
        "author": limited_to,
        "before": before,
        "episodes": linked,
        # Narrows the rows. The exact match, which tolerates different spacing,
        # happens in Python.
        "words": sorted(set(_WORD.findall(statement.text.lower()))) if usable else ["\0"],
    }
    async with driver.session() as session:
        said = await _rows(session, _STILL_SAYS_SOMETHING, kb=kb, episodes=linked, retiring=retiring)
        live = {row["episode_id"] for row in said}
        touched: list[str] = []
        for row in await _rows(session, _FACTS, **scope):
            rest = _outcome(row, statement.text, set(linked), live)
            if rest is None:
                continue
            touched.append(row["id"])
            await log.touch(session, "node", [row["id"]], statement.text)
            if rest:
                done.trimmed += 1
                await _write_once(
                    session,
                    """
                    MATCH (f:SpaiderNode {id: $id, agent_id: $kb}) WHERE f.description = $was
                    SET f.original_description = coalesce(f.original_description, f.description),
                        f.original_label = coalesce(f.original_label, f.label),
                        f.description = $text, f.label = $label, f.redacted_at = $now
                    RETURN f.id
                    """,
                    id=row["id"], kb=kb, was=row["text"], text=rest, label=fact_label(rest), now=now,
                )
            else:
                done.facts += 1
                await session.run(
                    """
                    MATCH (f:SpaiderNode {id: $id, agent_id: $kb})
                    SET f.superseded = true, f.superseded_by = $by, f.superseded_at = $now
                    """,
                    id=row["id"], kb=kb, by=replaced_by, now=now,
                )

        changed: list[str] = []
        for row in await _rows(session, _EPISODES, keep=keep_episodes, **scope):
            rest = _outcome(row, statement.text, set(linked), live)
            if rest is None:
                continue
            changed.append(row["id"])
            await log.touch(session, "episode", [row["id"]], statement.text)
            done.episodes += 1
            if rest:
                await _write_once(
                    session,
                    """
                    MATCH (e:Episode {id: $id}) WHERE e.content = $was
                    SET e.original_content = coalesce(e.original_content, e.content), e.redacted_at = $now,
                        e.content = $text, e.hash_embedding = $embedding
                    RETURN e.id
                    """,
                    id=row["id"], was=row["text"], now=now, text=rest, embedding=hash_embed(rest),
                )
            else:
                await session.run(
                    """
                    MATCH (e:Episode {id: $id})
                    SET e.superseded = true, e.superseded_at = $now, e.superseded_by = $by
                    """,
                    id=row["id"], now=now, by=replaced_by,
                )
        await reopen_summaries(session, changed)
        cleaned = await _clean_entities(session, kb, statement, touched, clearance_of(author), log)
        done.entities = len(cleaned)
        done.answers = await drop_answers(session, kb, touched + cleaned, now, log)
    return done


async def reopen_summaries(session, episode_ids: list[str]) -> None:
    """Undo compaction for summaries built from these episodes.

    A summary paraphrases, so the statement cannot be cut out of it. The other
    sources go back to their own text and are summarised again next time.
    """
    await session.run(
        """
        MATCH (c:Episode {kind: 'compaction'})-[:COMPACTS]->(e:Episode)
        WHERE e.id IN $ids
        WITH DISTINCT c
        OPTIONAL MATCH (c)-[:COMPACTS]->(member:Episode)
        SET member.status = 'extracted', member.compacted_at = null
        WITH DISTINCT c
        DETACH DELETE c
        """,
        ids=episode_ids,
    )


_SUPPORTED = """EXISTS {
    MATCH (f:SpaiderNode {type: 'FACT', agent_id: $kb})-[:RELATION {relation: 'MENTIONS'}]->(n)
    WHERE NOT coalesce(f.superseded, false) AND toLower(f.description) CONTAINS toLower(n.label)
}"""


async def _clean_entities(
    session, kb: str, statement: Statement, facts: list[str], clearance: int, log: ChangeLog
) -> list[str]:
    """Remove what entities copied from the statement. The entities themselves remain."""
    rows = await _rows(
        session,
        f"""
        CALL {{
            MATCH (n:SpaiderNode {{agent_id: $kb}})-[:RELATION {{id: $edge, agent_id: $kb}}]-()
            RETURN n
            UNION
            MATCH (f:SpaiderNode {{agent_id: $kb}})-[:RELATION {{relation: 'MENTIONS'}}]->(n:SpaiderNode)
            WHERE f.id IN $facts AND n.agent_id = $kb
            RETURN n
        }}
        WITH DISTINCT n
        WHERE coalesce(n.type, '') <> 'FACT' AND coalesce(n.clearance_level, 1) <= $clearance
        RETURN n.id AS id, n.description AS description, n.source_text AS source_text, n.properties AS properties,
               {_SUPPORTED} AS supported
        """,
        kb=kb, edge=statement.edge_id, facts=facts, clearance=clearance,
    )
    cleaned = []
    for row in rows:
        try:
            properties = json.loads(row["properties"] or "{}")
        except (TypeError, ValueError):
            properties = {}
        description = row["description"] or properties.get("description")
        source_text = row["source_text"] or properties.get("source_text")
        stale_source = repeats(source_text, statement.text)
        # A role such as "Chief executive" is not a quote from the statement, so
        # it also goes when no current fact mentions the entity any more.
        stale_description = bool(description) and (
            without(description, statement.text) is not None
            or (not row["supported"] and (stale_source or description.lower() in statement.text.lower()))
        )
        if not (stale_source or stale_description):
            continue
        if stale_source:
            properties.pop("source_text", None)
        if stale_description:
            properties.pop("description", None)
        await log.touch(session, "node", [row["id"]])
        await session.run(
            """
            MATCH (n:SpaiderNode {id: $id, agent_id: $kb})
            SET n.properties = $properties,
                n.source_text = CASE WHEN $source THEN null ELSE n.source_text END,
                n.description = CASE WHEN $description THEN null ELSE n.description END,
                n.role_superseded = CASE WHEN $description THEN true ELSE n.role_superseded END
            """,
            id=row["id"], kb=kb, properties=json.dumps(properties), source=stale_source, description=stale_description,
        )
        cleaned.append(row["id"])
    return cleaned


async def _citing_answers(session, kb: str, node_ids: list[str]) -> list[str]:
    rows = await _rows(
        session,
        """
        MATCH (e:Episode {agent_id: $kb, kind: 'answer'})
        WHERE NOT coalesce(e.superseded, false) AND any(id IN $ids WHERE e.metadata CONTAINS id)
        RETURN e.id AS id, e.metadata AS metadata
        """,
        kb=kb, ids=node_ids,
    )
    wanted, citing = set(node_ids), []
    for row in rows:
        cited = {item.get("id") for item in json.loads(row["metadata"] or "{}").get("cited", [])}
        if cited & wanted:
            citing.append(row["id"])
    return citing


async def drop_answers(session, kb: str, node_ids: list[str], now: str, log: Optional[ChangeLog] = None) -> int:
    """A saved answer that cited a retired fact repeats it in other words."""
    answers = await _citing_answers(session, kb, node_ids) if node_ids else []
    if answers:
        if log is not None:
            await log.touch(session, "episode", answers)
        await session.run(
            "MATCH (e:Episode) WHERE e.id IN $ids SET e.superseded = true, e.superseded_at = $now", ids=answers, now=now
        )
        await reopen_summaries(session, answers)
    return len(answers)


async def restate_episode(driver, episode_id: str) -> None:
    """The same text was ingested again, so it is current again."""
    async with driver.session() as session:
        rows = await _rows(
            session,
            """
            MATCH (e:Episode {id: $id})
            SET e.status = CASE WHEN e.status = 'new' THEN 'extracted' ELSE e.status END, e.extracted_at = $now
            REMOVE e.superseded, e.superseded_at, e.superseded_by
            RETURN e.original_content AS original
            """,
            id=episode_id, now=_now(),
        )
        if rows and rows[0]["original"]:
            await session.run(
                """
                MATCH (e:Episode {id: $id})
                SET e.content = $text, e.hash_embedding = $embedding
                REMOVE e.original_content, e.redacted_at
                """,
                id=episode_id, text=rows[0]["original"], embedding=hash_embed(rows[0]["original"]),
            )


# ── Erasing ───────────────────────────────────────────────────────────────


@dataclass
class Erased:
    edges: int = 0
    episodes: int = 0
    entities: int = 0
    text: str = ""


async def erase_fact(driver, kb: str, fact_id: str) -> Erased:
    """Delete a FACT together with everything that was derived from it.

    What another document also states is kept, minus the wording of this one.
    """
    done = Erased()
    async with driver.session() as session:
        rows = await _rows(
            session,
            """
            MATCH (f:SpaiderNode {id: $id, agent_id: $kb, type: 'FACT'})
            OPTIONAL MATCH (f)-[:RELATION {relation: 'MENTIONS'}]->(n:SpaiderNode {agent_id: $kb})
            RETURN f.description AS text, f.original_description AS original, f.episode_id AS episode_id,
                   collect(DISTINCT n.id) AS mentioned
            """,
            id=fact_id, kb=kb,
        )
        if not rows:
            return done
        fact = rows[0]
        texts = [text for text in (fact["original"], fact["text"]) if text]
        done.text = texts[0] if texts else ""
        episodes = [
            row["id"]
            for row in await _rows(
                session,
                """
                MATCH (e:Episode {agent_id: $kb})
                WHERE NOT e.kind IN ['query', 'answer', 'compaction']
                  AND (e.id = $episode OR e.content IN $texts OR e.original_content IN $texts)
                RETURN e.id AS id
                """,
                kb=kb, episode=fact["episode_id"], texts=texts,
            )
        ]
        answers = await _citing_answers(session, kb, [fact_id])
        await reopen_summaries(session, episodes + answers)
        await session.run("MATCH (e:Episode) WHERE e.id IN $ids DETACH DELETE e", ids=episodes + answers)
        done.episodes = len(episodes) + len(answers)
        done.edges = await _erase_edges(session, kb, fact_id, texts, episodes)
        done.entities = await _erase_entities(session, kb, fact_id, fact["mentioned"], texts, episodes)
        await forget(session, kb, [fact_id, *episodes, *answers], texts)
        await _erase_closed_proposals(session, kb, texts)
        await session.run(
            """
            MATCH (v:NodeVersion {agent_id: $kb})
            WHERE v.original_id IN $ids
              AND any(text IN $texts WHERE v.description CONTAINS text OR v.properties CONTAINS text)
            DETACH DELETE v
            """,
            kb=kb, ids=[fact_id, *fact["mentioned"]], texts=texts,
        )
    return done


async def _erase_closed_proposals(session, kb: str, texts: list[str]) -> None:
    """The record that something was proposed and decided stays, without its text."""
    await session.run(
        f"""
        MATCH (p:Proposal {{agent_id: $kb}})
        WHERE p.status <> 'open' AND any(text IN $quoted WHERE p.content CONTAINS text)
        {ERASE_PROPOSAL}
        """,
        kb=kb, quoted=[json.dumps(text)[1:-1] for text in texts],
    )
    # What another proposal replaced is listed in its result.
    await session.run(
        """
        MATCH (p:Proposal {agent_id: $kb})
        WHERE any(text IN $quoted WHERE p.result CONTAINS text OR p.reason CONTAINS text)
        SET p.result = null, p.reason = null
        """,
        kb=kb, quoted=[json.dumps(text)[1:-1] for text in texts],
    )


async def _erase_edges(session, kb: str, fact_id: str, texts: list[str], episodes: list[str]) -> int:
    rows = await _rows(
        session,
        """
        MATCH (f:SpaiderNode {id: $fact, agent_id: $kb})-[:RELATION {relation: 'MENTIONS'}]->(a:SpaiderNode)
              -[r:RELATION {agent_id: $kb}]->(:SpaiderNode {agent_id: $kb})
        WHERE r.relation <> 'MENTIONS'
        RETURN DISTINCT r.id AS id, r.properties AS properties, r.episode_ids AS episode_ids
        """,
        fact=fact_id, kb=kb,
    )
    gone = []
    for row in rows:
        try:
            properties = json.loads(row["properties"] or "{}")
        except (TypeError, ValueError):
            properties = {}
        quoted = any(repeats(properties.get("source_text"), text) for text in texts)
        others = [item for item in row["episode_ids"] or [] if item not in episodes]
        if row["episode_ids"]:
            if len(others) == len(row["episode_ids"]):
                continue
        elif not quoted:
            continue
        if not others:
            gone.append(row["id"])
            continue
        if quoted:
            properties.pop("source_text", None)
            properties.pop("description", None)
        await session.run(
            """
            MATCH ()-[r:RELATION {id: $id, agent_id: $kb}]->()
            SET r.episode_ids = $episodes, r.properties = $properties
            """,
            id=row["id"], kb=kb, episodes=others, properties=json.dumps(properties),
        )
    await session.run(
        "UNWIND $ids AS id MATCH ()-[r:RELATION {id: id, agent_id: $kb}]->() DELETE r", ids=gone, kb=kb
    )
    return len(gone)


async def _erase_entities(
    session, kb: str, fact_id: str, entity_ids: list[str], texts: list[str], episodes: list[str]
) -> int:
    """Drop entities that exist only because of this text, and clear copies on the others."""
    rows = await _rows(
        session,
        """
        MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $ids AND coalesce(n.type, '') <> 'FACT'
        RETURN n.id AS id, n.episode_id IN $episodes AND NOT EXISTS {
            MATCH (n)-[:RELATION]-(other) WHERE other.id <> $fact
        } AS orphan
        """,
        kb=kb, ids=entity_ids, fact=fact_id, episodes=episodes,
    )
    orphans = [row["id"] for row in rows if row["orphan"]]
    await erase_entity_copies(session, kb, [row["id"] for row in rows if not row["orphan"]], texts)
    await session.run(
        "MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $ids DETACH DELETE n", kb=kb, ids=orphans
    )
    return len(orphans)


async def erase_entity_copies(session, kb: str, entity_ids: list[str], texts: list[str]) -> None:
    """Remove what these entities copied from ``texts``. The entities themselves remain."""
    rows = await _rows(
        session,
        """
        MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $ids AND coalesce(n.type, '') <> 'FACT'
        RETURN n.id AS id, n.description AS description, n.source_text AS source_text, n.properties AS properties
        """,
        kb=kb, ids=entity_ids,
    )
    for row in rows:
        try:
            properties = json.loads(row["properties"] or "{}")
        except (TypeError, ValueError):
            properties = {}
        source = row["source_text"] or properties.get("source_text")
        description = row["description"] or properties.get("description")
        stale_source = any(repeats(source, text) for text in texts)
        stale_description = bool(description) and (
            stale_source or any(repeats(description, text) for text in texts)
        )
        if not (stale_source or stale_description):
            continue
        properties.pop("source_text", None)
        if stale_description:
            properties.pop("description", None)
        await session.run(
            """
            MATCH (n:SpaiderNode {id: $id, agent_id: $kb})
            SET n.properties = $properties, n.source_text = null,
                n.description = CASE WHEN $description THEN null ELSE n.description END
            """,
            id=row["id"], kb=kb, properties=json.dumps(properties), description=stale_description,
        )


async def remaining_mentions(driver, kb: str, text: str, clearance: int) -> int:
    """How many stored texts the caller may see still contain ``text``."""
    if not text or not text.strip():
        return 0
    async with driver.session() as session:
        rows = await _rows(
            session,
            """
            CALL {
                MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'})
                WHERE coalesce(f.clearance_level, 1) <= $clearance
                  AND toLower(coalesce(f.original_description, f.description)) CONTAINS $text
                RETURN count(f) AS n
                UNION ALL
                MATCH (e:Episode {agent_id: $kb})
                WHERE coalesce(e.clearance_level, 1) <= $clearance
                  AND toLower(coalesce(e.original_content, e.content)) CONTAINS $text
                RETURN count(e) AS n
                UNION ALL
                MATCH (p:Proposal {agent_id: $kb})
                WHERE p.clearance <= $clearance AND toLower(p.content) CONTAINS $quoted
                RETURN count(p) AS n
            }
            RETURN sum(n) AS n
            """,
            kb=kb, clearance=clearance, text=text.strip().lower(), quoted=json.dumps(text.strip().lower())[1:-1],
        )
    return int(rows[0]["n"] or 0)
