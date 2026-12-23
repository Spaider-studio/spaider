"""
Ingest-time semantic supersession.

When a newly ingested fact updates a functional relationship (a company's current
CEO, a headquarters, a person's employer), the prior fact is now stale but SpAIder
keeps both, so retrieval returns the contradiction and the reader guesses. This
module resolves that at ingest:

  1. For each new RELATION edge, or for the FACT itself if extraction found no
     relation in it, find prior statements that share an entity, or that state
     the same attribute of the same thing in their wording. This is a cheap
     Cypher filter, and those worded most alike go first.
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

Per-agent (SystemAgent.supersede; default settings.default_supersession). A
per-fact state-vs-event gate means events skip supersession entirely; a
state-assertion fact costs one LLM call per candidate it has.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from app.config import settings
from app.core.authorship import Author, clearance_of, may_change
from app.core.kb_lock import kb_write_lock
from app.lib.litellm_retry import acompletion_with_retry
from app.services.audit_store import AuditStore
from app.services.changes import RETIRE, ChangeLog
from app.services.retirement import Statement, is_one_sentence, retire_statement
from app.services.wording import leaves_no_doubt, states, states_the_present

logger = logging.getLogger(__name__)

# Only strictly older statements are candidates. What was written together shares
# a timestamp, so two facts from one document can never supersede each other, and
# a slow judge for an older one cannot retire a newer one.
#
# Candidates share an entity with the new statement, regardless of the relation
# TYPE. This is deliberately broad: SpAIder's predicates are inconsistent
# ("headquartered in" vs "relocated to"), so requiring the same relation misses
# real updates. The LLM judge does the discrimination.
_CANDIDATE_CYPHER = """
MATCH ()-[new:RELATION {id: $new_id, agent_id: $aid}]->()
WITH new, coalesce(new.recorded_at, new.created_at, '') AS new_at
MATCH (a:SpaiderNode {agent_id: $aid})-[r:RELATION]->(b:SpaiderNode {agent_id: $aid})
WHERE NOT coalesce(r.superseded, false)
  AND r.id <> $new_id
  AND coalesce(r.recorded_at, r.created_at, '') < new_at
  AND coalesce(r.relation, '') <> 'MENTIONS'
  AND (a.id IN $about OR b.id IN $about)
  AND coalesce(a.clearance_level, 1) <= $clearance AND coalesce(b.clearance_level, 1) <= $clearance
RETURN r.id AS edge_id, a.label AS subj, coalesce(r.relation, 'RELATED') AS rel,
       b.label AS obj, coalesce(r.properties, '{}') AS props,
       r.author_id AS written_by, coalesce(r.episode_ids, []) AS episode_ids,
       new_at, coalesce(new.episode_ids, []) AS new_episode_ids,
       CASE WHEN coalesce(a.clearance_level, 1) > coalesce(b.clearance_level, 1)
            THEN coalesce(a.clearance_level, 1) ELSE coalesce(b.clearance_level, 1) END AS clearance
ORDER BY size([word IN $words WHERE toLower(r.properties) CONTAINS word]) DESC, r.recorded_at DESC
LIMIT $pool
"""

# For "The status of Project Umbra is active" a model often returns the project
# and no relation. Then the FACT itself is compared, and one of its MENTIONS
# edges stands for it, always the same one. A dispute, an undo and the sleep
# cycle can treat that edge like any other.
#
# Whether relation ``r`` was extracted from the text of ``f``. Before 0.6 only
# the time shows what was written together.
_WRITTEN_WITH = """(f.episode_id IN r.episode_ids
    OR (f.episode_id IS NULL OR r.episode_ids IS NULL) AND r.created_at = f.created_at)"""

_FACT_CANDIDATES = f"""
MATCH ()-[new:RELATION {{id: $new_id, agent_id: $aid}}]->()
WITH new, coalesce(new.recorded_at, new.created_at, '') AS new_at
MATCH (f:SpaiderNode {{agent_id: $aid, type: 'FACT'}})-[m:RELATION {{relation: 'MENTIONS'}}]->(e:SpaiderNode)
WHERE e.id IN $about AND e.agent_id = $aid
  AND NOT coalesce(f.superseded, false)
  AND coalesce(m.recorded_at, m.created_at, '') < new_at
  AND size(f.description) <= $longest
  AND coalesce(f.clearance_level, 1) <= $clearance AND coalesce(e.clearance_level, 1) <= $clearance
