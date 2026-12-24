"""
Reviews: a person decides what the memory may believe.

A proposal is a statement waiting for that decision. It is stored apart from the
knowledge, so nothing that reads the memory can return it by accident. There are
two ways one comes about:

* The knowledge base reviews new statements (see ``core/review_mode``), and
  someone it applies to wants to write. No model has seen the text yet.
* A new statement contradicts an older one (a ``dispute``), and its author may
  not retire that one, or it is not certain that both can't be true.

A dispute that SpAIder settled itself is kept as well, with the status
``automatic``, so that a person can take it back.

Approving runs the normal ingest in the name of whoever proposed it, with the
rights of whoever approved it. Everything it changed is recorded, so approving
can be undone (see ``changes``).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import unicodedata
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional, Sequence

from fastapi import HTTPException, status

from app.config import settings
from app.core.authorship import Author
from app.core.authz import Action, Principal, accessible_kbs, authorize, can
from app.core.hashing import hash_embed
from app.core.jobs import spawn
from app.core.kv import bump_cache_generation
from app.core.review_mode import ReviewMode, get_review_mode
from app.core.secret_guard import refuse_secrets_in
from app.models.schemas import GraphPayload
from app.services.audit_store import AuditStore
from app.services.changes import undo
from app.services.episode_store import EpisodeInput, EpisodeStore, Location
from app.services.identity_service import IdentityService
from app.services.provenance import origins
from app.services.recall_service import RecallQuery, RecallService
from app.services.retirement import ERASE_PROPOSAL, REMOVED, fact_label, reopen_summaries, repeats, without
from app.services.still_true import CHECK
from app.services.supersession import MARK_DISPUTED, edge_text, retire, whole_sentences
from app.services.wording import conflicts

logger = logging.getLogger(__name__)

TEXT, GRAPH, EPISODES, DISPUTE = "text", "graph", "episodes", "dispute"
OPEN, APPLYING, ACCEPTED, REJECTED, REVERTED, KEPT_BOTH, OUTDATED, AUTOMATIC = (
    "open", "applying", "accepted", "rejected", "reverted", "kept_both", "outdated", "automatic"
)
STATUSES = (OPEN, APPLYING, ACCEPTED, REJECTED, REVERTED, KEPT_BOTH, OUTDATED, AUTOMATIC)
# What a list can be asked for besides a single status.
GROUPS = {OPEN: (OPEN, APPLYING), "decided": (ACCEPTED, REJECTED, REVERTED, KEPT_BOTH, OUTDATED), "all": STATUSES}

_UNDOABLE = (ACCEPTED,)
_UNDOABLE_DISPUTE = (ACCEPTED, REJECTED, KEPT_BOTH, AUTOMATIC)

MAX_CONTENT_CHARS = 5_000_000
MAX_OPEN_PER_AUTHOR = 500
MAX_STATEMENT_CHARS = 20_000
# An approval interrupted by a restart can be made again after this long.
_CLAIM_EXPIRES = timedelta(minutes=10)
_CLAIM_RENEWED_EVERY = 60.0
_RELATED = 5
_RELATED_MIN_SCORE = 0.3
_RELATED_MAX_SENTENCES = 12
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD = re.compile(r"\w+", re.UNICODE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sentences(text: str) -> list[str]:
    parts = (part.strip(" \t-*•") for part in _SENTENCE.split(text.replace(REMOVED, "\n")))
    return [part for part in parts if len(_WORD.findall(part)) >= 3]


def statement_ref(text: str) -> str:
    """A short name for a sentence, the same whatever its case, spacing or punctuation."""
    return hashlib.sha256(" ".join(_WORD.findall(text.lower())).encode()).hexdigest()[:6]


def _each_once(texts: Iterable[str]) -> list[str]:
    """A sentence that was written several times is one statement to whoever decides."""
    found: dict[str, str] = {}
    for text in texts:
        found.setdefault(statement_ref(text), text)
    return list(found.values())


async def _rows(driver, cypher: str, **params) -> list[dict]:
    async with driver.session() as session:
        return await (await session.run(cypher, **params)).data()


# ── Showing a proposal ────────────────────────────────────────────────────


def visible(text: str) -> str:
    """Spell out characters a reviewer could not see but a model would read."""
    return "".join(
        f"<U+{ord(char):04X}>"
        if char not in "\n\t" and unicodedata.category(char) in ("Cc", "Cf", "Co", "Cn", "Zl", "Zp") else char
        for char in text
    )


def _details(properties: Optional[dict], *shown: str) -> str:
    empty = (None, "", [], {})
    rest = {key: value for key, value in (properties or {}).items() if key not in shown and value not in empty}
    return f" {json.dumps(rest, ensure_ascii=False, default=str)}" if rest else ""


def _show_graph(content: dict, known: dict[str, str]) -> list[str]:
    """Everything a graph would store, not only its quotes: a quote may differ from the relation it labels.

    ``known`` holds the labels of nodes that exist already. The names an edge
    claims for its own ends are not stored, so they are not shown either.
    """
    labels = {**known, **{node["id"]: node["label"] for node in content.get("nodes", [])}}
    lines = []
    for edge in content.get("edges", []):
        extra = _details(edge.get("properties"), "source_text", "source")
        quote = (edge.get("properties") or {}).get("source_text")
        if edge["relation"] == "MENTIONS" and not (quote or extra):
            continue
        ends = [labels.get(edge[end], edge[end]) for end in ("source_id", "target_id")]
        lines.append(f"{ends[0]} {edge['relation']} {ends[1]}" + (f": {quote}" if quote else "") + extra)
    for node in content.get("nodes", []):
        properties = node.get("properties") or {}
        text = node.get("description") or properties.get("description")
        head = "" if node.get("type") == "FACT" and node["label"] == fact_label(text or "") else (
            f"{node['label']} ({node.get('type', 'OTHER')})"
        )
        lines.append(": ".join(part for part in (head, text) if part) + _details(properties, "description", "source"))
    return lines


def shown(kind: str, content: dict, known: Optional[dict[str, str]] = None) -> list[str]:
    """What a reviewer is asked to approve. Nothing that would be stored is left out."""
    if kind in (TEXT, CHECK):
        lines = [content["text"]] if content.get("text") else []
    elif kind == GRAPH:
        lines = _show_graph(content, known or {})
    else:
        lines = [item["content"] + _details(item.get("metadata")) for item in content.get("episodes", [])]
    return [visible(line) for line in lines]


def _wording(kind: str, content: dict) -> str:
    """The proposal's own sentences, for finding similar ones."""
    if kind in (TEXT, CHECK):
        return content.get("text") or ""
    if kind == EPISODES:
        return "\n".join(item["content"] for item in content.get("episodes", []))
    nodes = [node.get("description") or "" for node in content.get("nodes", []) if node.get("type") == "FACT"]
    return "\n".join([*nodes, *((edge.get("properties") or {}).get("source_text") or "" for edge in content["edges"])])


