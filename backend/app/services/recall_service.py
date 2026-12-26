"""
Recall: what do we remember about this, without a language model.

Episodes match by hash embedding and nodes by the full-text index, so latency
depends only on Neo4j. Both always find something, so what they find is then held
against the question: a text that covers too little of it is left out, and if
nothing is left, nothing is what we remember (see ``app.core.relevance``).

If the words fit poorly, the question is also compared by meaning, and what is
closest comes first. That takes one request to the embedding model. With
``meaning=True`` this happens every time, with ``False`` never.

Left out, because they are not knowledge: questions that were asked and the
answers to them, unless asked for by kind, and what a model wrote about an
entity. An entity counts only with a description that somebody gave it.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable, Optional

from app.config import settings
from app.core.fulltext import scoped, terms
from app.core.hashing import hash_embed
from app.core.relevance import Question
from app.core.temporal import node_visible, text_at, to_utc_iso
from app.core.vector_index import window_was_full
from app.services import search_around
from app.services.episode_store import Location
from app.services.evidence import WRITTEN_BY_A_MODEL
from app.services.federation import FederationService, policy_predicate, sources_param
from app.services.provenance import origins

_RRF_K = 60
_OVERFETCH = 20
# Kinds written by asking, not by telling.
ASKED = ("query", "answer")
# Below this share of the question covered, its meaning is looked at as well.
_WORDS_FIT = 0.5
_EMBEDDING_SECONDS = 3.0

logger = logging.getLogger(__name__)

_EPISODE_FIELDS = f"""
    e.id AS id, {text_at("e", "content")} AS text, e.kind AS kind, e.session_id AS session_id, e.source AS source,
    e.occurred_at AS occurred_at, e.agent_id AS agent_id, e.metadata AS metadata
"""

_EPISODE_FILTER = """
    e.agent_id = $kb AND e.clearance_level <= $clearance AND e.status <> 'compacted'
    AND NOT coalesce(e.unreviewed, false)
    AND CASE WHEN $kinds IS NULL THEN NOT e.kind IN $asked ELSE e.kind IN $kinds END
    AND ($session IS NULL OR e.session_id = $session)
    AND ($since IS NULL OR e.occurred_at >= $since)
    AND ($until IS NULL OR e.occurred_at <= $until)
    AND CASE WHEN $as_of IS NULL THEN NOT coalesce(e.superseded, false)
             ELSE e.recorded_at <= $as_of AND (e.superseded_at IS NULL OR e.superseded_at > $as_of) END
"""

_EXACT_EPISODES = f"""
    MATCH (e:Episode {{agent_id: $kb}})
    WHERE {_EPISODE_FILTER}
    WITH e, vector.similarity.cosine(e.hash_embedding, $embedding) AS score
    ORDER BY score DESC LIMIT $limit
    RETURN {_EPISODE_FIELDS}, score