WITH new, new_at, f, collect(DISTINCT e) AS shared, max(coalesce(m.recorded_at, m.created_at)) AS at
ORDER BY size([word IN $words WHERE toLower(f.description) CONTAINS word]) DESC, at DESC LIMIT $pool
WITH * WHERE NOT EXISTS {{
    MATCH (e:SpaiderNode)-[r:RELATION {{agent_id: $aid}}]-()
    WHERE e IN shared AND r.relation <> 'MENTIONS' AND {_WRITTEN_WITH}
}}
MATCH (f)-[m:RELATION {{relation: 'MENTIONS'}}]->()
RETURN min(m.id) AS edge_id, f.description AS text, f.author_id AS written_by,
       CASE WHEN f.episode_id IS NULL THEN [] ELSE [f.episode_id] END AS episode_ids,
       new_at, coalesce(new.episode_ids, []) AS new_episode_ids,
       reduce(top = coalesce(f.clearance_level, 1), e IN shared |
              CASE WHEN coalesce(e.clearance_level, 1) > top THEN e.clearance_level ELSE top END) AS clearance
"""

# Facts written before 0.6 may lack the entity they are about, and "Umbra" may
# be an entity of its own beside "Project Umbra". Their wording still tells.
_SAME_WORDING = """
MATCH ()-[new:RELATION {id: $new_id, agent_id: $aid}]->()
WITH new, coalesce(new.recorded_at, new.created_at, '') AS new_at
MATCH (f:SpaiderNode {agent_id: $aid, type: 'FACT'})
WHERE toLower(f.description) CONTAINS $thing AND size(f.description) <= $longest
  AND NOT coalesce(f.superseded, false) AND coalesce(f.clearance_level, 1) <= $clearance
MATCH (f)-[m:RELATION {relation: 'MENTIONS'}]->()
WITH new, new_at, f, min(m.id) AS edge_id, max(coalesce(m.recorded_at, m.created_at)) AS at
WHERE at < new_at
RETURN edge_id, f.description AS text, f.author_id AS written_by,
       CASE WHEN f.episode_id IS NULL THEN [] ELSE [f.episode_id] END AS episode_ids,
       new_at, coalesce(new.episode_ids, []) AS new_episode_ids,
       coalesce(f.clearance_level, 1) AS clearance
ORDER BY size([word IN $words WHERE toLower(f.description) CONTAINS word]) DESC, at DESC LIMIT $pool
"""

_NEW_FACTS = """
UNWIND $ids AS id
MATCH (f:SpaiderNode {id: id, agent_id: $aid, type: 'FACT'})-[m:RELATION {relation: 'MENTIONS'}]->(e:SpaiderNode)
WHERE NOT coalesce(f.superseded, false)
RETURN f.id AS fact_id, f.description AS text, min(m.id) AS edge_id, collect(DISTINCT e.id) AS about
"""

# Read from the database by a rough comparison of the wording, before the exact one.
_POOL = 50
_LONGEST_FACT = 500

_RETIRE_EDGES = """
UNWIND $ids AS edge_id
MATCH ()-[r:RELATION {id: edge_id, agent_id: $aid}]->()
SET r.superseded = true, r.superseded_by = $new_id,
    r.valid_to = coalesce(r.valid_to, $now), r.expired_at = $now, r.texts_retired = true