# ── Proposing ─────────────────────────────────────────────────────────────


class Draft:
    def __init__(self, kind: str, content: dict, source: Optional[str] = None, clearance: int = 1) -> None:
        self.kind = kind
        self.content = content
        self.source = source
        self.clearance = clearance


def text_draft(text: str, source: Optional[str]) -> Draft:
    return Draft(TEXT, {"text": text}, source)


def graph_draft(payload: GraphPayload, source: Optional[str] = None) -> Draft:
    return Draft(GRAPH, payload.model_dump(mode="json", exclude_none=True), source)


def episodes_draft(episodes: list[EpisodeInput]) -> Draft:
    rows = []
    for item in episodes:
        rows.append({
            "content": item.content, "kind": item.kind, "idempotency_key": item.idempotency_key,
            "session_id": item.session_id, "source": item.source, "metadata": item.metadata,
            "occurred_at": item.occurred_at.isoformat() if item.occurred_at else None,
            "location": vars(item.location) if item.location else None, "clearance_level": item.clearance_level,
        })
    return Draft(EPISODES, {"episodes": rows}, episodes[0].source, max(item.clearance_level for item in episodes))


_CREATE = """
MERGE (p:Proposal {id: $id})
ON CREATE SET p += $fields
"""


async def _audit(driver, proposal: dict, event: str, actor_id: Optional[str], **extra) -> None:
    # Ids only: the audit log is read by people who may not read the knowledge.
    await AuditStore(driver).record_event(
        workflow_id=f"review:{proposal['id']}",
        agent_id=proposal["agent_id"],
        event_type=event,
        payload={"actor_id": actor_id, "proposal_id": proposal["id"], **extra},
    )


async def related_statements(driver, proposal: dict, clearance: int) -> list[dict]:
    """Current sentences about the same thing, most similar first. No model is involved.

    Similar wording, not meaning: this helps a reviewer spot what a statement
    would contradict, and an empty list does not mean there is nothing. ``conflicts`` says
    that both can hardly be true, going by the wording.
    """
    recall = RecallService(driver)
    found: dict[str, dict] = {}
    wording = _wording(proposal["kind"], json.loads(proposal["content"]))
    for sentence in _sentences(wording)[:_RELATED_MAX_SENTENCES]:
        vector = hash_embed(sentence)
        hits = await recall.recall(
            RecallQuery(
                proposal["agent_id"], text=sentence, limit=20, clearance=clearance, min_relevance=0,
                meaning=False,
            )
        )
        for hit in hits:
            stated = hit["type"] == "episode" and hit["kind"] != "compaction"
            if not (stated or hit.get("kind") == "FACT"):
                continue
            for candidate in _sentences(hit["text"] or ""):
                score = sum(a * b for a, b in zip(vector, hash_embed(candidate)))
                ref = statement_ref(candidate)
                if score >= _RELATED_MIN_SCORE and score > found.get(ref, {}).get("score", 0):
                    found[ref] = {
                        "id": hit["id"], "conflicts": conflicts(sentence, candidate),
                        "ref": ref, "text": visible(candidate), "wording": candidate, "score": round(score, 3),
                        "source": hit.get("source"), "same": ref == statement_ref(sentence),
                    }
    return sorted(found.values(), key=lambda item: (item["conflicts"], item["score"]), reverse=True)[:_RELATED]


async def _note_conflicts(driver, proposal: dict) -> None:
    """Mark a proposal that says something else than a current fact, so that the list can show it. No model."""
    try:
        author = json.loads(proposal["author"])
        related = await related_statements(driver, proposal, int(author.get("clearance") or 1))
        if conflicts := sum(item["conflicts"] for item in related):
            await _rows(driver, "MATCH (p:Proposal {id: $id}) SET p.conflicts = $n", id=proposal["id"], n=conflicts)
    except Exception as exc:  # noqa: BLE001 — opening it compares again
        logger.warning("Proposal %s was not compared: %s", proposal["id"], type(exc).__name__)


def _digest(draft: Draft) -> str:
    content = json.dumps(draft.content, default=str)
    return hashlib.sha256(f"{draft.kind}\0{content}".encode()).hexdigest()


async def propose_each(driver, agent_id: str, author: Author, drafts: list[Draft]) -> list[dict]:
    """Like ``propose``, but one that is refused does not stop the others, and nothing is asked a second time."""
    before = await _rows(
        driver,
        """
        MATCH (p:Proposal {agent_id: $kb, created_by: $by}) WHERE p.digest IN $digests
        RETURN p.id AS id, p.digest AS digest
        """,
        kb=agent_id, by=author.id, digests=[_digest(draft) for draft in drafts],
    )
    known = {row["digest"]: row["id"] for row in before}
    answers = []
    for draft in drafts:
        digest = _digest(draft)
        if digest in known:
            answers.append({"status": "known", "id": known[digest]})
            continue
        if len(draft.content.get("text", "")) > MAX_STATEMENT_CHARS:
            reason = f"Longer than {MAX_STATEMENT_CHARS} characters. Split it up."
            answers.append({"status": "refused", "reason": reason})
            continue
        try:
            [held] = await propose(driver, agent_id, author, [draft])
        except HTTPException as exc:
            answers.append({"status": "refused", "reason": str(exc.detail)})
            continue
        known[digest] = held["id"]
        answers.append({"status": "waiting", "id": held["id"]})
    return answers


async def propose(driver, agent_id: str, author: Author, drafts: list[Draft]) -> list[dict]:
    """Hold these for review. The same text from the same author is held once."""
    waiting = await _rows(
        driver,
        "MATCH (p:Proposal {agent_id: $kb, status: 'open', created_by: $by}) RETURN p.id AS id, p.digest AS digest",
        kb=agent_id, by=author.id,
    )
    known = {row["digest"]: row["id"] for row in waiting}
    held = []
    for draft in drafts:
        content = json.dumps(draft.content, default=str)
        refuse_secrets_in([draft.content, draft.source])
        if len(content) > MAX_CONTENT_CHARS:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Too large to review. Split it up.")
        digest = _digest(draft)
        if digest in known:
            held.append({"id": known[digest], "duplicate": True})
            continue
        if len(known) >= MAX_OPEN_PER_AUTHOR:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"{MAX_OPEN_PER_AUTHOR} of your proposals are already waiting for review. Decide some first.",
            )
        fields = {
            "agent_id": agent_id, "kind": draft.kind, "status": OPEN, "content": content, "digest": digest,
            "source": draft.source, "clearance": draft.clearance, "created_by": author.id, "created_at": _now(),
            "author": json.dumps(author.as_dict()),
        }
        proposal_id = uuid.uuid4().hex[:10]
        await _rows(driver, _CREATE, id=proposal_id, fields=fields)
        await _audit(driver, {"id": proposal_id, "agent_id": agent_id}, "review_opened", author.id)
        spawn(_note_conflicts(driver, {**fields, "id": proposal_id}), name=f"conflicts-{proposal_id}")
        known[digest] = proposal_id
        held.append({"id": proposal_id, "duplicate": False})
    return held


