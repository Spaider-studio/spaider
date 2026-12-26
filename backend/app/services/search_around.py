"""
What a search by meaning and by rare words misses.

**Exact names.** A number such as ``#2914``, a name in backticks or quotes, or a word that hardly any
statement holds, brings the statements that hold it, however the rest of them reads.

**Neighbours.** A single statement often only makes sense with the one before it: "I'll make it POST
only" does not say what "it" is. Two statements are next to each other if they are of one knowledge
base, have the same source, session and author, and were written one directly after the other,
at most ``_APART`` apart. The order is the time of writing and, within one import, the time it was
said. Where both are the same, nothing tells the order, and there are no neighbours.

Both read episodes only through the filter of the caller's own search, so they show nothing that the
caller could not find by itself.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from app.core.fulltext import scoped
from app.core.relevance import _EMPTY
from app.core.temporal import node_visible, text_at

logger = logging.getLogger(__name__)

_QUOTED = re.compile(
    r"""`([^`\n]{2,80})`|"([^"\n]{2,80})"|“([^”\n]{2,80})”|„([^“\n]{2,80})“|(?<!\w)'([^'\n]{2,80})'(?!\w)"""
)
_TOKEN = re.compile(r"#?\w+(?:[.\-]\w+)*")
_MOST_TERMS = 12
# A name that more statements hold than this does not single anything out.
_NAMED_AT_MOST = 40
# A word that nobody marked counts if this few statements hold it, and they are at most one in fifty.
_RARE_AT_MOST = 3
_RARE_SHARE = 50

# Hits that get their neighbours, and how far apart two statements may have been written.
_HITS = 3
_APART = timedelta(minutes=10)


def names_in(text: str) -> tuple[list[str], list[str]]:
    """What a question names exactly, and its other words that may turn out to be rare."""
    marked = [next(part for part in found if part).strip() for found in _QUOTED.findall(text)]
    other = []
    for token in _TOKEN.findall(_QUOTED.sub(" ", text)):
        if "_" in token or (len(token) > 1 and any(char.isdigit() for char in token)):
            marked.append(token)
        elif len(token) >= 4 and token.lower() not in _EMPTY:
            other.append(token)
    marked = [name for name in dict.fromkeys(marked) if re.search(r"\w", name)]
    return marked[:_MOST_TERMS], list(dict.fromkeys(other))[:_MOST_TERMS]


def _phrase(term: str, kb: str) -> str:
    return scoped('content:"' + term.replace("\\", "\\\\").replace('"', '\\"') + '"', [kb])


async def holding(driver, text: str, params: dict, fields: str, visible: str) -> list[tuple[str, bool, list[dict]]]:
    """For every name in ``text`` that singles something out: the name, whether it was marked as one,
    and the episodes that hold it."""
    marked, other = names_in(text)
    terms = [*marked, *other]
    if not terms:
        return []
    cypher = f"""
        UNWIND $terms AS term
        CALL {{
            WITH term
            CALL db.index.fulltext.queryNodes('episode_text', term.search) YIELD node AS e
            WHERE {visible}
            RETURN e LIMIT $most
        }}
        RETURN term.name AS term, {fields}
    """
    search = [{"name": term, "search": _phrase(term, params["kb"])} for term in terms]
    try:
        async with driver.session() as session:
            rows = await (await session.run(cypher, **params, terms=search, most=_NAMED_AT_MOST + 1)).data()
            found: dict[str, list[dict]] = {}
            for row in rows:
                found.setdefault(row.pop("term"), []).append(row)
            rare = [term for term in other if 0 < len(found.get(term, [])) <= _RARE_AT_MOST]
            if rare:
                need = _RARE_SHARE * max(len(found[term]) for term in rare)
                total = (await (await session.run(
                    "MATCH (e:Episode {agent_id: $kb}) WITH e LIMIT $need RETURN count(e) AS total",
                    kb=params["kb"], need=need,
                )).single())["total"]
                rare = [term for term in rare if total >= _RARE_SHARE * len(found[term])]
    except Exception as exc:  # noqa: BLE001, the index may still be filling and the search works without it
        logger.warning("Search for exact names was skipped: %s", type(exc).__name__)
        return []
    return [
        (term, term in marked, found[term])
        for term in terms
        if term in rare or (term in marked and 0 < len(found.get(term, [])) <= _NAMED_AT_MOST)
    ]


_SAME_GROUP = """
    {e}.kind <> 'compaction' AND coalesce({e}.source, '') = coalesce({source}, '')
    AND coalesce({e}.session_id, '') = coalesce({session}, '')
    AND coalesce({e}.author_id, '') = coalesce({author}, '')
"""

# The episode behind each hit, and whether another one was written at the very same time.
_BEHIND = f"""
    UNWIND $ids AS id
    OPTIONAL MATCH (n:SpaiderNode {{id: id, agent_id: $kb, type: 'FACT'}})
    MATCH (h:Episode {{id: coalesce(n.episode_id, id)}}) WHERE h.agent_id = $kb
    OPTIONAL MATCH (t:Episode {{agent_id: $kb, recorded_at: h.recorded_at, occurred_at: h.occurred_at}})
    WHERE t <> h AND {_SAME_GROUP.format(e="t", source="h.source", session="h.session_id", author="h.author_id")}
    RETURN id AS hit, h.id AS id, h.recorded_at AS recorded_at, h.occurred_at AS occurred_at, h.source AS source,
           h.session_id AS session_id, h.author_id AS author_id, count(t) AS tied
"""

_SIDES = (("before", "<", "DESC", ">="), ("after", ">", "ASC", "<="))


def _side(visible: str, than: str, order: str, limit: str) -> str:
    return f"""
        MATCH (e:Episode {{agent_id: $kb}})
        WHERE e.recorded_at {limit} $edge AND e.id <> $hit
          AND (e.recorded_at {than} $recorded_at OR e.recorded_at = $recorded_at AND e.occurred_at {than} $occurred_at)
          AND {_SAME_GROUP.format(e="e", source="$group_source", session="$group_session", author="$group_author")}
          AND {visible}
        RETURN e.id AS id, {text_at("e", "content")} AS text, e.occurred_at AS occurred_at,
               e.recorded_at AS recorded_at
        ORDER BY e.recorded_at {order}, e.occurred_at {order} LIMIT 2
    """


# A statement is also a FACT. Whoever may not see that one, or finds it replaced, does not get it from here either.
_WITHHELD = f"""
    MATCH (n:SpaiderNode {{agent_id: $kb, type: 'FACT'}}) WHERE n.episode_id IN $ids
    AND NOT (coalesce(n.clearance_level, 1) <= $clearance AND coalesce(n.status, 'active') = 'active'
             AND {node_visible("n")})
    RETURN n.episode_id AS id
"""


async def neighbours(driver, ids: list[str], params: dict, visible: str) -> dict[str, list[dict]]:
    """By id of a hit, the statements written before and after it. At most ``_HITS`` hits get any."""
    found: dict[str, list[dict]] = {}
    try:
        async with driver.session() as session:
            behind = await (await session.run(_BEHIND, ids=ids[:_HITS], kb=params["kb"])).data()
            for hit in behind:
                if hit["tied"]:
                    continue
                recorded = datetime.fromisoformat(hit["recorded_at"])
                for where, than, order, limit in _SIDES:
                    edge = recorded - _APART if where == "before" else recorded + _APART
                    rows = await (await session.run(
                        _side(visible, than, order, limit), **params, edge=edge.isoformat(), hit=hit["id"],
                        recorded_at=hit["recorded_at"], occurred_at=hit["occurred_at"],
                        group_source=hit["source"], group_session=hit["session_id"], group_author=hit["author_id"],
                    )).data()
                    times = [(row["recorded_at"], row["occurred_at"]) for row in rows]
                    if not rows or (len(rows) > 1 and times[0] == times[1]):
                        continue
                    found.setdefault(hit["hit"], []).append({
                        "id": rows[0]["id"], "where": where, "text": rows[0]["text"],
                        "written_at": str(rows[0]["occurred_at"])[:10],
                    })
            listed = [item["id"] for items in found.values() for item in items]
            if listed:
                withheld = await (await session.run(_WITHHELD, ids=listed, **params)).data()
                gone = {row["id"] for row in withheld}
                found = {hit: [item for item in items if item["id"] not in gone] for hit, items in found.items()}
    except Exception as exc:  # noqa: BLE001, a hit is a hit without them
        logger.warning("Neighbours were skipped: %s", type(exc).__name__)
        return {}
    return found