"""


@dataclass
class RecallQuery:
    agent_id: str
    text: str = ""
    limit: int = 10
    clearance: int = 1
    kinds: Optional[list[str]] = None
    session_id: Optional[str] = None
    since: Optional[datetime] = None
    until: Optional[datetime] = None
    near: Optional[Location] = None
    radius: float = 100.0
    federated: bool = False
    as_of: Optional[datetime] = None
    include_nodes: bool = True
    # Things of which only the name is known, too. That is no statement, but there may be relations to follow.
    names: bool = False
    # Say with every hit when it was written, by whom, and who approved it.
    provenance: bool = False
    # The share of the question a text has to cover. None is the server's setting, 0 lets everything through.
    min_relevance: Optional[float] = None
    min_similarity: Optional[float] = None
    # Compare by meaning, too: None if the words fit poorly, True always, False never.
    meaning: Optional[bool] = None
    # Bring the statements that hold an exact name or number of the question. See ``search_around``.
    exact: bool = False
    # Say with the best hits what was written right before and after them.
    neighbours: bool = False
    extra: dict = field(default_factory=dict)


def lucene_query(text: str) -> Optional[str]:
    words = [term for term in terms(text) if len(term) > 1][:16]
    return " OR ".join(words) if words else None


def _wording(text: str) -> str:
    """The same statement as an episode and as a fact, whatever the punctuation."""
    return " ".join(text.lower().removeprefix("fact:").split()).rstrip(".!")


class RecallService:
    def __init__(self, driver, embed: Optional[Callable[[str], Awaitable[list[float]]]] = None) -> None:
        self._driver = driver
        self._embed = embed

    async def recall(self, query: RecallQuery) -> list[dict]:
        found = await self._recall(query)
        if query.neighbours and query.text and query.near is None:
            found = await self._with_neighbours(query, found)
        if query.provenance:
            known = await origins(self._driver, query.agent_id, [row["id"] for row in found])
            found = [{**row, **known.get(row["id"], {})} for row in found]
        return found

    async def _recall(self, query: RecallQuery) -> list[dict]:
        episodes = await self._episodes(query)
        if not query.text or query.near is not None:
            return episodes[: query.limit]
        nodes = await self._nodes(query) if query.include_nodes else []
        found = self._merge(episodes, nodes)
        named = {}
        if query.exact:
            rows, named = await self._named(query)
            found = self._merge(found, rows, ranked=True)
        question = Question(query.text, [self._said(row) for row in found])
        for row in found:
            row["score"] = round(question.covered_by(self._said(row)), 3)
        best = max((row["score"] for row in found), default=0.0)
        floor = settings.recall_min_relevance if query.min_relevance is None else query.min_relevance
        poor = best < _WORDS_FIT
        if query.meaning is not False and query.include_nodes and (poor or query.meaning):
            # Some of the words fit, so the question is about something that is known here.
            known = best >= floor > 0
            found = self._merge(found, await self._by_meaning(query, known), ranked=True)
        return self._choose(found, query, by_meaning=poor, named=named)

    @staticmethod
    def _said(row: dict) -> str:
        """What a hit says, with the name of what it is about."""
        name = row.get("label")
        return row["text"] if not name or name.lower() in row["text"].lower() else f"{name}: {row['text']}"

    async def _named(self, query: RecallQuery) -> tuple[list[dict], dict]:
        """The episodes that hold an exact name of the question, and by statement: how much the names it
        holds single it out, which they are, and whether one was marked as a name."""
        held = await search_around.holding(
            self._driver, query.text, self._params(query), _EPISODE_FIELDS, _EPISODE_FILTER
        )
        rows, named = {}, {}
        for term, marked, episodes in held:
            for row in episodes:
                row = {**row, "type": "episode", "score": 0.0, "metadata": json.loads(row.get("metadata") or "{}")}
                rows.setdefault(row["id"], row)
                known = named.setdefault((row["agent_id"], _wording(row["text"])), [0.0, [], False])
                known[0] += 1.0 / len(episodes)
                known[1].append(term)
                known[2] = known[2] or marked
        best_first = sorted(rows.values(), key=lambda row: -named[(row["agent_id"], _wording(row["text"]))][0])
        return best_first, named

    async def _with_neighbours(self, query: RecallQuery, found: list[dict]) -> list[dict]:
        # Only of the own knowledge base: through a grant, what was said elsewhere is not searched either.
        ids = [row["id"] for row in found if row["agent_id"] == query.agent_id]
        around = await search_around.neighbours(self._driver, ids, self._params(query), _EPISODE_FILTER)
        shown = {_wording(row["text"]) for row in found}
        for row in found:
            items = []
            for item in around.get(row["id"], []):
                if _wording(item["text"]) not in shown:
                    shown.add(_wording(item["text"]))
                    items.append(item)
            if items:
                row["next_to"] = items
        return found

    def _choose(self, found: list[dict], query: RecallQuery, by_meaning: bool, named: dict) -> list[dict]:
        floor = settings.recall_min_relevance if query.min_relevance is None else query.min_relevance
        fitting = [row for row in found if row["score"] >= floor or row.get("close")]
        # A name that was marked as one is enough. A word that is only rare adds to what fits, so that a
        # question about something else still finds nothing.
        anything = bool(fitting)
        weights = {}
        for row in found:
            known = named.get((row["agent_id"], _wording(row["text"])))
            if known and (known[2] or anything):
                weights[id(row)] = known[0]
                row["exact"] = known[1]
        fitting = [row for row in found if row["score"] >= floor or row.get("close") or id(row) in weights]
        # Stable, so that equal ones keep the order in which they were found. "When does Atlas ship?" shares one word
        # with everything about Atlas, so the closest by meaning comes before those.
        fitting.sort(key=lambda row: (by_meaning and row.get("close", False), row["score"]), reverse=True)
        # They come first, but leave a third of the places to the rest.
        first = sorted((row for row in fitting if id(row) in weights), key=lambda row: -weights[id(row)])
        first = first[: max(1, query.limit * 2 // 3)]
        ahead = {id(row) for row in first}
        fitting = first + [row for row in fitting if id(row) not in ahead]
        for row in fitting:
            row.pop("close", None)
        return fitting[: query.limit]

    async def _by_meaning(self, query: RecallQuery, known: bool) -> list[dict]:
        """Nodes whose meaning is close to the question. Nothing, if the embedding model does not answer or does not
        fit the index, because its vectors have another size than those that are stored."""
        if self._embed is None:
            return []
        try:
            embedding = await asyncio.wait_for(self._embed(query.text), _EMBEDDING_SECONDS)
            rows = await self._nodes(query, embedding)
        except Exception as exc:  # noqa: BLE001 — recall works without it
            logger.warning("Recall by meaning was skipped: %s", type(exc).__name__)
            return []
        close = query.min_similarity
        if close is None:
            close = settings.query_min_similarity if known else settings.recall_min_similarity
        # Neo4j maps the cosine to 0..1.
        rows = [{**row, "score": round(2 * row["score"] - 1, 3), "close": True} for row in rows]
        return [row for row in rows if row["score"] >= close]

    def _params(self, query: RecallQuery) -> dict:
        return {
            "asked": list(ASKED),
            "kb": query.agent_id,
            "clearance": query.clearance,
            "kinds": query.kinds,
            "session": query.session_id,
            "since": to_utc_iso(query.since),
            "until": to_utc_iso(query.until),
            "as_of": to_utc_iso(query.as_of),
            # More than asked for, because some of it will not fit.
            "limit": query.limit if query.near is not None or not query.text else max(query.limit * 3, 30),
        }

    async def _episodes(self, query: RecallQuery) -> list[dict]:
        params = self._params(query)
        if query.near is not None:
            cypher = f"""
                MATCH (e:Episode {{agent_id: $kb}})
                WHERE e.location IS NOT NULL AND point.distance(e.location, point($center)) <= $radius
                  AND {_EPISODE_FILTER}
                WITH e, point.distance(e.location, point($center)) AS distance
                RETURN {_EPISODE_FIELDS}, -distance AS score
                ORDER BY distance ASC LIMIT $limit
            """
            params.update(center=query.near.as_point(), radius=query.radius)
        elif query.text:
            # The vector index cannot pre-filter by KB, so overfetch. When that is
            # not enough, because other KBs are much larger or the filters are
            # narrow, search this KB exactly below.
            cypher = f"""
                CALL db.index.vector.queryNodes('episode_hash_embedding', $k, $embedding)
                YIELD node AS e, score
                WHERE {_EPISODE_FILTER}
                RETURN {_EPISODE_FIELDS}, score
                ORDER BY score DESC LIMIT $limit
            """
            params.update(k=max(params["limit"] * _OVERFETCH, 200), embedding=hash_embed(query.text))
        else:
            cypher = f"""
                MATCH (e:Episode {{agent_id: $kb}})
                WHERE {_EPISODE_FILTER}
                RETURN {_EPISODE_FIELDS}, 0.0 AS score
                ORDER BY e.occurred_at DESC LIMIT $limit
            """
        async with self._driver.session() as session:
            result = await session.run(cypher, **params)
            rows = [dict(record) async for record in result]
            if "embedding" in params and len(rows) < params["limit"] and await window_was_full(
                session, "episode_hash_embedding", params["k"], params["embedding"]
            ):
                result = await session.run(_EXACT_EPISODES, **params)
                rows = [dict(record) async for record in result]
        for row in rows:
            row["type"] = "episode"
            row["metadata"] = json.loads(row.get("metadata") or "{}")
        return rows

    async def _nodes(self, query: RecallQuery, embedding: Optional[list[float]] = None) -> list[dict]:
        """By words or, with an embedding, by meaning."""
        search = lucene_query(query.text)
        if search is None:
            return []
        limit = max(query.limit * 3, 30)
        if query.federated:
            sources = await FederationService(self._driver).sources_for(query.agent_id, query.clearance)
        else:
            sources = []
        allowed = sources_param(sources) if sources else [
            {"kb": query.agent_id, "max_clearance": query.clearance, "node_types": None, "relation_types": None}
        ]
        as_of_filter = f"AND {node_visible('n')}"
        source = (
            "CALL db.index.fulltext.queryNodes('spaider_label_fulltext', $search, {limit: $k})"
            if embedding is None else "CALL db.index.vector.queryNodes('spaider_embedding', $k, $embedding)"
        )
        written_by_a_model = WRITTEN_BY_A_MODEL.format(n="n")
        cypher = f"""
            {source}
            YIELD node AS n, score
            WHERE n.agent_id IN [s IN $fed_sources | s.kb]
              AND {policy_predicate('n')}
              AND coalesce(n.status, 'active') = 'active'
              AND coalesce(n.type, '') <> 'SKILL'
              AND NOT n:SystemAgent
              // A name alone says nothing, and what a model wrote about it is not evidence.
              AND ($names OR n.type = 'FACT' OR n.description IS NOT NULL AND NOT {written_by_a_model})
              {as_of_filter}
            RETURN n.id AS id,
                   coalesce(CASE WHEN NOT {written_by_a_model} THEN {text_at('n', 'description')} END, n.label) AS text,
                   n.type AS kind, n.label AS label, n.agent_id AS agent_id, score
            ORDER BY score DESC LIMIT $limit
        """
        async with self._driver.session() as session:
            result = await session.run(
                cypher,
                search=scoped(search, [item["kb"] for item in allowed]),
                embedding=embedding,
                k=max(limit * _OVERFETCH, 100),
                fed_sources=allowed,
                limit=limit,
                as_of=to_utc_iso(query.as_of),
                names=query.names,
            )
            rows = [dict(record) async for record in result]
        for row in rows:
            row["type"] = "node"
            if row["kind"] != "FACT":
                row["text"] = self._said(row)
        return rows

    @staticmethod
    def _merge(first: list[dict], second: list[dict], ranked: bool = False) -> list[dict]:
        """Both lists as one, each statement once, best first by reciprocal rank.

        A statement that is both an episode and a fact is returned as the fact, whose id can be
        used elsewhere, with what the episode knows about when and where it was said. With
        ``ranked``, the rows of ``first`` keep their order and their scores.
        """
        places: dict[tuple, float] = {}
        rows: dict[tuple, dict] = {}
        for found in (first, second):
            for position, row in enumerate(found):
                key = (row["agent_id"], _wording(row["text"]))
                places[key] = places.get(key, 0.0) + 1.0 / (_RRF_K + position + 1)
                known = rows.get(key)
                if known is None:
                    rows[key] = row
                elif known["type"] == row["type"]:
                    known["score"] = max(known["score"], row["score"]) if ranked else known["score"]
                    known["close"] = known.get("close") or row.get("close", False)
                else:
                    node, episode = (row, known) if row["type"] == "node" else (known, row)
                    rows[key] = {**episode, **node, "episode_id": episode["id"]}
        order = list(rows) if ranked else sorted(rows, key=lambda key: places[key], reverse=True)
        return [rows[key] for key in order]