def _dispute_fields(
    agent_id: str, new_id: str, edge_ids: list[str], author: Optional[Author], clearance: int, *parts: str
) -> dict:
    return {
        "agent_id": agent_id, "kind": DISPUTE, "content": "{}", "clearance": clearance, "created_at": _now(),
        "digest": hashlib.sha256("\0".join((agent_id, new_id, *parts)).encode()).hexdigest(),
        "created_by": author.id if author else None, "author": json.dumps(author.as_dict() if author else {}),
        "new_edge_id": new_id, "old_edge_ids": edge_ids,
    }


async def open_dispute(
    driver, agent_id: str, new_id: str, edge_ids: list[str], author: Optional[Author], clearance: int,
    *, unsure: bool = False, said: str = "", also_new: Sequence[str] = (),
) -> str:
    """One review per contradicting statement, even if it is checked again. Returns the relation that stands for it.

    ``unsure`` if the author had every right to replace the old one, and only the
    contradiction itself is in question. ``said`` is the same for the same sentence: if its author writes it once
    more, that joins the open question. ``also_new`` are other relations that say it.
    """
    fields = _dispute_fields(agent_id, new_id, edge_ids, author, clearance)
    if said:
        joined = await _rows(
            driver,
            """
            MATCH (p:Proposal {agent_id: $kb, kind: 'dispute', status: 'open', said: $said})
            WHERE coalesce(p.created_by, '') = $author AND p.id <> $id
            WITH p ORDER BY p.created_at LIMIT 1
            SET p.also_new = coalesce(p.also_new, []) + [x IN $new WHERE NOT x IN coalesce(p.also_new, [])],
                p.old_edge_ids = p.old_edge_ids + [x IN $old WHERE NOT x IN p.old_edge_ids],
                p.clearance = CASE WHEN p.clearance < $clearance THEN $clearance ELSE p.clearance END,
                p.unsure = coalesce(p.unsure, false) AND $unsure
            RETURN p.new_edge_id AS new_id
            """,
            kb=agent_id, said=said, author=fields["created_by"] or "", id=fields["digest"][:10],
            new=[new_id, *also_new], old=edge_ids, clearance=clearance, unsure=unsure,
        )
        if joined:
            return joined[0]["new_id"]
    fields |= {"status": OPEN, "unsure": unsure, "said": said, "also_new": list(also_new)}
    await _rows(driver, _CREATE, id=fields["digest"][:10], fields=fields)
    return new_id


async def record_replacement(
    driver, agent_id: str, new_id: str, new_text: str, retired: list[dict], author: Optional[Author], *key: str
) -> str:
    """Keep what is about to be replaced without asking anyone. Returns the id that undoes it.

    There is one record per new statement, or per ``key`` where that is too coarse.
    """
    fields = _dispute_fields(
        agent_id, new_id, [item["edge_id"] for item in retired], author,
        max(int(item["clearance"]) for item in retired), AUTOMATIC, *key,
    )
    fields |= {
        "status": AUTOMATIC, "decided_at": _now(), "unsure": True,
        "result": json.dumps({"replaced": [item["text"] for item in retired], "by": [new_text]}),
    }
    await _rows(driver, _CREATE, id=fields["digest"][:10], fields=fields)
    return fields["digest"][:10]


# What stands for a statement: a relation, or the FACT if no relation was found in it.
_EDGES = """
CALL {
UNWIND $ids AS edge_id
MATCH (a:SpaiderNode {agent_id: $kb})-[r:RELATION {id: edge_id, agent_id: $kb}]->(b:SpaiderNode)
WHERE $retired OR NOT coalesce(r.superseded, false)
  AND NOT (r.relation = 'MENTIONS' AND coalesce(a.superseded, false))
RETURN r.id AS edge_id, a.label AS subj, b.label AS obj, coalesce(r.relation, 'RELATED') AS rel,
       // Until 0.6 one of its MENTIONS stood for a fact without a relation.
       CASE WHEN r.relation = 'MENTIONS' THEN a.description END AS fact,
       coalesce(r.properties, '{}') AS props, coalesce(r.episode_ids, []) AS episode_ids,
       coalesce(r.recorded_at, r.created_at) AS recorded_at, r.author_id AS written_by
UNION
MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'})
WHERE f.id IN $ids AND ($retired OR NOT coalesce(f.superseded, false))
RETURN f.id AS edge_id, '' AS subj, '' AS obj, 'FACT' AS rel, f.description AS fact, '{}' AS props,
       CASE WHEN f.episode_id IS NULL THEN [] ELSE [f.episode_id] END AS episode_ids,
       f.created_at AS recorded_at, f.author_id AS written_by
}
RETURN edge_id, subj, obj, rel, fact, props, episode_ids, recorded_at, written_by
"""


# A dispute is over once either side is gone.
_STANDS = """(EXISTS {{
    MATCH (a)-[r:RELATION {{id: {ref}}}]->() WHERE NOT coalesce(r.superseded, false)
      AND NOT (r.relation = 'MENTIONS' AND coalesce(a.superseded, false))
}} OR EXISTS {{
    MATCH (f:SpaiderNode {{id: {ref}, agent_id: p.agent_id}}) WHERE NOT coalesce(f.superseded, false)
}})"""
_BOTH_SIDES_STAND = (
    f"{_STANDS.format(ref='p.new_edge_id')} AND any(old IN p.old_edge_ids WHERE {_STANDS.format(ref='old')})"
)


def _may_settle(principal: Principal, proposal: dict, mode: ReviewMode) -> bool:
    """Whether someone who may decide here may decide this one. ``_COUNT`` asks the same of the database."""
    if proposal.get("created_by") != principal.id or principal.is_org_admin or principal.insecure:
        return True
    # Whoever could have replaced the old statement may say what they meant.
    return bool(proposal.get("unsure")) and mode is not ReviewMode.EVERYONE


_COUNT = f"""
MATCH (kb:SystemAgent) WHERE $kbs IS NULL OR kb.agent_id IN $kbs
MATCH (p:Proposal {{agent_id: kb.agent_id}})
WHERE p.status IN ['open', 'applying'] AND p.clearance <= $clearance AND (
    // Cut off by a restart, so someone has to look again.
    p.status = 'applying' AND p.claimed_at < $expired
    OR p.status = 'open' AND ($admin OR p.created_by IS NULL OR p.created_by <> $me
                              OR coalesce(p.unsure, false) AND coalesce(kb.review_mode, 'off') <> 'everyone')
       AND (p.kind <> 'dispute' OR {_BOTH_SIDES_STAND}))
RETURN p.agent_id AS agent_id, count(p) AS waiting ORDER BY agent_id
"""


