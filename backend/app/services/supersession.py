"""
Ingest-time semantic supersession.

When a newly ingested fact updates a functional relationship (a company's current
CEO, a headquarters, a person's employer), the prior fact is now stale but SpAIder
keeps both, so retrieval returns the contradiction and the reader guesses. This
module resolves that at ingest:

  1. For each new RELATION edge, or for the FACT itself if extraction found no
     relation in it, find prior statements that share an entity, are worded
     alike, or mean something close. This is a cheap Cypher filter, and those
     worded most alike go first.
  2. An LLM JUDGE says which candidates the new fact seems to replace. This is
     the semantic step that a purely structural rule cannot do: SpAIder's
     predicates are coarse (both "X is CEO" and "Y works here" extract as
     HAS_ROLE), so structure alone would wrongly supersede every employee. The
     judge only marks a fact stale when it is the SAME single-valued attribute
     with a changed value, never a coexisting multi-valued fact.
  3. If the wording leaves no doubt (see ``wording``), mark the edge as
     superseded and retire the sentence everywhere else it was stored (see
     ``retirement``). The replacement is recorded, so a person can take it back.

Small models take "supports Polish" for an update of "supports English", and a
fact that is wrongly retired is gone without anyone noticing. So the judge only
suggests. Whatever the wording does not settle stays, is marked as disputed, and
waits for a person (see ``review_service``).

Retiring a fact also needs the same right as editing it. Without that right it
is a dispute as well. Facts above the author's clearance are not considered, and
never reach the judge.

Per-agent (SystemAgent.supersede; default settings.default_supersession). It costs
one LLM call per new statement, and none if nothing older is about the same.
Until 0.6 a model was first asked whether the statement is a state at all. Small
ones say no to "The office moved from Bonn to Berlin", and then the old fact
stayed, without a word to anyone.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from app.config import settings
from app.core.authorship import Author, clearance_of, may_change
from app.core.kb_lock import kb_write_lock
from app.core.vector_index import window_was_full
from app.lib.litellm_retry import acompletion_with_retry
from app.services.audit_store import AuditStore
from app.services.changes import RETIRE, ChangeLog
from app.services.replacing import is_simple, may_outdate, says_it_changed, stands_alone, telling_words
from app.services.retirement import Statement, is_one_sentence, retire_statement, sentences_of
from app.services.wording import leaves_no_doubt, states

logger = logging.getLogger(__name__)

# A statement is known by an id: that of a relation a model found in it, and for a
# sentence with several the smallest, or that of the FACT if it found none. Small
# models find nothing at all in "The canteen closes at 2 pm". Under ``edge_id``, a
# dispute, a replacement and an undo accept either.
_WRITTEN = """
OPTIONAL MATCH ()-[r:RELATION {id: $id, agent_id: $aid}]->()
WITH head(collect(r)) AS r
OPTIONAL MATCH (f:SpaiderNode {id: $id, agent_id: $aid})
RETURN coalesce(r.recorded_at, r.created_at, f.created_at, '') AS at,
       coalesce(r.episode_ids, CASE WHEN f.episode_id IS NULL THEN [] ELSE [f.episode_id] END) AS episodes
"""

# Only strictly older statements are candidates. What was written together shares
# a timestamp, so two facts from one document can never supersede each other, and
# a slow judge for an older one cannot retire a newer one.
#
# Candidates share an entity with the new statement, regardless of the relation
# TYPE. This is deliberately broad: SpAIder's predicates are inconsistent
# ("headquartered in" vs "relocated to"), so requiring the same relation misses
# real updates. The LLM judge does the discrimination.
_CANDIDATE_CYPHER = """
MATCH (a:SpaiderNode {agent_id: $aid})-[r:RELATION]->(b:SpaiderNode {agent_id: $aid})
WHERE NOT coalesce(r.superseded, false)
  AND r.id <> $new_id
  AND coalesce(r.recorded_at, r.created_at, '') < $new_at
  AND coalesce(r.relation, '') <> 'MENTIONS'
  AND (a.id IN $about OR b.id IN $about)
  AND coalesce(a.clearance_level, 1) <= $clearance AND coalesce(b.clearance_level, 1) <= $clearance
RETURN r.id AS edge_id, a.label AS subj, coalesce(r.relation, 'RELATED') AS rel,
       b.label AS obj, coalesce(r.properties, '{}') AS props,
       r.author_id AS written_by, coalesce(r.episode_ids, []) AS episode_ids,
       CASE WHEN coalesce(a.clearance_level, 1) > coalesce(b.clearance_level, 1)
            THEN coalesce(a.clearance_level, 1) ELSE coalesce(b.clearance_level, 1) END AS clearance