"""

_DISPUTE_EDGES = """
UNWIND $ids AS edge_id
MATCH ()-[r:RELATION {id: edge_id, agent_id: $aid}]->()
SET r.disputed_by = $new_id, r.disputed_by_author = $author, r.disputed_at = $now
"""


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
    """A statement that was just written. ``edge_id`` stands for it, and ``about`` are the entities in it."""

    edge_id: str
    text: str
    about: list[str]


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


async def whole_sentences(driver, agent_id: str, edge_ids: list[str]) -> dict[str, Sentence]:
    """The sentence each of these relations came from, if that is all the text says.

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
            RETURN id, e.id AS episode, e.content AS text, coalesce(r.recorded_at, r.created_at) AS at
            """,
            ids=edge_ids, aid=agent_id, longest=_LONGEST_FACT,
        )).data()
        rows = [row for row in rows if is_comparable(row["text"]) and states(row["text"])]
        if not rows:
            return {}
        found = {(row["episode"], row["at"]): Sentence(row["text"]) for row in rows}
        parts = await (await session.run(
            """
            MATCH (f:SpaiderNode {agent_id: $aid, type: 'FACT'}) WHERE f.episode_id IN $episodes
            MATCH (f)-[:RELATION {relation: 'MENTIONS'}]->(:SpaiderNode)-[r:RELATION {agent_id: $aid}]-()
            WHERE r.relation <> 'MENTIONS' AND r.episode_ids = [f.episode_id]
            RETURN DISTINCT f.episode_id AS episode, r.id AS id, coalesce(r.superseded, false) AS gone,
                   coalesce(r.recorded_at, r.created_at) AS at, [startNode(r).id, endNode(r).id] AS ends
            """,
            episodes=[episode for episode, _ in found], aid=agent_id,
        )).data()
    for part in parts:
        sentence = found.get((part["episode"], part["at"]))
        if sentence is None:
            continue
        sentence.edge_ids.append(part["id"])
        sentence.about.update(part["ends"])
        if not part["gone"]:
            sentence.current.append(part["id"])
    # Written without a FACT, the parts cannot be found, and the quote has to do.
    whole = {row["id"]: found[row["episode"], row["at"]] for row in rows}
    return {edge_id: sentence for edge_id, sentence in whole.items() if edge_id in sentence.edge_ids}


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


async def _candidates(driver, agent_id: str, new: _New, author: Optional[Author]) -> list[dict]:
    """The older statements that ``new`` may replace, those about the same attribute and thing first."""
    subject = states(new.text)
    scope = {
        "aid": agent_id, "new_id": new.edge_id, "about": new.about, "clearance": clearance_of(author),
        "words": [word for word in _words(new.text) if len(word) > 2], "pool": _POOL,
    }
    async with driver.session() as session:
        edges = await (await session.run(_CANDIDATE_CYPHER, **scope)).data()
        facts = await (await session.run(_FACT_CANDIDATES, longest=_LONGEST_FACT, **scope)).data()
        alike = await (
            await session.run(_SAME_WORDING, longest=_LONGEST_FACT, thing=subject.thing, **scope)
        ).data() if subject else []

    def same_subject(text: str) -> bool:
        stated = states(text) if subject else None
        return stated is not None and stated.about_the_same(subject)

    sentences = await whole_sentences(driver, agent_id, [row["edge_id"] for row in edges])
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
    alike = [row for row in alike if same_subject(row["text"]) and not quoted.intersection(row["episode_ids"])]
    for row in (*facts, *alike):
        words = frozenset(_words(row["text"]))
        if is_comparable(row["text"]) and words not in said:
            said.add(words)
            found.append(row)
    found.sort(
        key=lambda item: (same_subject(item["text"]), len(_words(item["text"]) & _words(new.text))), reverse=True
    )
    return found[: settings.supersession_max_candidates]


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

    new, old = wording(quote, item["new_episode_ids"]), wording(item["text"], item["episode_ids"])
    return leaves_no_doubt(new, old) and (states(new) is not None or leaves_no_doubt(quote, old))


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


async def _is_state_update(new_text: str) -> bool:
    """Gate: only a CURRENT-STATE assertion can supersede a prior fact.

    This is the cheap per-fact filter that kills the bulk of false positives on
    real corpora, which are mostly EVENTS. An event (a merge, review, decision,
    hire, message, bug) never invalidates a prior fact, so it never even looks
    for supersession candidates. Conservative: unclear/parse-fail -> not a state.
    "The owner of X is Y" and "X moved its headquarters to Y" need no model to be
    recognised, and small ones miss them.
    """
    if states_the_present(new_text):
        return True
    prompt = (
        "Does this sentence assert a CURRENT, SINGLE-VALUED STATE or ATTRIBUTE — "
        "something with exactly one value at a time that a later fact could change "
        "(a company's current CEO/leader, its current headquarters, a person's "
        "current employer/title, a current status/version/owner)?\n"
        "Answer NO if it instead describes an EVENT or action that happened at a "
        "time (a merge, review, deployment, decision, hire, message, bug report, "
        "config change) or a multi-valued fact, where a second value adds to the first "
        "(languages someone speaks, formats or platforms a product supports, offices "
        "a company has, members, customers). Past-tense actions are events.\n\n"
        f"Sentence: {new_text}\n\n"
        'Reply ONLY: {"is_state": true} or {"is_state": false}.'
    )
    content = await _llm_json(prompt)
    try:
        m = re.search(r"\{.*\}", content, re.DOTALL)
        return bool(json.loads(m.group(0)).get("is_state", False)) if m else False
    except Exception:
        return False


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
                for edge_id, text in said.items():
                    await log.touch(session, "edge", [edge_id], text)
                result = await session.run(
                    _RETIRE_EDGES, ids=edge_ids, new_id=new_id, aid=agent_id,
                    now=at or datetime.now(timezone.utc).isoformat(),
                )
                await result.consume()
        finally:
            async with driver.session() as session:
                await log.save(session)
    logger.info("supersession: new edge %s superseded %d prior fact(s)", new_id, len(outdated))


async def _dispute(
    driver, agent_id: str, new_id: str, disputed: list[dict], author: Optional[Author], *, unsure: bool
) -> None:
    """Leave the contradiction to a person. ``unsure`` if the author could have retired all of these."""
    from app.services.review_service import open_dispute

    edge_ids = [item["edge_id"] for item in disputed]
    author_id = author.id if author else None
    async with driver.session() as session:
        await session.run(
            _DISPUTE_EDGES, ids=edge_ids, new_id=new_id, aid=agent_id, author=author_id,
            now=datetime.now(timezone.utc).isoformat(),
        )
    clearance = max(int(item["clearance"]) for item in disputed)
    await open_dispute(driver, agent_id, new_id, edge_ids, author, clearance, unsure=unsure)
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
                aid=agent_id, d=settings.default_supersession,
            )
            rec = await res.single()
        return bool(rec["s"]) if rec else settings.default_supersession
    except Exception:  # noqa: BLE001
        return settings.default_supersession


async def _by_sentence(driver, agent_id: str, statements: list[_New]) -> list[_New]:
    """Put together what a model cut from one sentence."""
    sentences = await whole_sentences(driver, agent_id, [new.edge_id for new in statements]) if statements else {}
    whole = {item.edge_id: _New(item.edge_id, item.text, sorted(item.about)) for item in sentences.values()}
    return [*whole.values(), *(new for new in statements if new.edge_id not in sentences)]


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
    related = False
    for edge in getattr(resolved_payload, "edges", []) or []:
        rel = getattr(edge, "relation", None)
        src = getattr(edge, "source_id", None)
        tgt = getattr(edge, "target_id", None)
        if not (rel and src and tgt) or rel == "MENTIONS":
            continue
        related = True
        new_text = edge_text(getattr(edge, "properties", None) or {}, "", "", rel)
        if new_text:
            statements.append(_New(edge.id, new_text, [src, tgt]))
    checked = [new.edge_id for new in statements]
    try:
        statements = await _by_sentence(driver, agent_id, statements)
    except Exception as exc:  # noqa: BLE001
        logger.warning("supersession could not read the new relations: %s", type(exc).__name__)
        return 0
    facts = [node.id for node in getattr(resolved_payload, "nodes", None) or [] if node.type == "FACT"]
    if facts and not related:
        try:
            async with driver.session() as session:
                rows = await (await session.run(_NEW_FACTS, aid=agent_id, ids=facts)).data()
        except Exception as exc:  # noqa: BLE001
            logger.warning("supersession could not read new facts: %s", type(exc).__name__)
            return 0
        statements = [_New(row["edge_id"], row["text"], row["about"]) for row in rows if is_comparable(row["text"])]
        checked = [new.edge_id for new in statements]
    if not statements and not facts:
        return 0

    # A failed LLM call looks like "not a state update", so remember it, like any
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

    # Phase 1 — classify each distinct fact as a state assertion, CONCURRENTLY.
    # Previously this was one serial LLM call per edge; the calls are
    # independent, so we fan them out and dedup by text (one call per fact).
    llm_slots = asyncio.Semaphore(settings.supersession_max_concurrency)

    async def _limited(call):
        async with llm_slots:
            return await call

    unique_texts = list({new.text for new in statements})
    state_flags = await asyncio.gather(
        *[_limited(_is_state_update(t)) for t in unique_texts], return_exceptions=True
    )
    state_map = {
        t: (flag is True)  # a failed classification (Exception) → not a state
        for t, flag in zip(unique_texts, state_flags)
    }
    states = [new for new in statements if state_map.get(new.text)]
    if not states:
        await _mark_checked()
        return 0

    # Phase 2 — for each state assertion, search candidates + judge + mark,
    # CONCURRENTLY. Each one uses its own Neo4j session, so the passes are
    # independent; wall time collapses from sum-of-calls to max-of-calls.
    async def _process(new: _New) -> int:
        try:
            candidates = await _candidates(driver, agent_id, new, author)
            if not candidates:
                return 0
            superseded_ids = await _limited(_judge(new.text, candidates))
            outdated = [c for c in candidates if c["edge_id"] in superseded_ids]
            allowed = [c for c in outdated if may_change(author, c["written_by"])]
            texts = await _as_written(driver, agent_id, allowed) if allowed else {}
            retired = [c for c in allowed if _is_settled(new.text, c, texts)]
            disputed = [c for c in outdated if c not in retired]
            if disputed:
                await _dispute(
                    driver, agent_id, new.edge_id, disputed, author, unsure=all(c in allowed for c in disputed)
                )
            if retired:
                decision = None if approved else await record_replacement(
                    driver, agent_id, new.edge_id, new.text, retired, author
                )
                await retire(driver, agent_id, new.edge_id, retired, author, decision=decision)
            return len(retired)
        except Exception as exc:  # noqa: BLE001
            logger.warning("supersession pass failed for edge %s: %s", new.edge_id, exc)
            failures.append(type(exc).__name__)
            return 0

    counts = await asyncio.gather(*[_process(new) for new in states])
    await _mark_checked()
    return sum(counts)