def _expired() -> str:
    """A claim from before this was given up."""
    return (datetime.now(timezone.utc) - _CLAIM_EXPIRES).isoformat()


def _interrupted(proposal: dict) -> bool:
    """Whether a decision was cut off, so that it can be made again."""
    return proposal["status"] == APPLYING and (proposal.get("claimed_at") or "") < _expired()


def _actions(principal: Principal, proposal: dict, decides: bool, mode: ReviewMode) -> list[str]:
    """What the caller may do with a proposal as it is now, by the name of the route."""
    if not decides:
        return []
    state, dispute, actions = proposal["status"], proposal["kind"] == DISPUTE, []
    cut_off = _interrupted(proposal)
    if _may_settle(principal, proposal, mode):
        if state == OPEN:
            actions += ["accept", "reject"] + (["keep-both"] if dispute else [])
        elif cut_off and not dispute:
            actions.append("accept")
    if cut_off or state in (_UNDOABLE_DISPUTE if dispute else _UNDOABLE):
        actions.append("revert")
    if state not in (OPEN, APPLYING) and not proposal.get("erased"):
        actions.append("erase")
    return actions


def _shorten(view: dict) -> dict:
    """For lists. ``truncated`` says that deciding needs the full proposal."""
    lines = view["statements"]
    short = [line if len(line) <= 300 else f"{line[:300]}…" for line in lines[:3]]
    return {**view, "statements": short, "statement_count": len(lines), "truncated": short != lines}


# ── Decisions ─────────────────────────────────────────────────────────────


