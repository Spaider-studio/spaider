"""
Taking a statement out of circulation.

One sentence ends up in several places: the FACT node that keeps the ingested
text, the raw episode, a copy on every entity and edge extracted from it, a
compaction summary, and saved answers that cited it. Retiring only the edge
leaves the rest to be recalled, so this module follows all of them.

Entities rarely repeat the sentence. A model describes them in its own words, so
those texts are found by where they came from (see ``text_origin``). When that is
unknown they go as well: losing a description costs less than keeping what
someone deleted.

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
from typing import Any, Collection, Iterable, Optional

from app.core.authorship import Author, clearance_of
from app.core.hashing import hash_embed
from app.services.changes import ChangeLog, forget, scrub
from app.services.text_origin import FIELDS, load

logger = logging.getLogger(__name__)

REMOVED = "[outdated statement removed]"
ERASE_PROPOSAL = "SET p.content = '{}', p.reason = null, p.result = null, p.erased = true"
# Extraction sometimes returns just a name as an edge's source text. Matching
# that against a whole KB would cut the name out of every document.
_MIN_WORDS = 3
_FACT_LABEL_PREVIEW_CHARS = 200
_WORD = re.compile(r"\w+", re.UNICODE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
_PROSE = ("description", "source_text")
# Names and access levels say nothing about what was stated.
_NOT_TEXT = ("aliases", "clearance_level")
# Shorter words are mostly grammar, in English and in German.
_MIN_WORD_CHARS = 5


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


def cleared(fields: dict, gone: Collection[str], texts: Iterable[str], *, unknown: bool) -> dict:
    """What to write to an entity so that nothing from the episodes ``gone`` is left on it.

    Texts that repeat one of ``texts`` go too, and with ``unknown`` so do a
    description and a quote that nobody can place. Where an entity has a second
    description from another episode, that one takes over.
    """
    texts = list(texts)
    properties, origins = load(fields.get("properties")), load(fields.get("properties_from"))

    def stale(name: str, value: Any, origin: Optional[str]) -> bool:
        if origin in gone or (unknown and origin is None and name in _PROSE):
            return True
        return isinstance(value, str) and any(repeats(value, text) for text in texts)

    left = {
        name: value for name, value in properties.items()
        if name in _NOT_TEXT or not stale(name, value, origins.get(name))
    }
    changes: dict[str, Optional[str]] = {}
    if len(left) != len(properties):
        known = {name: origin for name, origin in origins.items() if name in left}
        changes["properties"] = json.dumps(left)
        changes["properties_from"] = json.dumps(known) if known else None
    for name in _PROSE:
        if fields.get(name) and stale(name, fields[name], fields.get(f"{name}_from")):
            changes[name] = left.get(name)
            changes[f"{name}_from"] = origins.get(name) if name in left else None
    return changes


_ENTITY_FIELDS = ", ".join(f"n.{name} AS {name}" for name in (*_PROSE, "properties", *FIELDS))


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


def sentences_of(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_END.split(text.strip()) if part.strip()]


def is_one_sentence(text: str) -> bool:
    return len(_SENTENCE_END.split(text.strip())) == 1


def _outcome(row: dict, statement: str, linked: set[str], live: set[str]) -> Optional[str]:
    """What remains of a text: its trimmed form, ``""`` to retire it, ``None`` to leave it."""
    rest = without(row["text"] or "", statement)
    if rest is not None:
        return rest
    # The extractor paraphrased, so the wording cannot be located. A single
    # sentence with no current relation left is retired; a longer text stays,
    # because hiding facts that still hold would be the larger error.
    if row["episode_id"] in linked and row["episode_id"] not in live:
        if is_one_sentence(row["text"] or ""):
            return ""
        logger.warning("An outdated statement could not be located in %s; its text is unchanged", row["id"])
    return None


def _scope(kb: str, statement: Statement, before: str, keep_episodes: list[str], author: Optional[Author]) -> dict:
    usable = _pattern(statement.text) is not None
    return {
        "kb": kb,
        "clearance": clearance_of(author),
        "author": None if author is None or author.can_edit else author.id,
        "before": before,
        "episodes": [item for item in statement.episode_ids if item not in keep_episodes],
        # Narrows the rows. The exact match, which tolerates different spacing,
        # happens in Python.
        "words": sorted(set(_WORD.findall(statement.text.lower()))) if usable else ["\0"],
    }


async def still_told(driver, kb: str, statement: Statement, *, before: str, keep_episodes: list[str]) -> int:
    """How many texts ``retire_statement`` would find ``statement`` in, word for word."""
    scope = _scope(kb, statement, before, keep_episodes, None)
    async with driver.session() as session:
        rows = await _rows(session, _FACTS, **scope) + await _rows(session, _EPISODES, keep=keep_episodes, **scope)
    return sum(without(row["text"] or "", statement.text) is not None for row in rows)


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
    scope = _scope(kb, statement, before, keep_episodes, author)
    linked, limited_to = scope["episodes"], scope["author"]
    async with driver.session() as session:
        said = await _rows(session, _STILL_SAYS_SOMETHING, kb=kb, episodes=linked, retiring=retiring)
        live = {row["episode_id"] for row in said}
        # Episodes that said nothing else, and those that did.
        whole: set[str] = set()
        partly = set(linked)
        touched: list[str] = []
        retired_facts: set[str] = set()
        for row in await _rows(session, _FACTS, **scope):
            rest = _outcome(row, statement.text, set(linked), live)
            if rest is None:
                continue
            touched.append(row["id"])
            (partly if rest else whole).add(row["episode_id"])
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
                retired_facts.add(row["id"])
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
            (partly if rest else whole).add(row["id"])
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
        endpoints, cleaned = await _clean_entities(
            session, kb, statement, touched, retired_facts, whole - {None}, partly - {None},
            clearance_of(author), log, others=limited_to is None,
        )
        done.entities = len(cleaned)
        done.answers = await drop_answers(session, kb, [*touched, *endpoints, *cleaned], now, log)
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


def _content_words(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.lower()) if len(word) >= _MIN_WORD_CHARS}


def _concerns(row: dict, statement: str) -> bool:
    """Whether what a longer text says about this entity may be the outdated sentence."""
    label = (row["label"] or "").lower()
    if row["endpoint"] or (label and label in statement.lower()):
        return True
    said = " ".join(str(value) for value in (row["description"], row["source_text"], *load(row["properties"]).values()))
    return bool((_content_words(statement) - _content_words(label)) & _content_words(said))


async def _clean_entities(
    session, kb: str, statement: Statement, facts: list[str], retired_facts: set[str], whole: set[str],
    partly: set[str], clearance: int, log: ChangeLog, *, others: bool,
) -> tuple[list[str], list[str]]:
    """Remove what entities took from the statement. The entities themselves remain.

    ``whole`` are the episodes that said nothing else, ``partly`` those that did.
    ``others`` allows removing what nobody knows the origin of, which may be
    somebody else's. Returns the ends of the relation and the entities changed.
    """
    rows = await _rows(
        session,
        f"""
        CALL {{
            MATCH (n:SpaiderNode {{agent_id: $kb}})-[:RELATION {{id: $edge, agent_id: $kb}}]-()
            RETURN n, null AS fact
            UNION
            MATCH (f:SpaiderNode {{agent_id: $kb}})-[:RELATION {{relation: 'MENTIONS'}}]->(n:SpaiderNode)
            WHERE f.id IN $facts AND n.agent_id = $kb
            RETURN n, f.id AS fact
        }}
        WITH n, collect(fact) AS facts, count(*) AS found
        WHERE coalesce(n.type, '') <> 'FACT' AND coalesce(n.clearance_level, 1) <= $clearance
        RETURN n.id AS id, n.label AS label, facts, found > size(facts) AS endpoint, {_ENTITY_FIELDS}
        """,
        kb=kb, edge=statement.edge_id, facts=facts, clearance=clearance,
    )
    cleaned = []
    for row in rows:
        concerned = _concerns(row, statement.text)
        changes = cleared(
            row, whole | partly if concerned else whole, [statement.text],
            unknown=others and (concerned or not retired_facts.isdisjoint(row["facts"])),
        )
        if changes:
            await log.touch(session, "node", [row["id"]])
            await _update_entity(session, kb, row["id"], changes)
            cleaned.append(row["id"])
    return [row["id"] for row in rows if row["endpoint"]], cleaned


async def _update_entity(session, kb: str, node_id: str, changes: dict) -> None:
    await session.run(
        "MATCH (n:SpaiderNode {id: $id, agent_id: $kb}) SET n += $changes", id=node_id, kb=kb, changes=changes
    )


async def _citing_answers(session, kb: str, node_ids: list[str], since: str = "") -> list[str]:
    rows = await _rows(
        session,
        """
        MATCH (e:Episode {agent_id: $kb, kind: 'answer'})
        WHERE NOT coalesce(e.superseded, false) AND any(id IN $ids WHERE e.metadata CONTAINS id)
          AND e.recorded_at >= $since
        RETURN e.id AS id, e.metadata AS metadata
        """,
        kb=kb, ids=node_ids, since=since,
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
    # Entities that lost a text, whose vectors still have to be computed again.
    changed: list[str] = field(default_factory=list)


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
                   f.created_at AS created_at, collect(DISTINCT n.id) AS mentioned
            """,
            id=fact_id, kb=kb,
        )
        if not rows:
            return done
        fact = rows[0]
        texts = [text for text in (fact["original"], fact["text"]) if text]
        done.text = texts[0] if texts else ""
        found = await _rows(
            session,
            """
            MATCH (e:Episode {agent_id: $kb})
            WHERE NOT e.kind IN ['query', 'answer', 'compaction']
              AND (e.id = $episode OR e.content IN $texts OR e.original_content IN $texts)
            RETURN e.id AS id, e.recorded_at AS at
            """,
            kb=kb, episode=fact["episode_id"], texts=texts,
        )
        episodes = [row["id"] for row in found]
        since = min(str(at) for at in (fact["created_at"], *(row["at"] for row in found)) if at) if found else ""
        # The episode may be gone already, for example with an import from 0.5.
        gone = list({*episodes, *([fact["episode_id"]] if fact["episode_id"] else [])})

        edges, ends = await _erase_edges(session, kb, fact_id, fact["created_at"], texts, gone)
        orphans, done.changed = await _erase_entities(session, kb, fact_id, fact, texts, gone)
        done.edges, done.entities = edges, orphans
        cited = [fact_id, *ends, *done.changed]
        answers = await _citing_answers(session, kb, cited, since)
        await reopen_summaries(session, episodes + answers)
        await session.run("MATCH (e:Episode) WHERE e.id IN $ids DETACH DELETE e", ids=episodes + answers)
        done.episodes = len(episodes) + len(answers)
        await session.run(
            """
            MATCH (i:InteractionNode {agent_id: $kb})-[:INFORMED_BY]->(n:SpaiderNode)
            WHERE n.id IN $ids AND (n.id = $fact OR coalesce(toString(i.timestamp), $since) >= $since)
            DETACH DELETE i
            """,
            kb=kb, ids=cited, fact=fact_id, since=since,
        )
        await forget(session, kb, [fact_id, *episodes, *answers], texts)
        await _erase_closed_proposals(session, kb, texts)
        await session.run(
            """
            MATCH (v:NodeVersion {agent_id: $kb})
            WHERE v.original_id IN $ids
              AND (any(text IN $texts WHERE v.description CONTAINS text OR v.properties CONTAINS text)
                   OR v.description IS NOT NULL AND (v.description_from IS NULL OR v.description_from IN $gone)
                   OR any(id IN $gone WHERE v.properties_from CONTAINS id))
            DETACH DELETE v
            """,
            kb=kb, ids=[fact_id, *fact["mentioned"]], texts=texts, gone=gone,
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


async def _erase_edges(
    session, kb: str, fact_id: str, written_at: Optional[str], texts: list[str], episodes: list[str]
) -> tuple[int, list[str]]:
    """Returns how many relations went, and the entities they connected."""
    rows = await _rows(
        session,
        """
        MATCH (f:SpaiderNode {id: $fact, agent_id: $kb})-[:RELATION {relation: 'MENTIONS'}]->(a:SpaiderNode)
              -[r:RELATION {agent_id: $kb}]-(:SpaiderNode {agent_id: $kb})
        WHERE r.relation <> 'MENTIONS'
        RETURN DISTINCT r.id AS id, r.properties AS properties, r.episode_ids AS episode_ids,
               r.created_at AS created_at, [startNode(r).id, endNode(r).id] AS ends
        """,
        fact=fact_id, kb=kb,
    )
    gone, ends = [], set()
    for row in rows:
        properties = load(row["properties"])
        others = [item for item in row["episode_ids"] or [] if item not in episodes]
        if row["episode_ids"]:
            if len(others) == len(row["episode_ids"]):
                continue
        # Before 0.6 a relation did not name its episode, but one write gave
        # everything it created the same time.
        elif row["created_at"] != written_at and not any(
            repeats(properties.get("source_text"), text) for text in texts
        ):
            continue
        ends.update(row["ends"])
        if not others:
            gone.append(row["id"])
            continue
        for name in _PROSE:
            properties.pop(name, None)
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
    return len(gone), list(ends)


async def _erase_entities(
    session, kb: str, fact_id: str, fact: dict, texts: list[str], episodes: list[str]
) -> tuple[int, list[str]]:
    """Drop entities that exist only because of this text, and clear copies on the others.

    Returns how many were dropped, and which of the others changed.
    """
    rows = await _rows(
        session,
        """
        MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $ids AND coalesce(n.type, '') <> 'FACT'
        RETURN n.id AS id, NOT EXISTS { MATCH (n)-[:RELATION]-(other) WHERE other.id <> $fact } AND (
            n.episode_id IN $episodes
            OR n.episode_id IS NULL AND n.author_id IS NULL AND n.created_at = $written_at
        ) AS orphan
        """,
        kb=kb, ids=fact["mentioned"], fact=fact_id, episodes=episodes, written_at=fact["created_at"],
    )
    orphans = [row["id"] for row in rows if row["orphan"]]
    changed = await erase_entity_copies(session, kb, [row["id"] for row in rows if not row["orphan"]], texts, episodes)
    # Made of the deleted words too. Search by meaning finds the entity again once it has a new one.
    await session.run(
        "MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $ids SET n.embedding = null", kb=kb, ids=changed
    )
    await session.run(
        "MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $ids DETACH DELETE n", kb=kb, ids=orphans
    )
    return len(orphans), changed


async def erase_entity_copies(
    session, kb: str, entity_ids: list[str], texts: list[str], episodes: list[str], *, unknown: bool = True
) -> list[str]:
    """Remove what these entities took from ``episodes``, also from the record that undoing reads.

    The entities themselves remain. ``unknown`` as in ``cleared``. Returns those that changed.
    """
    rows = await _rows(
        session,
        f"""
        MATCH (n:SpaiderNode {{agent_id: $kb}}) WHERE n.id IN $ids AND coalesce(n.type, '') <> 'FACT'
        RETURN n.id AS id, {_ENTITY_FIELDS}
        """,
        kb=kb, ids=entity_ids,
    )
    changed = []
    for row in rows:
        now = row.get("properties_from")
        await scrub(
            session, kb, row["id"],
            lambda was, now=now: cleared({"properties_from": now, **was}, episodes, texts, unknown=unknown),
        )
        changes = cleared(row, episodes, texts, unknown=unknown)
        if changes:
            await _update_entity(session, kb, row["id"], changes)
            changed.append(row["id"])
    return changed


async def reembed(driver, kb: str, entity_ids: list[str], embed) -> None:
    """Give entities whose texts changed a vector made of what is left."""
    from app.models.schemas import Node
    from app.services.entity_resolver import build_embed_text

    async with driver.session() as session:
        rows = await _rows(
            session,
            f"""
            MATCH (n:SpaiderNode {{agent_id: $kb}}) WHERE n.id IN $ids AND n.embedding IS NULL
            RETURN n.id AS id, n.label AS label, n.type AS type, {_ENTITY_FIELDS}
            """,
            kb=kb, ids=entity_ids,
        )
        if not rows:
            return
        nodes = [
            Node(label=row["label"] or "", type=row["type"] or "OTHER", description=row["description"],
                 properties=load(row["properties"]))
            for row in rows
        ]
        vectors = await embed([build_embed_text(node) for node in nodes])
        await session.run(
            """
            UNWIND $rows AS row
            MATCH (n:SpaiderNode {id: row.id, agent_id: $kb}) WHERE n.embedding IS NULL
            SET n.embedding = row.vector
            """,
            kb=kb, rows=[{"id": row["id"], "vector": vector} for row, vector in zip(rows, vectors)],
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
                UNION ALL
                MATCH (n:SpaiderNode {agent_id: $kb})
                WHERE coalesce(n.type, '') <> 'FACT' AND coalesce(n.clearance_level, 1) <= $clearance
                  AND (toLower(n.description) CONTAINS $text OR toLower(n.source_text) CONTAINS $text
                       OR toLower(n.properties) CONTAINS $quoted)
                RETURN count(n) AS n
                UNION ALL
                MATCH (a:SpaiderNode {agent_id: $kb})-[r:RELATION {agent_id: $kb}]->(b:SpaiderNode {agent_id: $kb})
                WHERE coalesce(a.clearance_level, 1) <= $clearance AND coalesce(b.clearance_level, 1) <= $clearance
                  AND toLower(r.properties) CONTAINS $quoted
                RETURN count(r) AS n
            }
            RETURN sum(n) AS n
            """,
            kb=kb, clearance=clearance, text=text.strip().lower(), quoted=json.dumps(text.strip().lower())[1:-1],
        )
    return int(rows[0]["n"] or 0)