ORDER BY size([word IN $words WHERE toLower(r.properties) CONTAINS word]) DESC, r.recorded_at DESC
LIMIT $pool
"""

# Whether relation ``r`` was extracted from the text of ``f``. Before 0.6 only
# the time shows what was written together.
_WRITTEN_WITH = """(f.episode_id IN r.episode_ids
    OR (f.episode_id IS NULL OR r.episode_ids IS NULL) AND r.created_at = f.created_at)"""

# An older FACT that may be read, and what stands for it.
_OLDER = """
  f.id <> $new_id AND NOT coalesce(f.superseded, false) AND coalesce(f.created_at, '') < $new_at
  AND size(f.description) <= $longest AND coalesce(f.clearance_level, 1) <= $clearance"""
_AS_CANDIDATE = f"""
OPTIONAL MATCH (f)-[:RELATION {{relation: 'MENTIONS'}}]->(e:SpaiderNode)
OPTIONAL MATCH (e)-[r:RELATION {{agent_id: $aid}}]-()
WHERE r.relation <> 'MENTIONS' AND NOT coalesce(r.superseded, false) AND {_WRITTEN_WITH}
WITH f, rank, min(r.id) AS relation
RETURN f.id AS edge_id, relation, f.description AS text, f.author_id AS written_by,
       CASE WHEN f.episode_id IS NULL THEN [] ELSE [f.episode_id] END AS episode_ids,
       coalesce(f.clearance_level, 1) AS clearance
ORDER BY rank DESC, f.created_at DESC
"""

# FACTs about the same entity that no relation speaks for.
_FACT_CANDIDATES = f"""
MATCH (f:SpaiderNode {{agent_id: $aid, type: 'FACT'}})-[:RELATION {{relation: 'MENTIONS'}}]->(e:SpaiderNode)
WHERE e.id IN $about AND e.agent_id = $aid AND coalesce(e.clearance_level, 1) <= $clearance AND {_OLDER}
WITH f, collect(DISTINCT e) AS shared, size([word IN $words WHERE toLower(f.description) CONTAINS word]) AS rank
ORDER BY rank DESC, f.created_at DESC LIMIT $pool
WITH * WHERE NOT EXISTS {{
    MATCH (e:SpaiderNode)-[r:RELATION {{agent_id: $aid}}]-()
    WHERE e IN shared AND r.relation <> 'MENTIONS' AND {_WRITTEN_WITH}
}}
{_AS_CANDIDATE}
"""

# Which entity a sentence is about is often left out by a small model, or given
# another name: "app" and "The app". The wording of the sentences still tells.
_SAME_WORDING = f"""
MATCH (f:SpaiderNode {{agent_id: $aid, type: 'FACT'}})
WHERE any(thing IN $things WHERE toLower(f.description) CONTAINS thing) AND {_OLDER}
WITH f, size([word IN $words WHERE toLower(f.description) CONTAINS word]) AS rank
ORDER BY rank DESC, f.created_at DESC LIMIT $pool
{_AS_CANDIDATE}
"""

# And the meaning, where the same thing is said in other words.
_SAME_MEANING = f"""
CALL db.index.vector.queryNodes('spaider_embedding', $k, $embedding) YIELD node AS f, score AS rank
WHERE f.agent_id = $aid AND f.type = 'FACT' AND rank >= $close AND {_OLDER}
WITH f, rank ORDER BY rank DESC LIMIT $nearest
{_AS_CANDIDATE}
"""
_SAME_MEANING_EXACT = f"""
MATCH (f:SpaiderNode {{agent_id: $aid, type: 'FACT'}})
WHERE f.embedding IS NOT NULL AND {_OLDER}
WITH f, vector.similarity.cosine(f.embedding, $embedding) AS rank
WHERE rank >= $close
WITH f, rank ORDER BY rank DESC LIMIT $nearest
{_AS_CANDIDATE}
"""
_EMBEDDING = """
MATCH (f:SpaiderNode {agent_id: $aid, type: 'FACT'})
WHERE (f.id = $id OR f.episode_id IN $episodes) AND f.description = $text AND f.embedding IS NOT NULL
RETURN f.embedding AS embedding LIMIT 1
"""
_NEAREST = 3
# Cosine 0.6. Neo4j maps the cosine to 0..1.
_CLOSE = 0.8
_WINDOW = 200

_NEW_FACTS = """
UNWIND $ids AS id
MATCH (f:SpaiderNode {id: id, agent_id: $aid, type: 'FACT'}) WHERE NOT coalesce(f.superseded, false)
OPTIONAL MATCH (f)-[:RELATION {relation: 'MENTIONS'}]->(e:SpaiderNode)
RETURN f.id AS fact_id, f.description AS text, f.id AS edge_id, collect(DISTINCT e.id) AS about
"""

# Read from the database by a rough comparison of the wording, before the exact one.
_POOL = 50
_LONGEST_FACT = 500
_LONGEST_TEXT = 20_000

_RETIRE_EDGES = """
UNWIND $ids AS edge_id
MATCH ()-[r:RELATION {id: edge_id, agent_id: $aid}]->()
SET r.superseded = true, r.superseded_by = $new_id,
    r.valid_to = coalesce(r.valid_to, $now), r.expired_at = $now, r.texts_retired = true