class ReviewService:
    def __init__(self, driver, pipeline=None) -> None:
        self._driver = driver
        self._pipeline = pipeline

    # Access

    async def may_decide(self, principal: Principal, agent_id: str) -> bool:
        """Stewards decide. So do editors who are people: an agent's own key must not be enough."""
        if await can(principal, agent_id, Action.MANAGE):
            return True
        return principal.kind == "user" and await can(principal, agent_id, Action.EDIT)

    async def _load(self, principal: Principal, proposal_id: str) -> tuple[dict, bool]:
        rows = await _rows(self._driver, "MATCH (p:Proposal {id: $id}) RETURN properties(p) AS p", id=proposal_id)
        if not rows:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such proposal.")
        proposal = rows[0]["p"]
        await authorize(principal, proposal["agent_id"], Action.READ)
        decides = await self.may_decide(principal, proposal["agent_id"])
        # Unreviewed text is shown to those who judge it, and to its author.
        own = proposal.get("created_by") == principal.id
        if not (decides or own) or proposal["clearance"] > principal.clearance_level:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Not permitted on this knowledge base.")
        return proposal, decides

    async def _load_to_decide(self, principal: Principal, proposal_id: str) -> dict:
        proposal, decides = await self._load(principal, proposal_id)
        if not decides:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only a person with edit rights can decide this.")
        if not _may_settle(principal, proposal, await get_review_mode(self._driver, proposal["agent_id"])):
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="A proposal needs a second person to decide it.")
        return proposal

    # Reading

    async def list_for(
        self, principal: Principal, agent_id: str, *, wanted: str = OPEN, limit: int = 100, before: Optional[str] = None
    ) -> dict:
        """One page, newest first. ``before`` is the id of the last entry of the page above."""
        await authorize(principal, agent_id, Action.READ)
        decides = await self.may_decide(principal, agent_id)
        await self._close_settled_disputes(agent_id)
        rows = await _rows(
            self._driver,
            """
            OPTIONAL MATCH (last:Proposal {id: $before, agent_id: $kb})
            WITH last WHERE $before IS NULL OR last IS NOT NULL
            MATCH (p:Proposal {agent_id: $kb})
            WHERE p.status IN $statuses AND p.clearance <= $clearance AND ($all OR p.created_by = $me)
              AND (last IS NULL OR p.created_at < last.created_at OR p.created_at = last.created_at AND p.id < last.id)
            RETURN properties(p) AS p ORDER BY p.created_at DESC, p.id DESC LIMIT $limit
            """,
            kb=agent_id, statuses=list(GROUPS.get(wanted, (wanted,))), clearance=principal.clearance_level,
            me=principal.id, limit=limit + 1, all=decides, before=before,
        )
        proposals = [row["p"] for row in rows[:limit]]
        names = await self._names([item.get(key) for item in proposals for key in ("created_by", "decided_by")])
        mode = await get_review_mode(self._driver, agent_id)
        return {
            "may_decide": decides,
            "reviews": [
                {**_shorten(await self._view(item, names)), "actions": _actions(principal, item, decides, mode)}
                for item in proposals
            ],
            "more": len(rows) > limit,
        }

    async def count_waiting(self, principal: Principal) -> list[dict]:
        """How many proposals wait for the caller, by knowledge base. Those of others only, where that is the rule."""
        kbs = await accessible_kbs(principal, Action.MANAGE)
        if kbs is not None and principal.kind == "user":
            kbs = list({*kbs, *(await accessible_kbs(principal, Action.EDIT) or [])})
        return await _rows(
            self._driver, _COUNT, kbs=kbs, clearance=principal.clearance_level, me=principal.id,
            admin=principal.is_org_admin or principal.insecure, expired=_expired(),
        )

    async def get(self, principal: Principal, proposal_id: str) -> dict:
        proposal, decides = await self._load(principal, proposal_id)
        if proposal["kind"] == DISPUTE:
            await self._close_settled_disputes(proposal["agent_id"])
            proposal, decides = await self._load(principal, proposal_id)
        view = await self._answer(principal, proposal, decides)
        if decides and proposal["status"] == OPEN and proposal["kind"] != DISPUTE:
            related = await related_statements(self._driver, proposal, principal.clearance_level)
            view["conflicts"] = sum(item["conflicts"] for item in related)
            known = await origins(self._driver, proposal["agent_id"], [item["id"] for item in related])
            related = [{**item, **known.get(item["id"], {})} for item in related]
            view["related"] = [{key: value for key, value in item.items() if key != "wording"} for item in related]
            view["rejected_before"] = await self._rejected_before(proposal)
        return view

    async def own_summary(self, principal: Principal, agent_id: str) -> dict:
        """What became of the caller's own proposals, so that an agent need not ask twice."""
        rows = await _rows(
            self._driver,
            """
            MATCH (p:Proposal {agent_id: $kb, created_by: $me})
            WHERE NOT p.kind IN ['dispute', 'check'] AND p.clearance <= $clearance
            RETURN p.status AS status, count(p) AS n
            """,
            kb=agent_id, me=principal.id, clearance=principal.clearance_level,
        )
        rejected = await _rows(
            self._driver,
            """
            MATCH (p:Proposal {agent_id: $kb, created_by: $me, status: 'rejected'})
            WHERE p.clearance <= $clearance AND NOT coalesce(p.erased, false)
            RETURN p.kind AS kind, p.content AS content, p.reason AS reason ORDER BY p.decided_at DESC LIMIT 5
            """,
            kb=agent_id, me=principal.id, clearance=principal.clearance_level,
        )
        return {
            "counts": {row["status"]: row["n"] for row in rows},
            "rejected": [
                {"text": " ".join(shown(kind, json.loads(content)))[:200], "reason": reason}
                for kind, content, reason in ((row["kind"], row["content"], row["reason"]) for row in rejected)
            ],
        }

    async def _names(self, ids: list[Optional[str]]) -> dict[str, str]:
        return await IdentityService(self._driver).names(ids)

    async def _answer(self, principal: Principal, proposal: dict, decides: bool = True) -> dict:
        """A single proposal, as the caller may see and use it."""
        view = await self._view(proposal, await self._names([proposal.get("created_by"), proposal.get("decided_by")]))
        mode = await get_review_mode(self._driver, proposal["agent_id"])
        view["actions"] = _actions(principal, proposal, decides, mode)
        if decides and proposal["kind"] == DISPUTE:
            view["against_written"] = await self._written(proposal, view["against"])
        return view

    async def _written(self, proposal: dict, texts: list[str]) -> list[dict]:
        """Who wrote the older statements, and when, in the order of ``texts``. Unknown for those from before 0.6."""
        rows = {visible(row["text"]): row for row in await self._statements(proposal, retired=True)}
        names = await self._names([row["written_by"] for row in rows.values()])
        found = [rows.get(text, {}) for text in texts]
        return [
            {"by": (by := row.get("written_by")), "by_name": names.get(by or ""), "at": row.get("recorded_at")}
            for row in found
        ]

    async def _view(self, proposal: dict, names: dict[str, str]) -> dict:
        view = {
            key: proposal.get(key)
            for key in ("id", "agent_id", "kind", "status", "source", "clearance", "conflicts", "created_by",
                        "created_at", "decided_by", "decided_at", "via", "reason", "error")
        }
        view["created_by_name"] = names.get(proposal.get("created_by") or "")
        view["decided_by_name"] = names.get(proposal.get("decided_by") or "")
        view["erased"] = bool(proposal.get("erased"))
        view["result"] = json.loads(proposal["result"]) if proposal.get("result") else None
        if proposal["kind"] == DISPUTE:
            new, old = await self._disputed(proposal)
            result = view["result"] or {}
            view["statements"] = [visible(text) for text in _each_once(item["text"] for item in new)]
            view["against"] = [visible(text) for text in _each_once(item["text"] for item in old)]
            # Whoever lost is not current any more, and later the winner may not be either.
            if proposal["status"] == AUTOMATIC:
                view["statements"] = [visible(text) for text in _each_once(result.get("by", []))]
            if proposal["status"] in (AUTOMATIC, ACCEPTED):
                view["against"] = [visible(text) for text in _each_once(result.get("replaced", []))]
            elif proposal["status"] == REJECTED:
                view["statements"] = [visible(text) for text in _each_once(result.get("replaced", []))]
        else:
            content = json.loads(proposal["content"])
            known = await self._known_labels(proposal["agent_id"], content)
            view["statements"] = shown(proposal["kind"], content, known)
        return view

    async def _known_labels(self, agent_id: str, content: dict) -> dict[str, str]:
        ends = {edge[end] for edge in content.get("edges", []) for end in ("source_id", "target_id")}
        ends -= {node["id"] for node in content.get("nodes", [])}
        if not ends:
            return {}
        rows = await _rows(
            self._driver,
            "MATCH (n:SpaiderNode {agent_id: $kb}) WHERE n.id IN $ids RETURN n.id AS id, n.label AS label",
            kb=agent_id, ids=list(ends),
        )
        return {row["id"]: row["label"] for row in rows if row["label"]}

    async def _rejected_before(self, proposal: dict) -> int:
        rows = await _rows(
            self._driver,
            "MATCH (p:Proposal {agent_id: $kb, digest: $digest, status: 'rejected'}) RETURN count(p) AS n",
            kb=proposal["agent_id"], digest=proposal["digest"],
        )
        return rows[0]["n"]

    # Disputes

    async def _disputed(self, proposal: dict) -> tuple[list[dict], list[dict]]:
        """The new statement and those it contradicts, as far as they are still current."""

        new = [proposal["new_edge_id"], *(proposal.get("also_new") or [])]
        return await self._statements(proposal, new), await self._statements(proposal)

    async def _statements(
        self, proposal: dict, ids: Optional[list[str]] = None, *, retired: bool = False
    ) -> list[dict]:
        """The statements behind these relations, by default the older ones of a dispute."""
        rows = await _rows(
            self._driver, _EDGES, kb=proposal["agent_id"], ids=ids or list(proposal["old_edge_ids"]), retired=retired
        )
        # As it was written, not as a model quoted it.
        sentences = await whole_sentences(self._driver, proposal["agent_id"], [row["edge_id"] for row in rows])
        for row in rows:
            sentence = sentences.get(row["edge_id"])
            row["text"] = row["fact"] or (
                sentence.text if sentence else edge_text(row["props"], row["subj"], row["obj"], row["rel"])
            )
        return rows

    async def _close_settled_disputes(self, agent_id: str) -> None:
        """Nothing is left to decide once either side is gone."""
        await _rows(
            self._driver,
            f"""
            MATCH (p:Proposal {{agent_id: $kb, kind: 'dispute', status: 'open'}}) WHERE NOT ({_BOTH_SIDES_STAND})
            SET p.status = 'outdated', p.decided_at = $now
            """,
            kb=agent_id, now=_now(),
        )

    # State changes

    async def _move(self, proposal: dict, expected: tuple[str, ...], fields: dict) -> dict:
        """Change the status if it still is what the caller saw.

        Reads take no lock, so write first: two people deciding at once cannot
        both succeed.
        """
        rows = await _rows(
            self._driver,
            """
            MATCH (p:Proposal {id: $id})
            SET p.deciding = true REMOVE p.deciding
            WITH p WHERE p.status IN $expected OR ($claim AND p.status = 'applying' AND p.claimed_at < $stale)
            SET p += $fields
            RETURN properties(p) AS p
            """,
            id=proposal["id"], expected=list(expected), fields=fields, claim=fields.get("status") == APPLYING,
            stale=_expired(),
        )
        if not rows:
            current = await _rows(self._driver, "MATCH (p:Proposal {id: $id}) RETURN p.status AS s", id=proposal["id"])
            state = current[0]["s"].replace("_", " ") if current else "gone"
            raise HTTPException(status.HTTP_409_CONFLICT, detail=f"This proposal is already {state}.")
        return rows[0]["p"]

    async def _claim(self, proposal: dict, expected: str) -> None:
        """Hold the proposal while its changes are made. Clears what an interrupted attempt left behind."""
        await self._move(proposal, (expected,), {"status": APPLYING, "claimed_at": _now(), "error": None})
        if proposal["status"] == APPLYING:
            await undo(self._driver, proposal["agent_id"], decision=proposal["id"])

    @asynccontextmanager
    async def _holding(self, proposal: dict):
        """Renew the claim while a slow model is at work, or a second person could decide in the meantime."""
        async def renew() -> None:
            while True:
                await asyncio.sleep(_CLAIM_RENEWED_EVERY)
                try:
                    await _rows(
                        self._driver, "MATCH (p:Proposal {id: $id, status: 'applying'}) SET p.claimed_at = $now",
                        id=proposal["id"], now=_now(),
                    )
                except Exception as exc:  # noqa: BLE001 — there are nine more attempts before it expires
                    logger.warning("Claim on proposal %s not renewed: %s", proposal["id"], type(exc).__name__)

        task = asyncio.create_task(renew())
        try:
            yield
        finally:
            task.cancel()

    @staticmethod
    def _decision(principal: Principal, new_status: str, via: Optional[str], reason: Optional[str] = None) -> dict:
        return {
            "status": new_status, "decided_by": principal.id, "decided_at": _now(), "via": via, "reason": reason,
            "error": None, "claimed_at": None,
        }

    async def accept(
        self, principal: Principal, proposal_id: str, *, replaces: Optional[list[str]] = None,
        via: Optional[str] = None, wait: bool = True,
    ) -> dict:
        """Write the proposal. ``replaces`` names statements that are no longer true with it.

        Without ``wait`` the answer comes as soon as nothing stands in the way, and
        the status says when it is done: accepted, or open again with an ``error``.
        """
        proposal = await self._load_to_decide(principal, proposal_id)
        if proposal["kind"] == DISPUTE:
            if replaces:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY, detail="A dispute already names what it replaces."
                )
            return await self._settle(principal, proposal, new_wins=True, via=via)
        outdated = await self._resolve_replaced(principal, proposal, replaces or [])
        await self._claim(proposal, OPEN)
        applying = self._apply(principal, proposal, outdated, via)
        if wait:
            return await applying
        spawn(self._in_background(applying, proposal["id"]), name=f"review-{proposal['id']}")
        return await self._answer(principal, {**proposal, "status": APPLYING, "claimed_at": _now(), "error": None})

    @staticmethod
    async def _in_background(applying, proposal_id: str) -> None:
        try:
            await applying
        except HTTPException as exc:
            # The proposal is open again and says why.
            logger.warning("Proposal %s was not accepted: %s", proposal_id, exc.status_code)

    async def _apply(self, principal: Principal, proposal: dict, outdated: list, via: Optional[str]) -> dict:
        try:
            async with self._holding(proposal):
                written = await self._write(principal, proposal)
                for text, found in outdated:
                    await self._retire_text(principal, proposal, text, found, written)
        except BaseException as exc:
            await undo(self._driver, proposal["agent_id"], decision=proposal["id"])
            # The message may quote the text or a key, so keep only its type.
            await self._move(proposal, (APPLYING,), {"status": OPEN, "claimed_at": None, "error": type(exc).__name__})
            if isinstance(exc, HTTPException) or not isinstance(exc, Exception):
                raise
            logger.exception("Proposal %s could not be written", proposal["id"])
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                detail=f"Nothing was written, and the proposal is still open: {type(exc).__name__}. "
                "Check that the language model is reachable and try again.",
            ) from exc
        contradictions = await _rows(
            self._driver,
            """
            MATCH (p:Proposal {agent_id: $kb, kind: 'dispute', status: 'open'}) WHERE p.new_edge_id IN $edges
            RETURN p.id AS id ORDER BY id
            """,
            kb=proposal["agent_id"], edges=written["edges"],
        )
        result = {
            **written["counts"], "replaced": await self._replaced_texts(proposal, written),
            "disputes": [row["id"] for row in contradictions],
        }
        updated = await self._move(
            proposal, (APPLYING,), {**self._decision(principal, ACCEPTED, via), "result": json.dumps(result)}
        )
        await bump_cache_generation(proposal["agent_id"])
        await _audit(self._driver, proposal, "review_accepted", principal.id, via=via)
        return await self._answer(principal, updated)

    async def reject(
        self, principal: Principal, proposal_id: str, *, reason: Optional[str] = None, via: Optional[str] = None
    ) -> dict:
        proposal = await self._load_to_decide(principal, proposal_id)
        if proposal["kind"] == DISPUTE:
            return await self._settle(principal, proposal, new_wins=False, via=via, reason=reason)
        updated = await self._move(proposal, (OPEN,), self._decision(principal, REJECTED, via, reason))
        await _audit(self._driver, proposal, "review_rejected", principal.id, via=via)
        return await self._answer(principal, updated)

    async def keep_both(self, principal: Principal, proposal_id: str, *, via: Optional[str] = None) -> dict:
        """The two statements do not contradict each other after all."""
        proposal = await self._load_to_decide(principal, proposal_id)
        if proposal["kind"] != DISPUTE:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Only a dispute has two sides to keep.")
        updated = await self._move(proposal, (OPEN,), self._decision(principal, KEPT_BOTH, via))
        await self._mark_disputed(proposal, False)
        await _audit(self._driver, proposal, "review_kept_both", principal.id, via=via)
        return await self._answer(principal, updated)

    async def revert(self, principal: Principal, proposal_id: str, *, via: Optional[str] = None) -> dict:
        """Undo a decision. A dispute is open again afterwards; anything else is closed."""
        proposal, decides = await self._load(principal, proposal_id)
        if not decides:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only a person with edit rights can undo this.")
        dispute = proposal["kind"] == DISPUTE
        if proposal["status"] not in (*(_UNDOABLE_DISPUTE if dispute else _UNDOABLE), APPLYING):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=f"There is nothing to undo: this proposal is {proposal['status'].replace('_', ' ')}.",
            )
        await self._claim(proposal, ACCEPTED if proposal["status"] == APPLYING else proposal["status"])
        try:
            undone = await undo(self._driver, proposal["agent_id"], decision=proposal["id"])
            if dispute:
                await self._mark_disputed(proposal, True)
        except BaseException:
            if proposal["status"] != APPLYING:
                await self._move(proposal, (APPLYING,), {"status": proposal["status"], "claimed_at": None})
            raise
        result = {
            "removed": undone.removed, "restored": undone.statements, "left_as_is": undone.skipped,
            "still_replaced": undone.still_replaced,
        }
        updated = await self._move(
            proposal, (APPLYING,),
            {**self._decision(principal, OPEN if dispute else REVERTED, via), "result": json.dumps(result)},
        )
        await bump_cache_generation(proposal["agent_id"])
        await _audit(self._driver, proposal, "review_reverted", principal.id, via=via)
        return await self._answer(principal, updated)

    async def erase(self, principal: Principal, proposal_id: str) -> None:
        """Delete the text of a decided proposal. That it was decided, and by whom, stays."""
        proposal, decides = await self._load(principal, proposal_id)
        if not decides:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only a person with edit rights can delete this.")
        rows = await _rows(
            self._driver,
            f"""
            MATCH (p:Proposal {{id: $id}}) WHERE NOT p.status IN ['open', 'applying']
            {ERASE_PROPOSAL}
            RETURN p.id AS id
            """,
            id=proposal["id"],
        )
        if not rows:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="Reject this proposal first.")
        await _audit(self._driver, proposal, "review_erased", principal.id)

    # Writing

    async def _write(self, principal: Principal, proposal: dict) -> dict[str, Any]:
        proposed_by = Author.from_dict(json.loads(proposal["author"]))
        # In the proposer's name, on the reviewer's authority.
        author = Author(proposed_by.id, principal.clearance_level, can_edit=True)
        agent_id, content = proposal["agent_id"], json.loads(proposal["content"])
        if proposal["kind"] == EPISODES:
            episodes = [
                EpisodeInput(**{
                    **item,
                    "idempotency_key": item["idempotency_key"] or f"proposal:{proposal['id']}:{position}",
                    "occurred_at": datetime.fromisoformat(item["occurred_at"]) if item["occurred_at"] else None,
                    "location": Location(**item["location"]) if item["location"] else None,
                    "author": author,
                })
                for position, item in enumerate(content["episodes"])
            ]
            rows = await EpisodeStore(self._driver).write_approved(agent_id, episodes, proposal["id"])
            ids = [row["id"] for row in rows]
            counts = {"episodes": sum(row["created"] for row in rows)}
            return {"edges": [], "episodes": ids, "cause": ids[0], "counts": counts}
        if proposal["kind"] == TEXT:
            outcome = await self._pipeline.ingest_text(
                agent_id, content["text"], source=proposal.get("source"), author=author, proposal_id=proposal["id"]
            )
        else:
            payload = GraphPayload.model_validate(content)
            # The reviewer approved the statements, not the ids. Naming the id of an
            # existing fact must not replace it with rights the proposer lacks.
            await self._pipeline.keep_protected(agent_id, payload, proposed_by)
            outcome = await self._pipeline.ingest_payload(
                agent_id, payload, author=author, proposal_id=proposal["id"]
            )
        edges = [edge.id for edge in outcome.payload.edges if edge.relation != "MENTIONS"]
        facts = [node.id for node in outcome.payload.nodes if node.type == "FACT"]
        origin = outcome.payload._origin
        result = outcome.result
        return {
            # Without a relation, the fact stands for the statement in a dispute.
            "edges": [*edges, *facts],
            "episodes": [origin.episode_id] if origin and origin.episode_id else [],
            "cause": (edges or facts or [node.id for node in outcome.payload.nodes] or [proposal["id"]])[0],
            "counts": {
                "nodes_created": result.nodes_created, "nodes_merged": result.nodes_merged,
                "edges_created": result.edges_created, "edges_merged": result.edges_merged,
            },
        }

    # Replacing

    async def _resolve_replaced(
        self, principal: Principal, proposal: dict, replaces: list[str]
    ) -> list[tuple[str, list[dict]]]:
        """The sentences to retire, each a ``ref`` from ``related`` or a quote. Runs before anything is written."""
        if not replaces:
            return []
        by_ref = {item["ref"]: item["wording"]
                  for item in await related_statements(self._driver, proposal, principal.clearance_level)}
        resolved = []
        for item in replaces:
            text = by_ref.get(item.strip().lower(), item.strip())
            if len(_WORD.findall(text)) < 3:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    detail=f"'{item}' is not among the related statements any more. Look at the proposal again.",
                )
            found = await self._stated(proposal["agent_id"], text, principal.clearance_level)
            if found is None:
                raise HTTPException(status.HTTP_409_CONFLICT, detail=f"Nothing current says: {text}")
            resolved.append((text, found))
        return resolved

    async def _stated(self, agent_id: str, text: str, clearance: int) -> Optional[list[dict]]:
        """The edges that say ``text``. ``None`` if neither they nor any stored text do.

        A model may have worded an edge differently, so those that were extracted
        from this sentence alone count as well.
        """
        words = sorted(set(_WORD.findall(text.lower())))
        edges = await _rows(
            self._driver,
            """
            MATCH (a:SpaiderNode {agent_id: $kb})-[r:RELATION {agent_id: $kb}]->(b:SpaiderNode)
            WHERE NOT coalesce(r.superseded, false) AND r.relation <> 'MENTIONS'
              AND coalesce(a.clearance_level, 1) <= $clearance AND coalesce(b.clearance_level, 1) <= $clearance
              AND all(word IN $words WHERE toLower(r.properties) CONTAINS word)
            RETURN r.id AS edge_id, r.properties AS props, coalesce(r.episode_ids, []) AS episode_ids
            """,
            kb=agent_id, clearance=clearance, words=words,
        )
        matching = [row for row in edges if repeats(edge_text(row["props"], "", "", ""), text)]
        stored = await _rows(
            self._driver,
            """
            CALL {
                MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT'})
                WHERE NOT coalesce(f.superseded, false) AND coalesce(f.clearance_level, 1) <= $clearance
                  AND all(word IN $words WHERE toLower(f.description) CONTAINS word)
                RETURN f.description AS text, f.episode_id AS episode_id, f.created_at AS written_at
                UNION
                MATCH (e:Episode {agent_id: $kb})
                WHERE NOT coalesce(e.superseded, false) AND e.clearance_level <= $clearance
                  AND NOT e.kind IN ['query', 'answer', 'compaction']
                  AND all(word IN $words WHERE toLower(e.content) CONTAINS word)
                RETURN e.content AS text, e.id AS episode_id, null AS written_at
            }
            RETURN text, episode_id, written_at
            """,
            kb=agent_id, clearance=clearance, words=words,
        )
        alone = [row for row in stored if without(row["text"], text) == ""]
        if alone:
            known = {row["edge_id"] for row in matching}
            matching += [
                row for row in await _rows(
                    self._driver,
                    """
                    MATCH (a:SpaiderNode {agent_id: $kb})-[r:RELATION {agent_id: $kb}]->(b:SpaiderNode)
                    WHERE NOT coalesce(r.superseded, false) AND r.relation <> 'MENTIONS'
                      AND coalesce(a.clearance_level, 1) <= $clearance AND coalesce(b.clearance_level, 1) <= $clearance
                      AND CASE WHEN r.episode_ids IS NOT NULL THEN all(id IN r.episode_ids WHERE id IN $episodes)
                               // Before 0.6 only the time shows what was written together.
                               ELSE r.author_id IS NULL AND r.created_at IN $written_at END
                    RETURN r.id AS edge_id, r.properties AS props, coalesce(r.episode_ids, []) AS episode_ids
                    """,
                    kb=agent_id, clearance=clearance,
                    episodes=[row["episode_id"] for row in alone if row["episode_id"]],
                    written_at=[row["written_at"] for row in alone if row["written_at"]],
                )
                if row["edge_id"] not in known
            ]
        if matching:
            return matching
        return [] if any(repeats(row["text"], text) for row in stored) else None

    async def _retire_text(
        self, principal: Principal, proposal: dict, text: str, found: list[dict], written: dict
    ) -> None:
        rows = await _rows(
            self._driver,
            "MATCH (e:Episode) WHERE e.id IN $ids RETURN min(coalesce(e.extracted_at, e.recorded_at)) AS at",
            ids=written["episodes"],
        )
        cutoff = rows[0]["at"] or _now()
        common = {"text": text, "new_at": cutoff, "new_episode_ids": written["episodes"]}
        mine = set(written["edges"])
        outdated = [
            {**common, "edge_id": row["edge_id"], "episode_ids": row["episode_ids"]}
            for row in found if row["edge_id"] not in mine
        ] or [{**common, "edge_id": None, "episode_ids": []}]
        await retire(
            self._driver, proposal["agent_id"], written["cause"], outdated,
            Author(principal.id, principal.clearance_level, can_edit=True), decision=proposal["id"],
        )

    async def _replaced_texts(self, proposal: dict, written: dict) -> list[str]:
        rows = await _rows(
            self._driver,
            """
            MATCH (c:MemoryChange {agent_id: $kb, role: 'retire', active: true})
            WHERE c.decision = $id OR c.cause IN $edges
            UNWIND c.statements AS text
            RETURN DISTINCT text
            """,
            kb=proposal["agent_id"], id=proposal["id"], edges=written["edges"],
        )
        return list({statement_ref(row["text"]): row["text"] for row in rows}.values())

    async def _settle(
        self, principal: Principal, proposal: dict, *, new_wins: bool, via: Optional[str], reason: Optional[str] = None
    ) -> dict:
        new, old = await self._disputed(proposal)
        if not (new and old):
            await self._close_settled_disputes(proposal["agent_id"])
            raise HTTPException(status.HTTP_409_CONFLICT, detail="One of the two statements is no longer current.")
        winners, losers = (new, old) if new_wins else (old, new)
        fields = {
            **self._decision(principal, ACCEPTED if new_wins else REJECTED, via, reason),
            "result": json.dumps({"replaced": [item["text"] for item in losers]}),
        }
        updated = await self._move(proposal, (OPEN,), fields)
        try:
            await retire(
                self._driver, proposal["agent_id"], winners[0]["edge_id"],
                [
                    {
                        "edge_id": item["edge_id"], "text": item["text"], "episode_ids": item["episode_ids"],
                        # The later one may only take away what was there before it.
                        "new_at": winners[0]["recorded_at"] if new_wins else _now(),
                        "new_episode_ids": [episode for winner in winners for episode in winner["episode_ids"]],
                    }
                    for item in losers
                ],
                Author(principal.id, principal.clearance_level, can_edit=True), decision=proposal["id"],
            )
            await self._mark_disputed(proposal, False)
        except BaseException:
            await undo(self._driver, proposal["agent_id"], decision=proposal["id"])
            await self._move(proposal, (fields["status"],), {"status": OPEN, "result": None})
            raise
        await bump_cache_generation(proposal["agent_id"])
        await _audit(
            self._driver, proposal, "review_accepted" if new_wins else "review_rejected", principal.id, via=via
        )
        view = await self._answer(principal, updated)
        view["statements"] = [visible(text) for text in _each_once(item["text"] for item in new)]
        view["against"] = [visible(text) for text in _each_once(item["text"] for item in old)]
        view["against_written"] = await self._written(proposal, view["against"])
        return view

    async def _mark_disputed(self, proposal: dict, disputed: bool) -> None:
        for cypher in MARK_DISPUTED:
            await _rows(
                self._driver, cypher, ids=list(proposal["old_edge_ids"]), aid=proposal["agent_id"],
                new_id=proposal["new_edge_id"] if disputed else None,
                author=proposal.get("created_by") if disputed else None,
                now=_now() if disputed else None,
            )


# ── The setting ───────────────────────────────────────────────────────────


async def set_review_mode(driver, agent_id: str, mode: ReviewMode, actor_id: str) -> bool:
    """Turning reviews on also stops serving earlier questions and answers.

    Anyone who may read can ask, and a question is stored word for word. Without
    this, asking "is it true that X?" would put X into the memory unreviewed.

    "Supersede updates" goes with it, unless somebody has chosen for this knowledge base, or it is older than 0.7.
    Returns whether that is on now.
    """
    reviewed = mode is not ReviewMode.OFF
    async with driver.session() as session:
        now = await (
            await session.run(
                """
                MERGE (a:SystemAgent {agent_id: $kb})
                SET a.review_mode = $mode,
                    a.supersede = CASE WHEN a.supersede_with_reviews THEN $reviewed ELSE a.supersede END
                RETURN coalesce(a.supersede, $default) AS supersede
                """,
                kb=agent_id, mode=mode.value, reviewed=reviewed, default=bool(settings.default_supersession),
            )
        ).single()
        changed = await (
            await session.run(
                """
                MATCH (e:Episode {agent_id: $kb}) WHERE e.kind IN ['query', 'answer']
                  AND coalesce(e.unreviewed, false) <> $reviewed
                SET e.unreviewed = $reviewed
                RETURN collect(e.id) AS ids
                """,
                kb=agent_id, reviewed=reviewed,
            )
        ).single()
        if reviewed:
            await reopen_summaries(session, changed["ids"])
    await bump_cache_generation(agent_id)
    await AuditStore(driver).record_event(
        workflow_id=f"review-mode:{agent_id}", agent_id=agent_id, event_type="review_mode_changed",
        payload={"actor_id": actor_id, "mode": mode.value, "supersede": now["supersede"]},
    )
    return now["supersede"]