"""

_RETIRE_FACTS = """
MATCH (f:SpaiderNode {agent_id: $aid, type: 'FACT'}) WHERE f.id IN $ids AND NOT coalesce(f.superseded, false)
SET f.superseded = true, f.superseded_by = $new_id, f.superseded_at = $now
"""

# Every relation that a model found in the text of these FACTs, and in no other text.
_CUT_FROM = """
MATCH (f:SpaiderNode {agent_id: $aid, type: 'FACT'}) WHERE f.id IN $ids AND f.episode_id IS NOT NULL
MATCH (f)-[:RELATION {relation: 'MENTIONS'}]->(:SpaiderNode)-[r:RELATION {agent_id: $aid}]-()
WHERE r.relation <> 'MENTIONS' AND NOT coalesce(r.superseded, false) AND r.episode_ids = [f.episode_id]
  AND coalesce(r.recorded_at, r.created_at) = f.created_at
RETURN DISTINCT f.id AS fact, r.id AS id
"""

MARK_DISPUTED = (
    """
    UNWIND $ids AS edge_id
    MATCH ()-[x:RELATION {id: edge_id, agent_id: $aid}]->()
    SET x.disputed_by = $new_id, x.disputed_by_author = $author, x.disputed_at = $now
    """,
    """
    MATCH (x:SpaiderNode {agent_id: $aid, type: 'FACT'}) WHERE x.id IN $ids
    SET x.disputed_by = $new_id, x.disputed_by_author = $author, x.disputed_at = $now
    """,
)


def edge_text(props, subj: str, obj: str, rel: str) -> str:
    """Best available human sentence for an edge: source_text > description > triple."""
    if isinstance(props, str):
        try:
            props = json.loads(props)
        except Exception:
            props = {}
    props = props or {}
    return (props.get("source_text") or props.get("description") or f"{subj} {rel} {obj}").strip()


@dataclass(frozen=True)
class _New:
    """A statement that was just written. ``edge_id`` stands for it, and ``about`` are the entities in it, if any."""

    edge_id: str
    text: str
    about: list[str]


@dataclass
class _Question:
    """What a person will be asked about one new sentence."""

    new: _New
    sentence: str
    disputed: list[dict]
    unsure: bool  # the author could have retired all of these
    also_new: list[str] = field(default_factory=list)

    def takes_in(self, other: "_Question") -> bool:
        """Join ``other``, if it is a piece of the same sentence that asks the same.

        A sentence that puts two different things out of date still leads to two questions, because one of them
        may be right and the other one not.
        """
        old = {frozenset(_words(item["text"])) for item in self.disputed}
        asks_the_same = other.new.text.strip(" .!") in self.new.text or any(
            frozenset(_words(item["text"])) in old for item in other.disputed
        )
        if self.sentence != other.sentence or not asks_the_same:
            return False
        known = {item["edge_id"] for item in self.disputed}
        self.disputed += [item for item in other.disputed if item["edge_id"] not in known]
        self.unsure = self.unsure and other.unsure
        self.also_new.append(other.new.edge_id)
        return True


def is_comparable(text: Optional[str]) -> bool:
    """Whether a FACT says one thing. A longer text must not go out of date as a whole."""
    return bool(text) and len(text) <= _LONGEST_FACT and is_one_sentence(text)


@dataclass
class Sentence:
    """A text that is one plain statement, and every relation a model cut from it."""

    text: str
    edge_ids: list[str] = field(default_factory=list)
    current: list[str] = field(default_factory=list)
    about: set[str] = field(default_factory=set)

    @property
    def edge_id(self) -> str:
        """The one that stands for all of them, always the same."""
        return min(self.edge_ids)


def _sentence_of(text: str, quote: str) -> Optional[str]:
    """The sentence of ``text`` that a model quoted, in full or in part, or put in its own words."""
    if is_one_sentence(text):
        return text.strip()
    words, best, most = _words(quote), None, 0.0
    for sentence in sentences_of(text):
        if quote and quote.strip().rstrip(".!") in sentence:
            return sentence
        shared = len(words & _words(sentence)) / max(len(words), 1)
        if shared > most:
            best, most = sentence, shared
    return best if most > 0.5 else None


async def whole_sentences(driver, agent_id: str, edge_ids: list[str]) -> dict[str, Sentence]:
    """The sentence each of these relations came from, if that is all it says.

    From "Tom Beck replaced Ana Roth as CEO of Zephyr" a model makes two relations,
    and quotes a part of it for each, or its own words. It is still one statement:
    judged as it was written, and true or outdated as a whole. Written again later,
    it is a new one, although both come from the same episode.
    """
    async with driver.session() as session:
        rows = await (await session.run(
            """
            UNWIND $ids AS id
            MATCH ()-[r:RELATION {id: id, agent_id: $aid}]->()
            WHERE r.relation <> 'MENTIONS' AND size(r.episode_ids) = 1
            MATCH (e:Episode {id: r.episode_ids[0]}) WHERE size(e.content) <= $longest
            RETURN id, e.id AS episode, e.content AS text, coalesce(r.recorded_at, r.created_at) AS at,
                   r.properties AS props
            """,
            ids=edge_ids, aid=agent_id, longest=_LONGEST_TEXT,
        )).data()

        def key(row: dict) -> Optional[tuple]:
            sentence = _sentence_of(row["text"], edge_text(row["props"], "", "", ""))
            says_one_thing = sentence and is_comparable(sentence) and (states(sentence) or is_simple(sentence))
            return (row["episode"], row["at"], sentence) if says_one_thing else None

        texts = {row["episode"]: row["text"] for row in rows}
        whole = {row["id"]: place for row in rows if (place := key(row))}
        if not whole:
            return {}
        found = {place: Sentence(place[2]) for place in whole.values()}
        parts = await (await session.run(
            """
            MATCH (f:SpaiderNode {agent_id: $aid, type: 'FACT'}) WHERE f.episode_id IN $episodes
            MATCH (f)-[:RELATION {relation: 'MENTIONS'}]->(:SpaiderNode)-[r:RELATION {agent_id: $aid}]-()
            WHERE r.relation <> 'MENTIONS' AND r.episode_ids = [f.episode_id]
            RETURN DISTINCT f.episode_id AS episode, r.id AS id, coalesce(r.superseded, false) AS gone,
                   coalesce(r.recorded_at, r.created_at) AS at, [startNode(r).id, endNode(r).id] AS ends,
                   r.properties AS props
            """,
            episodes=list(texts), aid=agent_id,
        )).data()
    for part in parts:
        sentence = found.get(key({**part, "text": texts[part["episode"]]}) or ())
        if sentence is None:
            continue
        sentence.edge_ids.append(part["id"])
        sentence.about.update(part["ends"])
        if not part["gone"]:
            sentence.current.append(part["id"])
    # Written without a FACT, the parts cannot be found, and the quote has to do.
    return {edge_id: found[place] for edge_id, place in whole.items() if edge_id in found[place].edge_ids}


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


async def _alike(session, new: _New, scope: dict, things: list[str]) -> list[dict]:
    """Older FACTs worded like the new statement, or that mean something close to it."""
    rows = await (await session.run(_SAME_WORDING, things=things, **scope)).data() if things else []
    found = await (await session.run(
        _EMBEDDING, aid=scope["aid"], id=new.edge_id, episodes=scope["new_episodes"], text=new.text,
    )).single()
    if found is not None:
        search = {"embedding": found["embedding"], "close": _CLOSE, "nearest": _NEAREST, **scope}
        try:
            near = await (await session.run(_SAME_MEANING, k=_WINDOW, **search)).data()
            full = await window_was_full(session, "spaider_embedding", _WINDOW, found["embedding"])
            if full and len(near) < _NEAREST:
                # The nearest ones belong to other knowledge bases.
                near = await (await session.run(_SAME_MEANING_EXACT, **search)).data()
        except Exception as exc:  # noqa: BLE001 — such as vectors of another size than the index holds
            logger.warning("Older statements were compared by wording only: %s", type(exc).__name__)
            near = []
        rows += [{**row, "near": True} for row in near]
    return rows


async def _candidates(driver, agent_id: str, new: _New, author: Optional[Author]) -> list[dict]:
    """The older statements that ``new`` may replace, those about the same attribute and thing first."""
    subject = states(new.text)
    things = [subject.thing] if subject else telling_words(new.text)
    async with driver.session() as session:
        written = await (await session.run(_WRITTEN, id=new.edge_id, aid=agent_id)).single()
        scope = {
            "aid": agent_id, "new_id": new.edge_id, "new_at": written["at"], "new_episodes": written["episodes"],
            "about": new.about, "clearance": clearance_of(author), "longest": _LONGEST_FACT, "pool": _POOL,
            "words": [word for word in _words(new.text) if len(word) > 2],
        }
        edges = await (await session.run(_CANDIDATE_CYPHER, **scope)).data()
        facts = await (await session.run(_FACT_CANDIDATES, **scope)).data()
        alike = await _alike(session, new, scope, things)

    changed = says_it_changed(new.text)

    def same_subject(text: str) -> bool:
        stated = states(text)
        if subject is not None and stated is not None:
            return stated.about_the_same(subject)
        return may_outdate(new.text, text)

    sentences = await whole_sentences(
        driver, agent_id, [*(row["edge_id"] for row in edges), *(row["relation"] for row in alike if row["relation"])]
    )
    found, taken = [], set()
    for row in edges:
        sentence = sentences.get(row["edge_id"])
        if sentence is None:
            found.append({**row, "text": edge_text(row["props"], row["subj"], row["obj"], row["rel"])})
        elif sentence.edge_id not in taken:
            taken.add(sentence.edge_id)
            found.append({**row, "edge_id": sentence.edge_id, "text": sentence.text})
    # The same sentence may have been written more than once, or be quoted by a relation of another text.
    said = {frozenset(_words(item["text"])) for item in (*found, {"text": new.text})}
    # A relation that says it already speaks for the text it came from.
    quoted = {episode for item in found if same_subject(item["text"]) for episode in item["episode_ids"]}
    alike = [
        row for row in alike
        if (row.get("near") or same_subject(row["text"])) and not quoted.intersection(row["episode_ids"])
    ]
    for row in (*facts, *alike):
        words = frozenset(_words(row["text"]))
        sentence = sentences.get(row["relation"])
        if is_comparable(row["text"]) and words not in said and (sentence is None or sentence.edge_id not in taken):
            said.add(words)
            found.append({**row, "edge_id": sentence.edge_id} if sentence else row)
    # A small model may call everything outdated that it is shown, so it is shown only what may be: the same in
    # other words only if the new statement says that something changed. A sentence that was written several times
    # is shown once, and all of its copies go the same way.
    fitting: dict[frozenset, dict] = {}
    for item in found:
        words = frozenset(_words(item["text"]))
        near = item.get("near") and changed and stands_alone(item["text"]) and words != frozenset(_words(new.text))
        if near or same_subject(item["text"]):
            fitting.setdefault(words, {**item, "copies": []})["copies"].append(item)
    found = list(fitting.values())
    found.sort(
        key=lambda item: (same_subject(item["text"]), len(_words(item["text"]) & _words(new.text))), reverse=True
    )
    new = {"new_at": written["at"], "new_episode_ids": written["episodes"]}
    return [
        {**item, **new, "copies": [{**copy, **new} for copy in item["copies"]]}
        for item in found[: settings.supersession_max_candidates]
    ]


async def _as_written(driver, agent_id: str, items: list[dict]) -> dict[str, str]:
    """The texts that ``items`` and the new statement came from, by episode."""
    episodes = {episode for item in items for episode in (*item["episode_ids"], *item["new_episode_ids"])}
    async with driver.session() as session:
        result = await session.run(
            "MATCH (e:Episode) WHERE e.id IN $ids AND e.agent_id = $aid RETURN e.id AS id, e.content AS text",
            ids=list(episodes), aid=agent_id,
        )
        return {row["id"]: row["text"] for row in await result.data()}


def _is_settled(quote: str, item: dict, texts: dict[str, str]) -> bool:
    """Whether the wording alone shows that the statement ``quote`` replaces ``item``.

    A relation carries the sentence as the model quoted it, and that may lack the
    "interim" or the "was". So what the author wrote counts, unless it is a longer
    text, in which the quote is the only hint at which sentence is meant.
    """
    def wording(quoted: str, episodes: list[str]) -> str:
        whole = [texts[episode] for episode in episodes if is_comparable(texts.get(episode))]
        return next((text for text in whole if states(text)), whole[0] if whole else quoted)

    return leaves_no_doubt(wording(quote, item["new_episode_ids"]), wording(item["text"], item["episode_ids"]))


def _parse_superseded_ids(content: str, valid: set[str]) -> set[str]:
    try:
        m = re.search(r"\{.*\}", content or "", re.DOTALL)
        data = json.loads(m.group(0)) if m else {}
        return {i for i in data.get("superseded_ids", []) if i in valid}
    except Exception:
        return set()


_LLM_FAILURES: contextvars.ContextVar[Optional[list]] = contextvars.ContextVar(
    "supersession_llm_failures", default=None
)


async def _llm_json(prompt: str) -> str:
    """One temperature-0 completion via the configured judge model. '' on failure."""
    kwargs: dict = {
        "model": settings.supersession_judge_model or settings.litellm_fast_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
    }
    if settings.llm_base_url:
        kwargs["api_base"] = settings.llm_base_url
    if settings.llm_api_key:
        kwargs["api_key"] = settings.llm_api_key
    try:
        resp = await acompletion_with_retry(**kwargs)
        return resp.choices[0].message.content or ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("supersession llm call failed: %s", exc)
        failures = _LLM_FAILURES.get()
        if failures is not None:
            failures.append(type(exc).__name__)
        return ""


async def _judge(new_text: str, candidates: list[dict]) -> set[str]:
    """Ask the LLM which candidate facts the new fact replaces. Conservative."""
    numbered = "\n".join(f'- id={c["edge_id"]}: {c["text"]}' for c in candidates)
    prompt = (
        "You maintain a knowledge graph. A NEW fact just arrived. Below are EXISTING "
        "facts that share an entity with it. Decide which existing facts (if any) the "
        "new fact makes OUTDATED. Superseding a fact DELETES it, so be very "
        "conservative.\n\n"
        "A fact is outdated ONLY when the new fact states the SAME persistent, "
        "single-valued ATTRIBUTE of the SAME entity with a CHANGED value — something "
        "where only one value can be current at a time: current CEO/leader, current "
        "headquarters/location, current employer, current job title, current status, "
        "current version, current owner.\n\n"
        "NEVER mark a fact outdated if it is:\n"
        "  - an EVENT that happened at a point in time (a merge, a review, a "
        "deployment, a meeting, a decision made on a date, a hire, a release, a bug "
        "found, a config change). Later events NEVER supersede earlier ones, even "
        "about the same person, repo, or thing.\n"
        "  - a MULTI-VALUED relation where several values coexist (products a company "
        "makes, PRs a person merged, people on a team, skills, customers, tickets, "
        "languages someone speaks, formats or platforms something supports, offices "
        "and branches).\n"
        "  - merely about the same entity without stating the same single-valued "
        "attribute.\n\n"
        "If you cannot name the single-valued attribute that changed, return nothing.\n\n"
        "Examples:\n"
        '  NEW "Priya Nair is the CEO of Zephyr" vs "Idris Kane is the CEO of Zephyr" '
        "-> outdated (current CEO changed).\n"
        '  NEW "Zephyr is now headquartered in Berlin" vs "Zephyr is headquartered in '
        'Lisbon" -> outdated (current HQ changed).\n'
        '  NEW "The owner of the search service is Team Kite" vs "The owner of the '
        'search service is Team Wren" -> outdated (current owner changed).\n'
        '  NEW "The status of Project Alder is on hold" vs "The status of Project Alder '
        'is active" -> outdated (current status changed).\n'
        '  NEW "Zephyr supports SAML" vs "Zephyr supports LDAP" -> NOT outdated (it '
        "can support both).\n"
        '  NEW "Mara speaks Danish" vs "Mara speaks Italian" -> NOT outdated (people '
        "speak several languages).\n"
        '  NEW "Zephyr has an office in Oslo" vs "Zephyr has an office in Rome" -> NOT '
        "outdated (a company can have several offices).\n"
        '  NEW "Sara merged PR#216" vs "Sara merged PR#205" -> NOT outdated (two '
        "separate events).\n"
        '  NEW "Zephyr makes Beam" vs "Zephyr makes Lumen" -> NOT outdated (multiple '
        "products coexist).\n"
        '  NEW "Jin reviewed PR#252" vs "Marcus reviewed PR#254" -> NOT outdated '
        "(separate reviews).\n\n"
        f"NEW fact: {new_text}\n\n"
        f"EXISTING facts:\n{numbered}\n\n"
        'Reply with ONLY JSON: {"superseded_ids": ["<id>", ...]}  (empty list if none).'
    )
    content = await _llm_json(prompt)
    return _parse_superseded_ids(content, {c["edge_id"] for c in candidates})


async def retire(
    driver,
    agent_id: str,
    new_id: str,
    outdated: list[dict],
    author: Optional[Author],
    *,
    decision: Optional[str] = None,
    at: Optional[str] = None,
) -> None:
    """Take ``outdated`` statements out of circulation in favour of ``new_id``.

    ``decision`` is the proposal that undoes it, and ``at`` when the relations
    stopped being current, if that was not now.
    """
    said = {item["edge_id"]: item["text"] for item in outdated if item["edge_id"]}
    for edge_id, sentence in (await whole_sentences(driver, agent_id, list(said))).items():
        said |= {part: said[edge_id] for part in sentence.current if part not in said}
    async with driver.session() as session:
        for row in await (await session.run(_CUT_FROM, aid=agent_id, ids=list(said))).data():
            said.setdefault(row["id"], said[row["fact"]])
    edge_ids = list(said)
    log = ChangeLog(agent_id, new_id, RETIRE, decision)
    # One at a time: two statements cut from the same text would otherwise
    # overwrite each other's result.
    async with kb_write_lock(agent_id):
        try:
            for item in outdated:
                await retire_statement(
                    driver,
                    agent_id,
                    Statement(item["edge_id"] or "", item["text"], item["episode_ids"]),
                    retiring=edge_ids,
                    replaced_by=new_id,
                    before=item["new_at"],
                    keep_episodes=item["new_episode_ids"],
                    author=author,
                    log=log,
                )
            # Last, so that a failure above leaves the edges to be judged again.
            async with driver.session() as session:
                for ref, text in said.items():
                    # One of the two, whichever has this id.
                    await log.touch(session, "edge", [ref], text)
                    await log.touch(session, "node", [ref], text)
                for cypher in (_RETIRE_EDGES, _RETIRE_FACTS):
                    result = await session.run(
                        cypher, ids=edge_ids, new_id=new_id, aid=agent_id,
                        now=at or datetime.now(timezone.utc).isoformat(),
                    )
                    await result.consume()
        finally:
            async with driver.session() as session:
                await log.save(session)
    logger.info("supersession: new edge %s superseded %d prior fact(s)", new_id, len(outdated))


async def _dispute(driver, agent_id: str, question: _Question, disputed: list[dict], author: Optional[Author]) -> None:
    """Leave the contradiction to a person."""
    from app.services.review_service import open_dispute

    edge_ids = [item["edge_id"] for item in disputed]
    author_id = author.id if author else None
    # The same sentence, written once more, is not another question.
    said = hashlib.sha256(" ".join(sorted(_words(question.new.text))).encode()).hexdigest()
    async with kb_write_lock(agent_id):
        new_id = await open_dispute(
            driver, agent_id, question.new.edge_id, edge_ids, author, max(int(item["clearance"]) for item in disputed),
            unsure=question.unsure, said=said, also_new=question.also_new,
        )
    async with driver.session() as session:
        for cypher in MARK_DISPUTED:
            await session.run(
                cypher, ids=edge_ids, new_id=new_id, aid=agent_id, author=author_id,
                now=datetime.now(timezone.utc).isoformat(),
            )
    # Ids only: the audit log is read by people who may not read the knowledge.
    await AuditStore(driver).record_event(
        workflow_id=f"dispute:{new_id}",
        agent_id=agent_id,
        event_type="fact_disputed",
        payload={"actor_id": author_id, "new_edge_id": new_id, "disputed_edge_ids": edge_ids},
    )
    logger.info("supersession: %s leaves %d fact(s) for a person to decide", new_id, len(edge_ids))


async def supersedes(driver, agent_id: str) -> bool:
    """Whether this knowledge base wants the current state (working memory) or the full history (an archive)."""
    try:
        async with driver.session() as session:
            res = await session.run(
                "MATCH (a:SystemAgent {agent_id: $aid}) RETURN coalesce(a.supersede, $d) AS s",
                aid=agent_id, d=bool(settings.default_supersession),
            )
            rec = await res.single()
        return bool(rec["s"]) if rec else bool(settings.default_supersession)
    except Exception:  # noqa: BLE001
        return bool(settings.default_supersession)


async def _by_sentence(driver, agent_id: str, statements: list[_New]) -> list[_New]:
    """Put together what a model cut from one sentence."""
    sentences = await whole_sentences(driver, agent_id, [new.edge_id for new in statements]) if statements else {}
    whole = [_New(item.edge_id, item.text, sorted(item.about)) for item in sentences.values()]
    said: dict[str, _New] = {}
    for new in (*whole, *(new for new in statements if new.edge_id not in sentences)):
        # A piece such as "working out of the Porto office" says nothing about anyone by itself.
        if stands_alone(new.text):
            said.setdefault(" ".join(sorted(_words(new.text))), new)
    return list(said.values())


async def resolve_supersession(driver, agent_id: str, resolved_payload, *, approved: bool = False) -> int:
    """Mark prior facts that the newly written edges supersede. Returns the count.

    The payload's origin says on whose authority. ``approved`` if a person
    accepted this payload: undoing that also takes back what it replaced, so it
    needs no record of its own. Fire-safe: any failure is logged and swallowed so
    ingest always succeeds.
    """
    from app.services.review_service import record_replacement

    origin = getattr(resolved_payload, "_origin", None)
    author: Optional[Author] = origin.author if origin else None
    if not await supersedes(driver, agent_id):
        return 0

    # Collect the knowledge edges worth checking (skip MENTIONS + text-less).
    statements: list[_New] = []
    for edge in getattr(resolved_payload, "edges", []) or []:
        rel = getattr(edge, "relation", None)
        src = getattr(edge, "source_id", None)
        tgt = getattr(edge, "target_id", None)
        if not (rel and src and tgt) or rel == "MENTIONS":
            continue
        # Without a quote there is no sentence to compare, unless the text it came from is one. "WORKS_AT" alone
        # would look like every other relation of that kind.
        quote = edge_text(getattr(edge, "properties", None) or {}, "", "", "")
        statements.append(_New(edge.id, quote, [src, tgt]))
    checked = [new.edge_id for new in statements]
    try:
        statements = await _by_sentence(driver, agent_id, statements)
    except Exception as exc:  # noqa: BLE001
        logger.warning("supersession could not read the new relations: %s", type(exc).__name__)
        return 0
    facts = [node.id for node in getattr(resolved_payload, "nodes", None) or [] if node.type == "FACT"]
    if facts and not statements:
        # No name was recognised, or no relation says enough to be compared.
        try:
            async with driver.session() as session:
                rows = await (await session.run(_NEW_FACTS, aid=agent_id, ids=facts)).data()
        except Exception as exc:  # noqa: BLE001
            logger.warning("supersession could not read new facts: %s", type(exc).__name__)
            return 0
        statements = [_New(row["edge_id"], row["text"], row["about"]) for row in rows if is_comparable(row["text"])]
        checked += [new.edge_id for new in statements]
    if not statements and not facts:
        return 0

    # A failed LLM call looks like "replaces nothing", so remember it, like any
    # failed write: those edges must stay unchecked for the sleep cycle to retry.
    failures: list = []
    _LLM_FAILURES.set(failures)

    async def _mark_checked() -> None:
        if failures:
            return
        try:
            async with driver.session() as session:
                await session.run(
                    """
                    UNWIND $ids AS edge_id
                    MATCH ()-[r:RELATION {id: edge_id, agent_id: $aid}]->()
                    SET r.contradiction_checked = true
                    """,
                    ids=checked,
                    aid=agent_id,
                )
                await session.run(
                    "MATCH (f:SpaiderNode {agent_id: $aid}) WHERE f.id IN $ids SET f.contradiction_checked = true",
                    ids=facts, aid=agent_id,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("supersession could not mark edges checked: %s", type(exc).__name__)

    # Each one uses its own Neo4j session, so the passes are independent, and
    # wall time is the longest call instead of the sum of them.
    llm_slots = asyncio.Semaphore(settings.supersession_max_concurrency)

    async def _limited(call):
        async with llm_slots:
            return await call

    async def _outdated_by(new: _New) -> tuple[_New, list[dict], dict[str, str]]:
        try:
            candidates = await _candidates(driver, agent_id, new, author)
            if not candidates:
                return new, [], {}
            superseded_ids = await _limited(_judge(new.text, candidates))
            outdated = [copy for c in candidates if c["edge_id"] in superseded_ids for copy in c["copies"]]
            return new, outdated, await _as_written(driver, agent_id, outdated) if outdated else {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("supersession pass failed for edge %s: %s", new.edge_id, exc)
            failures.append(type(exc).__name__)
            return new, [], {}

    judged = [one for one in await asyncio.gather(*[_outdated_by(new) for new in statements]) if one[1]]
    # A model quotes one sentence in several pieces. The longest speaks for the others.
    judged.sort(key=lambda one: len(one[0].text), reverse=True)
    gone: set[str] = set()
    questions: list[_Question] = []
    for new, outdated, texts in judged:
        try:
            left = [c for c in outdated if c["edge_id"] not in gone]
            allowed = [c for c in left if may_change(author, c["written_by"])]
            retired = [c for c in allowed if _is_settled(new.text, c, texts)]
            if retired:
                decision = None if approved else await record_replacement(
                    driver, agent_id, new.edge_id, new.text, retired, author
                )
                await retire(driver, agent_id, new.edge_id, retired, author, decision=decision)
                gone |= {c["edge_id"] for c in retired}
            if disputed := [c for c in left if c not in retired]:
                source = " ".join(texts.get(episode, "") for episode in disputed[0]["new_episode_ids"])
                question = _Question(
                    new, _sentence_of(source, new.text) or new.text, disputed, all(c in allowed for c in disputed)
                )
                if not any(earlier.takes_in(question) for earlier in questions):
                    questions.append(question)
        except Exception as exc:  # noqa: BLE001
            logger.warning("supersession pass failed for edge %s: %s", new.edge_id, exc)
            failures.append(type(exc).__name__)
    for question in questions:
        try:
            if disputed := [c for c in question.disputed if c["edge_id"] not in gone]:
                await _dispute(driver, agent_id, question, disputed, author)
        except Exception as exc:  # noqa: BLE001
            logger.warning("supersession could not ask about edge %s: %s", question.new.edge_id, exc)
            failures.append(type(exc).__name__)
    await _mark_checked()
    return len(gone)
