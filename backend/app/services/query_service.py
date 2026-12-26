"""
Query Service: fast GraphRAG-first pipeline with Redis caching.

V1 Pipeline (single LLM call):
  1. Check Redis cache → return instantly on hit
  2. Embed question → vector search top-K nodes
  3. Expand each seed node 1 hop for context
  4. Single LLM call: question + graph context → answer
  5. Cache result in Redis (5 min TTL)

V2 Pipeline (Unified Cognitive Graph — Synaptic Plasticity aware):
  Same as V1 but retrieval uses a fused Synaptic Score:

    Synaptic_Score = avg(U) · ( E · exp(−λ · Δt) )

  where U = r.utility_weight (Hebbian reinforcement),
        E = n.energy_level   (LTP baseline),
        Δt = hours since n.last_activation,
        λ  = 0.05 / (1 + 0.1·√retrieval_count)   (consolidation-aware decay).

  • Managed Forgetting    — nodes whose synaptic_score < 0.3 are invisible to RAG
  • Strength Priorisation — facts sorted descending by synaptic_score
  • Annotated context     — [Strength: X.X] tags in LLM prompt for high-score facts

Cypher path still available via query_cypher() for raw/advanced use.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import time
import uuid
from datetime import datetime
from types import SimpleNamespace
from typing import AsyncIterator, Optional

import numpy as np
from fastapi import HTTPException, status

from app.config import settings
from app.core.jobs import spawn
from app.core.kv import generation_key, get_kv
from app.core.temporal import edge_visible, to_utc_iso
from app.lib.litellm_retry import acompletion_with_retry, track_tokens
from app.models.schemas import Edge, GraphPayload, Node, VerifierResult
from app.services import recall_ranker
from app.services.cognitive_engine import CognitiveGraphService
from app.services.embedding_service import EmbeddingService
from app.services.evidence import stream_without_invented_years, without_invented_years, written_by_a_model
from app.services.federation import FederationService, sources_param
from app.services.finetune.service import serving_override
from app.services.graph_service import GraphService
from app.services.learning import node_clearance, parse_citations, record_exchange, strengthen_co_activation
from app.services.provenance import origins
from app.services.recall_service import RecallQuery, RecallService

logger = logging.getLogger(__name__)

# Block writes and procedure calls. A keyword blocklist cannot catch every
# APOC write (procedure names carry no write keyword), which is why callers of
# query_cypher also run inside a Neo4j read transaction — but blocking CALL and
# LOAD CSV here turns the common bypasses into a clear error instead of a
# database exception.
_WRITE_KEYWORDS = re.compile(
    r"\b(CREATE|MERGE|DELETE|SET|REMOVE|DETACH|DROP|FOREACH|CALL|LOAD\s+CSV)\b",
    re.IGNORECASE,
)

_CACHE_TTL = 300              # 5 minutes
NOTHING_STORED = "Nothing stored here is about this."
_WRITTEN_ON = re.compile(r"\(written \d{4}-\d\d-\d\d\)")
_NOTES = 5
_NOTE_CHARS = 600
# Synaptic score below which nodes/edges are invisible in synaptic (v2) modes.
# Configurable via settings.cognitive_forget_threshold; default preserves 0.3.
_V2_FORGET_THRESHOLD = settings.cognitive_forget_threshold
_DEFAULT_TOP_K = 8            # default seed nodes for vector/text search
_MMR_FETCH_N = 40             # candidate pool size fetched from Neo4j for MMR
# Diverse subset returned after MMR filtering. Retrieval depth is the single
# most score-sensitive knob in published memory-system ablations (gains up to
# ~k=30, regression beyond ~50 as noise crowds the context); 15 balances
# recall against the context-token budget.
_MMR_SELECT_K = 15

# ---------------------------------------------------------------------------
# Fort Knox Patch — Phase 1, Proposals 2 + 3 (SWARM_SECURITY_MANIFEST.md §2).
#
# Two feature flags, both default OFF to preserve byte-identical behavior
# with pre-patch main. Operators flip each independently per the manifest's
# Implementation Sequencing table.
#
#   CLEARANCE_DEFAULT_DENY=true  → unlabeled nodes default to clearance 5
#                                  (admin-only). When OFF, the legacy
#                                  default of 1 (public) is preserved.
#                                  Cypher binds the value as a parameter
#                                  ($clearance_default) so the predicate
#                                  stays plan-cacheable across both modes.
#
#   CLEARANCE_FAIL_CLOSED=true   → Redis lookup failures in
#                                  _get_agent_clearance raise HTTP 503
#                                  instead of silently returning the
#                                  default clearance. Closes the
#                                  fail-open path documented in §1.2 of
#                                  the manifest.
# ---------------------------------------------------------------------------
_CLEARANCE_DEFAULT_DENY: bool = (
    os.environ.get("CLEARANCE_DEFAULT_DENY", "false").lower() == "true"
)
_CLEARANCE_FAIL_CLOSED: bool = (
    os.environ.get("CLEARANCE_FAIL_CLOSED", "false").lower() == "true"
)

# Numeric value bound as the $clearance_default Cypher parameter on every
# retrieval. 1 = public (legacy permissive default); 5 = admin-only
# (default-deny posture). The Cypher uses coalesce(n.clearance_level,
# $clearance_default) so the same query plan serves both modes.
_CLEARANCE_DEFAULT_VALUE: int = 5 if _CLEARANCE_DEFAULT_DENY else 1

# B1 — Pillar 5 token-bleed mitigation. Caps the raw `source_text` payload
# that ``_format_context_records`` injects into the LLM prompt when a node
# lacks a `description`. Pre-patch, the full source_text was emitted
# verbatim — for FACT-type nodes carrying entire paragraphs,
# this drove the 20-record swarm context up to ~10K tokens unbounded.
# Default 300 characters → roughly 75-100 tokens per record worst case;
# overridable per deployment via the MAX_SOURCE_TEXT_CHARS env var.
MAX_SOURCE_TEXT_CHARS: int = int(os.environ.get("MAX_SOURCE_TEXT_CHARS", "300"))

# Property keys that are internal bookkeeping (synaptic/ACT-R state, provenance,
# fields already surfaced explicitly) and must NOT be echoed into the LLM
# context. Everything else in a node's `properties` is treated as an
# answer-bearing attribute (e.g. an extracted date, metric, or amount) and is
# surfaced — pre-patch these lived only in `properties` and were invisible to
# the model, so it answered "not available" even when retrieval hit the node.
# Cap on the number of extra scalar properties surfaced per context record —
# enough for the answer-bearing attributes (dates, amounts, rates) without
# letting a property-heavy node flood the prompt (token economics).
_CONTEXT_MAX_EXTRA_PROPS: int = 6

# Questions that expect a short factual span (entity / date / number / phrase)
# rather than an explanation — only these get the concise-answer extraction.
_FACTOID_RE = re.compile(
    r"^\s*(who|whom|whose|when|where|which|what|how (much|many|long|old|fast|big)|"
    r"name the|list the)\b"
)

# Node cap for the synthesis context built from the accumulated subgraph.
# Sized to the hybrid seed budget (up to 2×top_k seeds) plus 1-hop expansion
# survivors: a cap below the seed count silently drops retrieval hits before
# the model ever sees them.
_CONTEXT_MAX_NODES: int = 40

_CONTEXT_SKIP_PROPS: frozenset[str] = frozenset({
    "description", "source_text", "temporal", "aliases", "confidence", "source",
    "energy_level", "retrieval_count", "last_activation", "utility_weight",
    "synaptic_score", "avg_weight", "embedding",
})

# Maximum number of sub-questions emitted by ``_decompose_question``. The
# router-LLM prompt asks for ≤ 5; this cap is the second line of defence
# against runaway output (a buggy LLM emitting 50 sub-questions would
# multiply embedding + vector-search cost proportionally).
_DECOMPOSITION_MAX_SUBQUERIES = 5

# Router prompt for ``_decompose_question``. Splits a multi-entity / multi-
# hop question into focused atomic sub-questions before retrieval. Returns
# the original question unchanged for already-atomic questions so we don't
# pay an LLM call for nothing on the easy cases.
_DECOMPOSITION_PROMPT_TEMPLATE = """\
You are a retrieval planner. Given a user question, write the smallest
list of focused sub-questions (1 to 5) such that answering each from a
knowledge graph independently and combining the results would resolve
the original.

- For an atomic question about one entity or fact, return the original
  question unchanged as a single-element array.
- For comparison questions (\"Is A older than B?\"), emit one
  sub-question per entity.
- For bridge questions (\"What is the [attribute] of the thing
  associated with X?\"), emit a sub-question per hop.

Order from broadest to most specific.

Output ONLY a JSON array of strings: [\"...\", \"...\"]
No preamble, no code fence, no commentary.

Question: {question}
"""


def _context_limit(top_k: Optional[int]) -> int:
    """
    Compute the downstream context LIMIT from a caller-supplied top_k.
    context_limit = ceil(top_k * 2.5) — mirrors the default relationship
    where top_k=8 → LIMIT 20.  When top_k is None the caller should use
    the original hardcoded value so existing behaviour is preserved exactly.
    """
    return math.ceil(top_k * 2.5) if top_k is not None else 20


def _keyword_ft_query(text: str, max_terms: int = 10) -> Optional[str]:
    """Build a Lucene OR-of-prefixes query from a natural-language question.

    Same extraction the swarm-context path uses: words of >= 3 chars, each
    with a trailing * for prefix matching. Returns None when nothing usable
    survives (e.g. an all-stopword question).
    """
    words = [w.lower() for w in re.split(r"\W+", text) if len(w) >= 3][:max_terms]
    return " OR ".join(f"{w}*" for w in words) if words else None


def _rrf_fuse(ranked_lists: list[list["Node"]], k: int = 60) -> list["Node"]:
    """Reciprocal-rank fusion of multiple ranked node lists.

    score(node) = Σ 1 / (k + rank + 1) over every list it appears in, the
    standard hybrid-retrieval combiner: it needs no score normalisation
    between vector similarity and Lucene relevance, and nodes found by BOTH
    retrievers float to the top. k=60 is the literature default.
    """
    scores: dict[str, float] = {}
    by_id: dict[str, "Node"] = {}
    for lst in ranked_lists:
        for rank, node in enumerate(lst):
            scores[node.id] = scores.get(node.id, 0.0) + 1.0 / (k + rank + 1)
            by_id.setdefault(node.id, node)
    return [by_id[nid] for nid in sorted(scores, key=lambda i: scores[i], reverse=True)]


def _synaptic_score_py(utility: float, node: Optional["Node"]) -> float:
    """
    Python-side Synaptic Score for in-memory edge filtering.

    Mirrors the inline Cypher expression used in the V2 Cypher queries:
        score = U · (E · exp(−λ · Δt))
    where λ = 0.05 / (1 + 0.1·√retrieval_count).

    Falls back gracefully when node is None or properties are absent.
    """
    from datetime import datetime, timezone

    props: dict = (node.properties or {}) if node else {}
    energy: float = float(props.get("energy_level", 1.0))
    retrieval_count: float = float(props.get("retrieval_count", 1))

    last_activation = props.get("last_activation")
    delta_t: float = 0.0
    if last_activation:
        try:
            la = datetime.fromisoformat(str(last_activation))
            if la.tzinfo is None:
                la = la.replace(tzinfo=timezone.utc)
            delta_t = (datetime.now(timezone.utc) - la).total_seconds() / 3600.0
        except Exception:
            delta_t = 0.0

    lam = 0.05 / (1.0 + 0.1 * math.sqrt(max(retrieval_count, 1)))
    return utility * (energy * math.exp(-lam * delta_t))


def apply_mmr(
    candidate_nodes: list,
    embeddings: np.ndarray,
    base_scores: np.ndarray,
    k: int = 5,
    lambda_param: float = 0.5,
) -> list:
    """
    Maximal Marginal Relevance (MMR) post-retrieval diversity filter.

    Selects K nodes from a candidate pool that collectively maximise both
    relevance to the query and semantic diversity among the selected set.

    Algorithm
    ---------
    At each step, the unselected candidate with the highest MMR score is
    greedily picked:

        MMR_i = λ · Norm_Utility_i  −  (1−λ) · max_{j∈S} cos(e_i, e_j)

    where S is the already-selected set and cos(·,·) is cosine similarity.

    Parameters
    ----------
    candidate_nodes : list
        Ordered list of node objects / dicts from Neo4j (length N).
    embeddings : np.ndarray, shape (N, D)
        Embedding vectors for each candidate (need not be pre-normalised).
        Rows must align 1-to-1 with candidate_nodes.
    base_scores : np.ndarray, shape (N,)
        Raw retrieval scores (UCB, synaptic score, FTS score, …).
        Scale is arbitrary — Min-Max normalised internally.
    k : int
        Number of diverse nodes to return (clamped to len(candidate_nodes)).
    lambda_param : float
        Trade-off in [0, 1]. 1.0 → pure relevance. 0.0 → max diversity.

    Returns
    -------
    list
        The k most diverse + relevant nodes, in greedy selection order.
    """
    n = len(candidate_nodes)
    if n == 0:
        return []

    k = min(k, n)

    # ── Step 1: Min-Max normalise base_scores to [0, 1] ─────────────────────
    scores = base_scores.astype(np.float64)
    s_min, s_max = float(scores.min()), float(scores.max())
    if s_max - s_min < 1e-10:
        norm_scores = np.ones(n, dtype=np.float64)
    else:
        norm_scores = (scores - s_min) / (s_max - s_min)

    # ── Step 2: Build L2-normalised embedding matrix ─────────────────────────
    emb = embeddings.astype(np.float64)
    norms = np.linalg.norm(emb, axis=1, keepdims=True)
    norms = np.where(norms < 1e-10, 1.0, norms)
    emb_normed = emb / norms                   # (N, D)
    sim_matrix = emb_normed @ emb_normed.T     # (N, N) — full cosine sim

    # ── Step 3: Greedy MMR selection ─────────────────────────────────────────
    selected: list[int] = []
    remaining = set(range(n))

    for _ in range(k):
        if not remaining:
            break

        if not selected:
            # No selected set yet — bootstrap with highest-relevance node.
            best = max(remaining, key=lambda i: norm_scores[i])
        else:
            sel = np.array(selected, dtype=np.intp)
            rem = np.array(sorted(remaining), dtype=np.intp)
            # max similarity of each remaining node to any already-selected node
            max_sim = sim_matrix[np.ix_(rem, sel)].max(axis=1)  # (|rem|,)
            mmr = lambda_param * norm_scores[rem] - (1.0 - lambda_param) * max_sim
            best = rem[int(np.argmax(mmr))]

        selected.append(best)
        remaining.discard(best)

    return [candidate_nodes[i] for i in selected]


# ---------------------------------------------------------------------------
# Diplomat Protocol — Clearance Level constants
# ---------------------------------------------------------------------------
# Nodes without an explicit clearance_level property default to 1 (public).
# An agent with clearance_level N can retrieve all nodes where
# coalesce(n.clearance_level, 1) <= N.
#
#  Level  Role
#  -----  -----------
#    1    Public / Guest     (default for new agents and unlabelled nodes)
#    2    Internal
#    3    Confidential
#    4    Secret
#    5    Admin / Top-Secret
# ---------------------------------------------------------------------------
_DEFAULT_CLEARANCE = 1


# ---------------------------------------------------------------------------
# Response type
# ---------------------------------------------------------------------------

def _notes_of(fitting: Optional[list[dict]]) -> list[dict]:
    """What goes to the model word for word: quick notes, what holds an exact name of the question, and what
    was written next to the best hits. Each statement once."""
    notes: dict[str, dict] = {}
    for hit in fitting or []:
        if hit["type"] == "episode" or "exact" in hit:
            notes.setdefault(hit["text"], hit)
    for hit in fitting or []:
        for item in hit.get("next_to", []):
            of = f'"{hit["text"][:40]}"'
            notes.setdefault(item["text"], {**item, "agent_id": hit["agent_id"], "of": of,
                                            "occurred_at": item["written_at"]})
    return list(notes.values())


class QueryDeadlineExceeded(RuntimeError):
    """The query ran past ``query_deadline_seconds``."""


class QueryResult:
    def __init__(
        self,
        question: str,
        answer: str,
        subgraph: GraphPayload,
        cypher: Optional[str] = None,
        raw_records: Optional[list[dict]] = None,
        from_cache: bool = False,
        iterations_used: int = 1,
        re_query_happened: bool = False,
        confidence_score: float = 1.0,
        verifier_feedback: Optional[list[str]] = None,
        direct_answer: Optional[str] = None,
        token_usage: Optional[dict[str, int]] = None,
        query_id: Optional[str] = None,
        citations: Optional[list[dict]] = None,
        complete: Optional[bool] = None,
        notes: Optional[list[dict]] = None,
    ) -> None:
        # Quick notes among the evidence. They are not nodes, so they are not in the subgraph.
        self.notes = notes or []
        # Whether the search found everything that was asked. None if it was not judged.
        self.complete = complete
        self.query_id = query_id
        self.citations = citations or []
        self.question = question
        self.answer = answer
        self.subgraph = subgraph
        self.cypher = cypher
        self.raw_records = raw_records or []
        self.from_cache = from_cache
        self.iterations_used = iterations_used
        self.re_query_happened = re_query_happened
        self.confidence_score = confidence_score
        self.verifier_feedback = verifier_feedback
        self.direct_answer = direct_answer
        # Backend LLM token spend for this query (counts only, no text):
        # {"prompt_tokens": int, "completion_tokens": int}. None on a cache hit
        # (no backend LLM calls were made).
        self.token_usage = token_usage


# ---------------------------------------------------------------------------
# QueryService
# ---------------------------------------------------------------------------

class QueryService:
    def __init__(
        self,
        graph_service: GraphService,
        embedding_service: Optional[EmbeddingService] = None,
    ) -> None:
        self._graph = graph_service
        self._embedding = embedding_service or EmbeddingService()
        self._redis = None
        self._cognitive = CognitiveGraphService(
            driver=graph_service._driver,
            base_decay=settings.cognitive_base_decay,
            consolidation_factor=settings.cognitive_consolidation_factor,
        )

    # ------------------------------------------------------------------
    # Diplomat Protocol — resolve agent clearance level
    # ------------------------------------------------------------------

    def _learn_from_answer(self, agent_id: str, memory_mode: str, result, context_nodes: list) -> None:
        """Keep the exchange so feedback and sleep can use it, in either memory mode.

        ``off`` selects classic retrieval with no automatic reinforcement, so only
        the co-activation signal is skipped there. Explicit feedback still applies.
        """

        async def _record() -> None:
            driver = self._graph._driver
            await record_exchange(
                driver,
                agent_id,
                query_id=result.query_id,
                question=result.question,
                answer=result.answer,
                retrieved=context_nodes,
                cited=result.citations,
            )
            if memory_mode != "off":
                await strengthen_co_activation(driver, agent_id, result.citations)

        spawn(_record(), name=f"learn:{result.query_id}")

    async def _effective_clearance(self, agent_id: str, caller: Optional[int]) -> int:
        """What this query may read: the KB's level, capped by the caller's own."""
        kb_level = await self._get_agent_clearance(agent_id)
        return kb_level if caller is None else min(kb_level, caller)

    async def _get_agent_clearance(self, agent_id: str) -> int:
        """Clearance of the KB, read from its SystemAgent node.

        When ``CLEARANCE_FAIL_CLOSED`` is set, a failed or empty lookup raises
        503 instead of degrading to public-tier access.
        """
        try:
            async with self._graph._driver.session() as session:
                result = await session.run(
                    "MATCH (a:SystemAgent {agent_id: $id}) RETURN a.clearance_level AS level",
                    id=agent_id,
                )
                record = await result.single()
            if record is not None:
                level = record["level"]
                return int(level) if level is not None else _DEFAULT_CLEARANCE
            reason = "agent record not found"
        except Exception as exc:  # noqa: BLE001
            reason = f"lookup failed: {type(exc).__name__}"
        if _CLEARANCE_FAIL_CLOSED:
            logger.error("_get_agent_clearance: %s | agent=%s | raising 503", reason, agent_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Service Unavailable: clearance could not be resolved ({reason}).",
            )
        logger.warning("_get_agent_clearance: %s | agent=%s", reason, agent_id)
        return _DEFAULT_CLEARANCE

    async def get_agent_interaction_memory(self, agent_id: str) -> bool:
        """The KB's interaction_memory flag. False on any error."""
        try:
            async with self._graph._driver.session() as session:
                result = await session.run(
                    "MATCH (a:SystemAgent {agent_id: $id}) RETURN a.interaction_memory AS flag",
                    id=agent_id,
                )
                record = await result.single()
            return bool(record["flag"]) if record else False
        except Exception as exc:  # noqa: BLE001
            logger.warning("get_agent_interaction_memory failed for agent=%s: %s", agent_id, exc)
            return False

    # ------------------------------------------------------------------
    # Redis cache (lazy init)
    # ------------------------------------------------------------------

    async def _get_redis(self):
        if self._redis is None:
            try:
                self._redis = get_kv()
                await self._redis.ping()
            except Exception as exc:
                logger.warning("Redis unavailable for query cache: %s", exc)
                self._redis = False
        return self._redis if self._redis else None

    async def _publish_pheromone(
        self,
        node_ids: list[str],
        agent_id: str = "system",
        labels: Optional[dict[str, str]] = None,
    ) -> None:
        """
        Emit a lightweight pheromone event for the nodes a query just touched.

        Drives the Live Pheromone Stream (SSE → ``swarm_log_channel``): every
        retrieval "lights up" the nodes it boosted so the studio shows genuine
        live activity. Fire-and-forget — a Redis hiccup must never affect the
        query path, so all failures are swallowed. When a ``labels`` map is
        supplied the preview shows human-readable node names (truncated, so a
        long FACT label never dumps its full text) instead of opaque IDs; the
        raw ``node_ids`` ride along in the payload for the canvas to highlight.
        """
        if not node_ids:
            return
        try:
            redis = await self._get_redis()
            if not redis:
                return
            from app.services.redis_service import publish_swarm_log

            def _name(nid: str) -> str:
                label = (labels or {}).get(nid) or nid[:8]
                label = label.strip().replace("\n", " ")
                return label[:24] + "…" if len(label) > 24 else label

            preview = ", ".join(_name(n) for n in node_ids[:5])
            more = f" (+{len(node_ids) - 5} more)" if len(node_ids) > 5 else ""
            await publish_swarm_log(
                redis,
                "pheromone",
                agent_id,
                f"Boosted {len(node_ids)} node(s): {preview}{more}",
                kb_id=agent_id,
                node_ids=node_ids[:25],
                count=len(node_ids),
            )
        except Exception as exc:  # pragma: no cover — diagnostic only
            logger.debug("query_nl | pheromone publish skipped: %s", exc)

    @staticmethod
    def _cache_key(question: str, agent_id: str, clearance: int = 5, generation: int = 0) -> str:
        # An answer built from secret nodes must never reach a lower-clearance
        # caller, and any write to the KB retires its answers.
        material = f"{agent_id}:{clearance}:{generation}:{question.strip().lower()}"
        h = hashlib.sha256(material.encode()).hexdigest()[:16]
        return f"spaider:query:cache:{h}"

    @staticmethod
    async def _generation(redis, agent_id: str) -> int:
        try:
            return int(await redis.get(generation_key(agent_id)) or 0)
        except (TypeError, ValueError):
            return 0

    async def _cache_get(self, question: str, agent_id: str, clearance: int = 5) -> Optional[QueryResult]:
        redis = await self._get_redis()
        if not redis:
            return None
        try:
            generation = await self._generation(redis, agent_id)
            raw = await redis.get(self._cache_key(question, agent_id, clearance, generation))
            if raw:
                d = json.loads(raw)
                return QueryResult(
                    question=d["question"],
                    answer=d["answer"],
                    subgraph=GraphPayload(**d["subgraph"]),
                    cypher=d.get("cypher"),
                    from_cache=True,
                    query_id=d.get("query_id"),
                    citations=d.get("citations"),
                    confidence_score=d.get("confidence", 1.0),
                    verifier_feedback=d.get("missing"),
                    complete=d.get("complete"),
                    notes=d.get("notes"),
                )
        except Exception:
            pass
        return None

    async def _cache_set(self, result: QueryResult, agent_id: str, clearance: int = 5) -> None:
        redis = await self._get_redis()
        if not redis:
            return
        try:
            payload = {
                "question": result.question,
                "answer": result.answer,
                "cypher": result.cypher,
                "query_id": result.query_id,
                "citations": result.citations,
                "confidence": result.confidence_score,
                "missing": result.verifier_feedback,
                "complete": result.complete,
                "notes": result.notes,
                "subgraph": {
                    "nodes": [n.model_dump(exclude={"embedding"}) for n in result.subgraph.nodes],
                    "edges": [e.model_dump() for e in result.subgraph.edges],
                },
            }
            generation = await self._generation(redis, agent_id)
            await redis.set(
                self._cache_key(result.question, agent_id, clearance, generation),
                json.dumps(payload),
                ex=_CACHE_TTL,
            )
        except Exception:
            pass

    async def _what_fits(
        self, questions: list[str], embeddings: list[list[float]], agent_id: str, clearance: int
    ) -> Optional[list[dict]]:
        """What is stored about one of these questions, by its words or its meaning. None if that is unknown.

        The searches below always return something, however far away. A model that is handed unrelated
        facts tends to use them, so it is not asked when nothing is close.
        """
        found: dict[str, dict] = {}
        try:
            for question, embedding in zip(questions, embeddings):

                async def known(_text: str, embedding=embedding) -> list[float]:
                    return embedding

                hits = await RecallService(self._graph._driver, known).recall(RecallQuery(
                    agent_id, text=question, limit=_NOTES, clearance=clearance, federated=True,
                    names=True, exact=True, neighbours=True,
                    min_relevance=settings.query_min_relevance, min_similarity=settings.query_min_similarity,
                ))
                found |= {hit["id"]: hit for hit in hits}
            return list(found.values())
        except Exception as exc:  # noqa: BLE001 — in doubt, the question is asked
            logger.warning("Could not tell whether anything fits: %s", type(exc).__name__)
            return None

    @staticmethod
    def _note_lines(fitting: Optional[list[dict]], context_nodes: list, source: str) -> list[str]:
        """Quick notes as evidence. They are not in the graph until the sleep cycle has read them."""
        lines = []
        for note in _notes_of(fitting):
            context_nodes.append(SimpleNamespace(
                id=note["id"], label=note["text"][:80], agent_id=note["agent_id"], clearance_level=1,
                text=note["text"],
            ))
            written = f" (written {note['occurred_at'][:10]})" if note.get("occurred_at") else ""
            kind = f"Note written right {note['where']} {note['of']}" if "where" in note else "Note"
            lines.append(f"[n{len(context_nodes)}] [Source: {source}] - {kind}{written}: {note['text'][:_NOTE_CHARS]}")
        return lines

    async def _cited(self, agent_id: str, citations: list[dict]) -> list[dict]:
        """The citations, with when each was written, by whom, and who approved it."""
        known = await origins(self._graph._driver, agent_id, [item["node_id"] for item in citations])
        return [{**item, **known.get(item["node_id"], {})} for item in citations]

    @staticmethod
    def _said_so(context: str, question: str) -> str:
        """The evidence without the dates on which it was written, which are not part of what was said."""
        return _WRITTEN_ON.sub("", context) + "\n" + question

    async def _described(self, node_ids) -> frozenset:
        """Entities whose description a model wrote. In doubt, none of the descriptions is used."""
        ids = [node_id for node_id in node_ids if node_id]
        try:
            return frozenset(await written_by_a_model(self._graph._driver, ids)) if ids else frozenset()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Origin of the descriptions unknown: %s", type(exc).__name__)
            return frozenset(ids)

    @staticmethod
    def _nothing_stored(question: str) -> QueryResult:
        return QueryResult(
            question=question, answer=NOTHING_STORED, subgraph=GraphPayload(nodes=[], edges=[]),
            confidence_score=0.0, complete=False,
        )

    # ------------------------------------------------------------------
    # Per-agent memory mode (replaces the old global engine_version flag)
    # ------------------------------------------------------------------

    async def _get_memory_mode(self, agent_id: str) -> str:
        """
        Read the target agent's memory mode from its SystemAgent node.

        Returns ``off`` or ``on``. ``off`` uses classic retrieval; ``on`` uses
        the synaptic retrieval path and auto-reinforces the edges a grounded
        answer used (explicit spaider.feedback applies in either mode). Falls
        back to ``settings.default_memory_mode`` on a missing property or any
        error — never blocks the query pipeline.
        """
        try:
            async with self._graph._driver.session() as session:
                result = await session.run(
                    """
                    MATCH (a:SystemAgent {agent_id: $agent_id})
                    RETURN coalesce(a.memory_mode, $default) AS mode
                    """,
                    agent_id=agent_id,
                    default=settings.default_memory_mode,
                )
                record = await result.single()
                mode = record["mode"] if record else settings.default_memory_mode
                return mode if mode in ("off", "on") else settings.default_memory_mode
        except Exception as exc:
            logger.warning("Could not read memory_mode, defaulting: %s", exc)
            return settings.default_memory_mode

    # ------------------------------------------------------------------
    # Question decomposition — router LLM call that splits multi-entity
    # questions into focused sub-questions before vector search.
    # Off by default (settings.query_decomposition_enabled).
    # ------------------------------------------------------------------

    async def _decompose_question(self, question: str) -> list[str]:
        """Split ``question`` into 1 to ``_DECOMPOSITION_MAX_SUBQUERIES``
        focused sub-questions via a small LLM call. On any failure (empty
        list, malformed JSON, request error, > cap) returns
        ``[question]`` unchanged so the caller falls back to single-shot
        retrieval — never blocks the query pipeline.
        """
        import json

        prompt = _DECOMPOSITION_PROMPT_TEMPLATE.format(question=question.strip())
        call_kwargs: dict = dict(
            model=settings.litellm_fast_model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=256,
            request_timeout=10,
        )
        if settings.llm_base_url:
            call_kwargs["api_base"] = settings.llm_base_url
        if settings.llm_api_key:
            call_kwargs["api_key"] = settings.llm_api_key

        try:
            resp = await acompletion_with_retry(**call_kwargs)
            raw = (resp.choices[0].message.content or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("decompose_question LLM call failed: %s — falling back to original", exc)
            return [question]

        # Tolerate accidental ```json fences a few models still emit.
        if raw.startswith("```"):
            raw = raw.strip("`").lstrip("json").strip()
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("decompose_question non-JSON output: %r — falling back", raw[:120])
            return [question]

        if not isinstance(parsed, list) or not parsed:
            return [question]
        # Filter to non-empty strings, dedupe, cap at the safety limit.
        seen: set[str] = set()
        out: list[str] = []
        for item in parsed:
            if not isinstance(item, str):
                continue
            s = item.strip()
            if not s or s.lower() in seen:
                continue
            seen.add(s.lower())
            out.append(s)
            if len(out) >= _DECOMPOSITION_MAX_SUBQUERIES:
                break
        if not out:
            return [question]
        logger.info(
            "decompose_question | original=%r → %d sub-question(s)",
            question[:80], len(out),
        )
        return out

    async def _fulltext_seed_search(
        self,
        question: str,
        agent_id: str,
        limit: int = _DEFAULT_TOP_K,
        max_clearance: int = 5,
    ) -> list[Node]:
        """Keyword leg of the hybrid seed retrieval.

        Extracts the question's content words into a Lucene OR-of-prefixes
        query against the label/description/source_text fulltext index and
        returns the relevance-ranked nodes. Fail-safe: any error returns []
        so the vector leg alone still serves the query.
        """
        ft_query = _keyword_ft_query(question)
        if not ft_query:
            return []
        try:
            async with self._graph._driver.session() as session:
                result = await session.run(
                    """
                    CALL db.index.fulltext.queryNodes("spaider_label_fulltext", $ft_query)
                    YIELD node AS n, score
                    WHERE n.agent_id = $agent_id AND NOT n:SystemAgent
                      AND coalesce(n.clearance_level, 1) <= $max_clearance
                      AND NOT coalesce(n.superseded, false)
                      AND coalesce(n.status, 'active') = 'active'
                      AND coalesce(n.type, '') <> 'SKILL'
                    RETURN n.id AS id, n.label AS label, n.type AS type,
                           n.description AS description,
                           n.properties AS properties, n.embedding AS embedding,
                           n.agent_id AS agent_id, n.clearance_level AS clearance_level
                    ORDER BY score DESC
                    LIMIT $limit
                    """,
                    max_clearance=max_clearance,
                    ft_query=ft_query,
                    agent_id=agent_id,
                    limit=limit,
                )
                records = await result.data()
            nodes: list[Node] = []
            for rec in records:
                props = rec.get("properties")
                if isinstance(props, str):
                    try:
                        props = json.loads(props)
                    except (json.JSONDecodeError, ValueError):
                        props = {}
                nodes.append(Node(
                    id=rec["id"],
                    label=rec.get("label") or "",
                    type=rec.get("type") or "OTHER",
                    description=rec.get("description"),
                    properties={**(props or {}), "clearance_level": rec.get("clearance_level") or 1},
                    embedding=rec.get("embedding"),
                    agent_id=rec.get("agent_id"),
                ))
            return nodes
        except Exception as exc:
            logger.warning("fulltext seed search failed (vector leg continues): %s", exc)
            return []

    async def _fetch_relationship_lines(
        self,
        node_ids: list[str],
        allowed_agent_ids: list[str],
        agent_clearance: int,
        *,
        limit: int = 30,
        fed_sources: Optional[list[dict]] = None,
    ) -> list[str]:
        """Render the 1-hop RELATION edges touching the seed nodes as
        ``A -[REL]-> B`` lines.

        A flat list of nodes can't express which entity relates to which, so
        questions that hinge on a relationship (e.g. the decision owner of a
        project) are unanswerable from node text alone. Scoped to allowed
        tenants and the caller's clearance; bounded and fail-safe.
        """
        if not node_ids:
            return []
        try:
            async with self._graph._driver.session() as session:
                result = await session.run(
                    """
                    MATCH (a:SpaiderNode)-[r:RELATION]->(b:SpaiderNode)
                    WHERE (a.id IN $node_ids OR b.id IN $node_ids)
                      AND a.agent_id IN $allowed AND b.agent_id IN $allowed
                      AND coalesce(a.clearance_level, $cd) <= $clr
                      AND coalesce(b.clearance_level, $cd) <= $clr
                      AND NOT coalesce(r.superseded, false)
                      AND all(n IN [a, b] WHERE NOT coalesce(n.superseded, false)
                              AND coalesce(n.status, 'active') = 'active')
                      AND any(s IN $fed_sources WHERE s.kb = r.agent_id
                              AND (s.relation_types IS NULL OR r.relation IN s.relation_types))
                      AND any(s IN $fed_sources WHERE s.kb = a.agent_id
                              AND coalesce(a.clearance_level, 1) <= s.max_clearance
                              AND (s.node_types IS NULL OR a.type IN s.node_types))
                      AND any(s IN $fed_sources WHERE s.kb = b.agent_id
                              AND coalesce(b.clearance_level, 1) <= s.max_clearance
                              AND (s.node_types IS NULL OR b.type IN s.node_types))
                    RETURN DISTINCT a.label AS src,
                           coalesce(r.relation, 'RELATED_TO') AS rel,
                           b.label AS tgt
                    LIMIT $limit
                    """,
                    node_ids=node_ids,
                    allowed=allowed_agent_ids,
                    fed_sources=fed_sources or [
                        {"kb": kb, "max_clearance": agent_clearance, "node_types": None, "relation_types": None}
                        for kb in allowed_agent_ids
                    ],
                    cd=_CLEARANCE_DEFAULT_VALUE,
                    clr=agent_clearance,
                    limit=limit,
                )
                rows = await result.data()
        except Exception as exc:
            logger.warning("relationship context fetch failed: %s", exc)
            return []
        return [
            f"{row['src']} -[{row['rel']}]-> {row['tgt']}"
            for row in rows
            if row.get("src") and row.get("tgt")
        ]

    # ------------------------------------------------------------------
    # V1 Swarm RAG retrieval (unchanged)
    # ------------------------------------------------------------------

    async def retrieve_swarm_context(
        self,
        target_agent_id: str,
        query: str,
        agent_clearance: int = _DEFAULT_CLEARANCE,
        top_k: Optional[int] = None,
        cited_order: Optional[list] = None,
        source_names: Optional[dict] = None,
    ) -> tuple[str, list[str]]:
        """
        High-performance cross-agent retrieval with provenance (V1 mode).

        Pipeline:
          1. Single Cypher: collect primary + SHARES_KNOWLEDGE_WITH agents.
          2. Full-text index keyword search within allowed namespaces.
          3. Fallback: if keyword returns 0 rows, fetch top-N by agent order.
          4. Format each fact as [Source: Agent <id>] - <content>.

        Diplomat Protocol:
          Only nodes where coalesce(n.clearance_level, 1) <= agent_clearance
          are returned.  Nodes without an explicit clearance_level are treated
          as level 1 (public), so unlabelled data is always visible.

        Returns:
          (formatted_context_string, list_of_involved_agent_ids)
        """
        # Scope is enforced by the database through fed_sources below, so nodes
        # outside a grant never reach the LLM.
        sources = await FederationService(self._graph._driver).sources_for(target_agent_id, agent_clearance)
        if not sources:
            return "No relevant context found.", [target_agent_id]
        allowed_agent_ids = [source.kb for source in sources]
        fed_sources = sources_param(sources)
        names = {source.kb: source.name for source in sources}
        if source_names is not None:
            source_names.update(names)

        keywords = [
            w.lower() for w in re.split(r"\W+", query) if len(w) >= 3
        ][:10]

        # Build a Lucene OR query from the extracted keywords.
        # Each token gets a trailing * for prefix matching (e.g. "ali" → "ali*"
        # matches "Alice").  If the query is too short to extract any keyword
        # (all words < 3 chars), ft_query is None and we skip to the fallback.
        ft_query: str | None = (
            " OR ".join(f"{w}*" for w in keywords) if keywords else None
        )

        async with self._graph._driver.session() as session:
            records: list[dict] = []

            if ft_query:
                # Use the full-text index (O(log N + hits)).
                # allowed_agent_ids was pre-fetched above — no need to re-expand
                # the SHARES_KNOWLEDGE_WITH traversal inside this query.
                # Security: WHERE clauses applied immediately after YIELD so only
                # nodes belonging to allowed tenants and within clearance pass.
                search_result = await session.run(
                    """
                    CALL db.index.fulltext.queryNodes("spaider_label_fulltext", $ft_query)
                    YIELD node AS n, score
                    WHERE n.agent_id IN $allowed_agent_ids
                      AND NOT n:SystemAgent
                      AND NOT coalesce(n.superseded, false)
                      AND coalesce(n.status, 'active') = 'active'
                      AND coalesce(n.type, '') <> 'SKILL'
                      AND coalesce(n.clearance_level, $clearance_default) <= $agent_clearance
                      AND any(s IN $fed_sources WHERE s.kb = n.agent_id
                              AND coalesce(n.clearance_level, 1) <= s.max_clearance
                              AND (s.node_types IS NULL OR n.type IN s.node_types))
                    RETURN n.id         AS node_id,
                           n.label      AS label,
                           n.type       AS type,
                           n.description AS description,
                           n.source_text AS source_text,
                           n.properties AS properties,
                           n.agent_id   AS source_agent,
                           coalesce(n.clearance_level, 1) AS clearance,
                           1.0          AS avg_weight
                    ORDER BY score DESC
                    LIMIT $ctx_limit
                    """,
                    ft_query=ft_query,
                    allowed_agent_ids=allowed_agent_ids,
                    fed_sources=fed_sources,
                    agent_clearance=agent_clearance,
                    clearance_default=_CLEARANCE_DEFAULT_VALUE,
                    ctx_limit=_context_limit(top_k),
                )
                records = await search_result.data()

            if not records:
                fallback_result = await session.run(
                    """
                    UNWIND $allowed_agent_ids AS aid
                    MATCH (n:SpaiderNode {agent_id: aid})
                    WHERE NOT n:SystemAgent
                      AND NOT coalesce(n.superseded, false)
                      AND coalesce(n.status, 'active') = 'active'
                      AND coalesce(n.type, '') <> 'SKILL'
                      AND coalesce(n.clearance_level, $clearance_default) <= $agent_clearance
                      AND any(s IN $fed_sources WHERE s.kb = n.agent_id
                              AND coalesce(n.clearance_level, 1) <= s.max_clearance
                              AND (s.node_types IS NULL OR n.type IN s.node_types))
                    WITH n ORDER BY n.label LIMIT $ctx_limit
                    RETURN n.id         AS node_id,
                           n.label      AS label,
                           n.type       AS type,
                           n.description AS description,
                           n.source_text AS source_text,
                           n.properties AS properties,
                           n.agent_id   AS source_agent,
                           coalesce(n.clearance_level, 1) AS clearance,
                           1.0          AS avg_weight
                    """,
                    allowed_agent_ids=allowed_agent_ids,
                    fed_sources=fed_sources,
                    agent_clearance=agent_clearance,
                    clearance_default=_CLEARANCE_DEFAULT_VALUE,
                    ctx_limit=_context_limit(top_k),
                )
                records = await fallback_result.data()

        if not records:
            return "No relevant context found.", allowed_agent_ids

        context, involved = self._format_context_records(
            records, v2_mode=False, names=names, cited_order=cited_order,
            described=await self._described(r.get("node_id") for r in records),
        )

        # Fire-and-forget: boost energy on every node returned to the LLM
        node_ids = [r["node_id"] for r in records if r.get("node_id")]

        # Append the 1-hop relationships so the model can traverse an edge to
        # answer (e.g. the decision owner of X), not just read disconnected facts.
        rel_lines = await self._fetch_relationship_lines(
            node_ids, allowed_agent_ids, agent_clearance, fed_sources=fed_sources,
        )
        if rel_lines:
            context = f"{context}\n\nRelationships:\n" + "\n".join(rel_lines)

        logger.info(
            "retrieve_swarm_context [V1] | target=%s allowed=%s hits=%d",
            target_agent_id, allowed_agent_ids, len(records),
        )
        return context, list(involved)

    # ------------------------------------------------------------------
    # V2 Swarm RAG retrieval — Managed Forgetting + Strength Priorisation
    # ------------------------------------------------------------------

    async def retrieve_swarm_context_v2(
        self,
        target_agent_id: str,
        query: str,
        agent_clearance: int = _DEFAULT_CLEARANCE,
        top_k: Optional[int] = None,
        cited_order: Optional[list] = None,
        source_names: Optional[dict] = None,
    ) -> tuple[str, list[str]]:
        """
        V2 Cognitive Graph retrieval with synaptic plasticity awareness.

        Differences from V1:
          • Managed Forgetting: nodes whose adjacent edges all have
            avg(utility_weight) < 0.3 are excluded from retrieval.
            Facts that consistently led to bad answers have been weakened out.
          • Strength Priorisation: remaining facts are returned in descending
            order of avg(utility_weight).  The LLM sees the most historically
            validated facts first — critical for context-window budget.
          • Annotated context: lines for high-weight facts (>= 1.5) carry a
            [Strength: X.X] marker so the LLM knows which are most reliable.
          • Graceful degradation: if V2 retrieval returns nothing (entire graph
            below forgetting threshold), falls back to V1 automatically.

        Diplomat Protocol:
          Only nodes where coalesce(n.clearance_level, 1) <= agent_clearance
          pass the hard filter — applied before the Managed-Forgetting check.

        Returns:
          (formatted_context_string, list_of_involved_agent_ids)
        """
        # Scope is enforced by the database through fed_sources below, so nodes
        # outside a grant never reach the LLM.
        sources = await FederationService(self._graph._driver).sources_for(target_agent_id, agent_clearance)
        if not sources:
            return "No relevant context found.", [target_agent_id]
        allowed_agent_ids = [source.kb for source in sources]
        fed_sources = sources_param(sources)
        names = {source.kb: source.name for source in sources}
        if source_names is not None:
            source_names.update(names)

        keywords = [
            w.lower() for w in re.split(r"\W+", query) if len(w) >= 3
        ][:10]

        # Build a Lucene OR query from the extracted keywords (prefix matching).
        ft_query: str | None = (
            " OR ".join(f"{w}*" for w in keywords) if keywords else None
        )

        async with self._graph._driver.session() as session:
            records: list[dict] = []

            if ft_query:
                # ── V2 Full-Text Search with Unified Synaptic Score ───────
                # Pipeline:
                #   1. FTS index lookup — O(log N + hits), index-backed tenant
                #      filter applied immediately after YIELD (pre-filter).
                #   2. Diplomat Protocol: clearance_level hard filter.
                #   3. OPTIONAL MATCH edges → aggregate avg(utility_weight) as avg_u.
                #   4. Managed Forgetting: drop nodes where synaptic_score < threshold.
                #      synaptic_score = avg_u · (E · exp(−λ · Δt))   — inline, no extra WITH.
                #   5. ORDER BY synaptic_score DESC — temporally-aware ranking.
                search_result = await session.run(
                    """
                    CALL db.index.fulltext.queryNodes("spaider_label_fulltext", $ft_query)
                    YIELD node AS n, score
                    WHERE n.agent_id IN $allowed_agent_ids
                      AND NOT n:SystemAgent
                      AND NOT coalesce(n.superseded, false)
                      AND coalesce(n.status, 'active') = 'active'
                      AND coalesce(n.type, '') <> 'SKILL'
                      AND coalesce(n.clearance_level, $clearance_default) <= $agent_clearance
                      AND any(s IN $fed_sources WHERE s.kb = n.agent_id
                              AND coalesce(n.clearance_level, 1) <= s.max_clearance
                              AND (s.node_types IS NULL OR n.type IN s.node_types))
                    OPTIONAL MATCH (n)-[r:RELATION]->()
                    WITH n, avg(coalesce(r.utility_weight, 1.0)) AS avg_u
                    WHERE avg_u * (
                            coalesce(n.energy_level, 1.0) *
                            exp(
                              -(0.05 / (1.0 + 0.1 * sqrt(toFloat(coalesce(n.retrieval_count, 1))))) *
                              (CASE WHEN n.last_activation IS NOT NULL
                                    THEN duration.inSeconds(datetime(n.last_activation), datetime()).seconds / 3600.0
                                    ELSE 0.0 END)
                            )
                          ) >= $forget_threshold
                    RETURN n.id         AS node_id,
                           n.label      AS label,
                           n.type       AS type,
                           n.description AS description,
                           n.source_text AS source_text,
                           n.properties AS properties,
                           n.agent_id   AS source_agent,
                           coalesce(n.clearance_level, 1) AS clearance,
                           n.embedding  AS embedding,
                           avg_u * (
                             coalesce(n.energy_level, 1.0) *
                             exp(
                               -(0.05 / (1.0 + 0.1 * sqrt(toFloat(coalesce(n.retrieval_count, 1))))) *
                               (CASE WHEN n.last_activation IS NOT NULL
                                     THEN duration.inSeconds(datetime(n.last_activation), datetime()).seconds / 3600.0
                                     ELSE 0.0 END)
                             )
                           ) AS synaptic_score
                    ORDER BY synaptic_score DESC
                    LIMIT $ctx_limit
                    """,
                    ft_query=ft_query,
                    allowed_agent_ids=allowed_agent_ids,
                    fed_sources=fed_sources,
                    forget_threshold=_V2_FORGET_THRESHOLD,
                    agent_clearance=agent_clearance,
                    clearance_default=_CLEARANCE_DEFAULT_VALUE,
                    ctx_limit=_MMR_FETCH_N,
                )
                records = await search_result.data()

            # ── V2 Fallback — Synaptic-Score-Prioritised, Forgetting-Filtered ─
            if not records:
                fallback_result = await session.run(
                    """
                    UNWIND $allowed_agent_ids AS aid
                    MATCH (n:SpaiderNode {agent_id: aid})
                    WHERE NOT n:SystemAgent
                      AND NOT coalesce(n.superseded, false)
                      AND coalesce(n.status, 'active') = 'active'
                      AND coalesce(n.type, '') <> 'SKILL'
                      AND coalesce(n.clearance_level, $clearance_default) <= $agent_clearance
                      AND any(s IN $fed_sources WHERE s.kb = n.agent_id
                              AND coalesce(n.clearance_level, 1) <= s.max_clearance
                              AND (s.node_types IS NULL OR n.type IN s.node_types))
                    OPTIONAL MATCH (n)-[r:RELATION]->()
                    WITH n, avg(coalesce(r.utility_weight, 1.0)) AS avg_u
                    WHERE avg_u * (
                            coalesce(n.energy_level, 1.0) *
                            exp(
                              -(0.05 / (1.0 + 0.1 * sqrt(toFloat(coalesce(n.retrieval_count, 1))))) *
                              (CASE WHEN n.last_activation IS NOT NULL
                                    THEN duration.inSeconds(datetime(n.last_activation), datetime()).seconds / 3600.0
                                    ELSE 0.0 END)
                            )
                          ) >= $forget_threshold
                    RETURN n.id         AS node_id,
                           n.label      AS label,
                           n.type       AS type,
                           n.description AS description,
                           n.source_text AS source_text,
                           n.properties AS properties,
                           n.agent_id   AS source_agent,
                           coalesce(n.clearance_level, 1) AS clearance,
                           n.embedding  AS embedding,
                           avg_u * (
                             coalesce(n.energy_level, 1.0) *
                             exp(
                               -(0.05 / (1.0 + 0.1 * sqrt(toFloat(coalesce(n.retrieval_count, 1))))) *
                               (CASE WHEN n.last_activation IS NOT NULL
                                     THEN duration.inSeconds(datetime(n.last_activation), datetime()).seconds / 3600.0
                                     ELSE 0.0 END)
                             )
                           ) AS synaptic_score
                    ORDER BY synaptic_score DESC
                    LIMIT $ctx_limit
                    """,
                    allowed_agent_ids=allowed_agent_ids,
                    fed_sources=fed_sources,
                    forget_threshold=_V2_FORGET_THRESHOLD,
                    agent_clearance=agent_clearance,
                    clearance_default=_CLEARANCE_DEFAULT_VALUE,
                    ctx_limit=_MMR_FETCH_N,
                )
                records = await fallback_result.data()

        # ── Graceful degradation to V1 if entire graph is below threshold ─
        if not records:
            logger.warning(
                "retrieve_swarm_context_v2 | no nodes above forget threshold "
                "(%.1f), degrading to V1 for target=%s",
                _V2_FORGET_THRESHOLD, target_agent_id,
            )
            return await self.retrieve_swarm_context(
                target_agent_id,
                query,
                agent_clearance=agent_clearance,
                top_k=top_k,
                cited_order=cited_order,
                source_names=source_names,
            )

        # ── MMR post-filtering: select a diverse subset from the candidate pool ─
        # Attempt to use stored node embeddings for cosine similarity.
        # Falls back to top-K truncation if any embedding is missing (e.g.
        # nodes ingested before the embedding pipeline was deployed).
        if len(records) > _MMR_SELECT_K:
            raw_embs = [r.get("embedding") for r in records]
            if all(e is not None for e in raw_embs):
                try:
                    emb_arr = np.array(raw_embs, dtype=np.float64)
                    score_arr = np.array(
                        [r.get("synaptic_score", 1.0) for r in records],
                        dtype=np.float64,
                    )
                    records = apply_mmr(records, emb_arr, score_arr, k=_MMR_SELECT_K)
                    logger.debug(
                        "retrieve_swarm_context_v2 | MMR selected %d/%d candidates",
                        len(records), _MMR_FETCH_N,
                    )
                except Exception:
                    logger.debug(
                        "retrieve_swarm_context_v2 | MMR failed, truncating to %d",
                        _MMR_SELECT_K, exc_info=True,
                    )
                    records = records[:_MMR_SELECT_K]
            else:
                # Embedding not stored on some nodes — fall back to score-ranked top-K.
                records = records[:_MMR_SELECT_K]

        context, involved = self._format_context_records(
            records, v2_mode=True, names=names, cited_order=cited_order,
            described=await self._described(r.get("node_id") for r in records),
        )

        # Fire-and-forget: boost energy on every node returned to the LLM
        node_ids = [r["node_id"] for r in records if r.get("node_id")]

        # Append the 1-hop relationships so the model can traverse an edge to
        # answer (e.g. the decision owner of X), not just read disconnected facts.
        rel_lines = await self._fetch_relationship_lines(
            node_ids, allowed_agent_ids, agent_clearance, fed_sources=fed_sources,
        )
        if rel_lines:
            context = f"{context}\n\nRelationships:\n" + "\n".join(rel_lines)

        logger.info(
            "retrieve_swarm_context [V2] | target=%s allowed=%s candidates=%d "
            "final=%d synaptic_score_top=%.2f",
            target_agent_id,
            allowed_agent_ids,
            _MMR_FETCH_N,
            len(records),
            records[0].get("synaptic_score", 1.0),
        )
        return context, list(involved)

    # ------------------------------------------------------------------
    # Shared context formatter (V1 + V2)
    # ------------------------------------------------------------------

    @staticmethod
    def _format_context_records(
        records: list[dict],
        *,
        v2_mode: bool,
        names: Optional[dict] = None,
        cited_order: Optional[list] = None,
        described: frozenset = frozenset(),
    ) -> tuple[str, set[str]]:
        """
        Convert Neo4j records to the LLM context string.

        In V2 mode, facts with avg_weight >= 1.5 receive a
        [Strength: X.X] prefix annotation so the LLM can weight them
        accordingly.  Low-weight facts (but above forget threshold) are
        included but unmarked.

        ``described`` are entities that a model wrote about. Of those only the
        quote is shown, because their description is not evidence.
        """
        lines: list[str] = []
        involved: set[str] = set()

        for rec in records:
            source_agent: str = rec.get("source_agent") or "unknown"
            source_name = (names or {}).get(source_agent, source_agent)
            tag = ""
            if cited_order is not None and rec.get("node_id"):
                cited_order.append(
                    SimpleNamespace(
                        id=rec["node_id"],
                        label=rec.get("label") or "",
                        agent_id=source_agent,
                        clearance_level=rec.get("clearance", 1),
                    )
                )
                tag = f"[n{len(cited_order)}] "
            label: str        = rec.get("label") or ""
            node_type: str    = rec.get("type") or ""
            # V2 queries return synaptic_score; V1 queries return avg_weight (= 1.0)
            avg_weight: float = float(
                rec.get("synaptic_score") or rec.get("avg_weight") or 1.0
            )

            props_raw = rec.get("properties")
            try:
                if isinstance(props_raw, str):
                    props: dict = json.loads(props_raw)
                elif isinstance(props_raw, dict):
                    props = props_raw
                else:
                    props = {}
            except Exception:
                props = {}

            # Prefer the promoted top-level columns; fall back to the
            # properties JSON for rows written before the column migration.
            description: str = rec.get("description") or props.get("description") or ""
            source_text: str = rec.get("source_text") or props.get("source_text") or ""
            if rec.get("node_id") in described:
                description, props = "", {}
            temporal: str = str(props.get("temporal") or "").strip()

            content = f"{label} ({node_type})"
            detail_parts: list[str] = []
            if description:
                detail_parts.append(description)
            # source_text is the raw extracted fact and frequently carries the
            # answer or the linking relationship (e.g. "Olivia (CTO) confirmed
            # the review"). Include it ALONGSIDE the description rather than only
            # when the description is missing — otherwise the fact is dropped
            # whenever a generic description exists. Bounded for token-bleed (B1).
            if source_text and source_text != description:
                if len(source_text) > MAX_SOURCE_TEXT_CHARS:
                    source_text = source_text[:MAX_SOURCE_TEXT_CHARS] + "..."
                detail_parts.append(source_text)
            # Structured extracted attributes (dates, metrics, amounts) live in
            # `properties` and were previously never surfaced, so the model
            # answered "not available" even on a retrieval hit. Surface them —
            # bounded to the first few so a property-heavy node can't flood the
            # context (token economics).
            if temporal:
                detail_parts.append(f"date: {temporal}")
            extra_props = 0
            for key, value in props.items():
                if key in _CONTEXT_SKIP_PROPS:
                    continue
                if isinstance(value, (str, int, float)) and str(value).strip():
                    detail_parts.append(f"{key}: {str(value)[:120]}")
                    extra_props += 1
                    if extra_props >= _CONTEXT_MAX_EXTRA_PROPS:
                        break

            if detail_parts:
                content += ": " + "; ".join(detail_parts)

            # V2: annotate strongly validated facts
            if v2_mode and avg_weight >= 1.5:
                line = (
                    f"[Strength: {avg_weight:.1f}] "
                    f"{tag}[Source: {source_name}] - {content}"
                )
            else:
                line = f"{tag}[Source: {source_name}] - {content}"

            lines.append(line)
            involved.add(source_agent)

        return "\n".join(lines), involved

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def query_nl(
        self,
        question: str,
        agent_id: str,
        top_k: Optional[int] = None,
        decompose: Optional[bool] = None,
        max_clearance: Optional[int] = None,
        answer_model: Optional[dict] = None,
        use_cache: bool = True,
    ) -> QueryResult:
        """Token-tracking entry point for the NL query pipeline.

        Wraps the real implementation in ``track_tokens()`` so the result
        carries this query's backend LLM spend (``token_usage``) regardless of
        caller. A cache hit makes no backend LLM calls, so its ``token_usage``
        stays ``None`` rather than a misleading ``{0, 0}``.
        """
        with track_tokens() as bucket:
            try:
                result = await asyncio.wait_for(
                    self._query_nl_impl(
                        question, agent_id, top_k, decompose, max_clearance, answer_model, use_cache
                    ),
                    timeout=settings.query_deadline_seconds,
                )
            except asyncio.TimeoutError as exc:
                raise QueryDeadlineExceeded(agent_id) from exc
        if result is not None and not getattr(result, "from_cache", False):
            result.token_usage = dict(bucket)
        return result

    async def _query_nl_impl(
        self,
        question: str,
        agent_id: str,
        top_k: Optional[int] = None,
        decompose: Optional[bool] = None,
        max_clearance: Optional[int] = None,
        answer_model: Optional[dict] = None,
        use_cache: bool = True,
    ) -> QueryResult:
        """
        Iterative Self-RAG query loop — Agentic QA architecture.

        Plan-and-Solve / Self-Refine pipeline:
          1. Cache hit → instant return (loop skipped entirely).
          2. Initial parallel setup: embed question, detect engine version,
             resolve agent clearance, fetch swarm context, seed-node search.
          3. Agentic loop (max ``settings.max_qa_iterations``,
             bounded by ``settings.qa_time_budget_seconds``):
               a. Expand retrieved seed nodes 1-hop; merge into O(1) dict keyed
                  by node.id — guarantees deduplication across iterations.
               b. Call ``_verify_evidence`` (Pydantic structured output — never
                  raw json.loads) to assess context sufficiency.
               c. Break if sufficient, iteration cap hit, or time budget exceeded.
               d. Otherwise set ``current_search_query`` from verifier's
                  ``next_search_query`` and continue.
          4. Final synthesis on the accumulated cumulative context.

        V1/V2 routing, Diplomat Protocol clearance filtering, and swarm
        provenance attribution are all preserved from the single-pass pipeline.
        """
        import asyncio

        # ── 1. Cache hit ────────────────────────────────────────────────────
        agent_clearance = await self._effective_clearance(agent_id, max_clearance)
        cached = await self._cache_get(question, agent_id, agent_clearance) if use_cache else None
        if cached:
            logger.info("query_nl cache HIT for agent=%s", agent_id)
            return cached

        # ── 2. Parallel initial setup ────────────────────────────────────────
        # Optional decomposition: split a multi-entity question into 1-N
        # focused sub-questions, embed each, vector-search per sub-question,
        # and union the seed-node sets. For comparison/bridge questions a
        # single embedding tends to lock onto the more salient entity and
        # miss the other; the per-sub-question fan-out fixes that.
        # Per-call override (used by federated swarm) falls back to the global
        # setting when not specified — so single-agent queries and benchmarks
        # keep their configured behaviour.
        use_decomposition = (
            decompose if decompose is not None else settings.query_decomposition_enabled
        )
        if use_decomposition:
            subqueries = await self._decompose_question(question)
        else:
            subqueries = [question]

        sq_embeddings, memory_mode = await asyncio.gather(
            asyncio.gather(*[self._embedding.embed(sq) for sq in subqueries]),
            self._get_memory_mode(agent_id),
        )
        fitting = await self._what_fits(subqueries, list(sq_embeddings), agent_id, agent_clearance)
        if fitting == []:
            return self._nothing_stored(question)
        # off -> classic retrieval; explicit/implicit -> synaptic (v2) retrieval.
        use_v2 = memory_mode != "off"
        # Hybrid seed retrieval per sub-question: dense vector search AND
        # keyword fulltext search run in parallel, fused with reciprocal-rank
        # fusion. Each catches what the other misses — vectors get paraphrase,
        # fulltext gets exact entities/numbers/dates the embedding glosses over.
        seed_k = top_k or _DEFAULT_TOP_K
        per_sq_results = await asyncio.gather(
            *[
                self._graph.vector_search(embedding=emb, agent_id=agent_id, top_k=seed_k)
                for emb in sq_embeddings
            ],
            *[
                self._fulltext_seed_search(sq, agent_id=agent_id, limit=seed_k, max_clearance=agent_clearance)
                for sq in subqueries
            ],
        )
        # Fuse all ranked lists (vector + fulltext across sub-questions) and
        # keep roughly double the per-list budget so both modalities survive.
        seed_nodes = _rrf_fuse(list(per_sq_results))[: seed_k * 2]
        if memory_mode != "off":
            seed_nodes = await recall_ranker.rerank(self._graph._driver, agent_id, seed_nodes)

        context_nodes: list = []
        source_names: dict = {}

        # Swarm context retrieved once from the original question (not re-queried
        # per iteration — swarm text enriches synthesis but is not node-accumulative).
        if use_v2:
            swarm_context, involved_agents = await self.retrieve_swarm_context_v2(
                target_agent_id=agent_id,
                query=question,
                agent_clearance=agent_clearance,
                top_k=top_k,
                cited_order=context_nodes,
                source_names=source_names,
            )
        else:
            swarm_context, involved_agents = await self.retrieve_swarm_context(
                target_agent_id=agent_id,
                query=question,
                agent_clearance=agent_clearance,
                top_k=top_k,
                cited_order=context_nodes,
                source_names=source_names,
            )

        notes = self._note_lines(fitting, context_nodes, source_names.get(agent_id, agent_id))
        if notes:
            swarm_context = "\n".join([*notes, swarm_context])

        # Text-search fallback when vector index is empty
        if not seed_nodes:
            seed_nodes = await self._graph.search_nodes(
                max_clearance=agent_clearance,
                query=question[:50], agent_id=agent_id, limit=top_k or _DEFAULT_TOP_K
            )

        # ── 3. Agentic loop ──────────────────────────────────────────────────
        MAX_ITER: int = settings.max_qa_iterations
        TIME_BUDGET: float = settings.qa_time_budget_seconds
        loop_start = time.time()

        # O(1) deduplication: dict keyed by node.id prevents duplicate context
        # across iterations (list-based approach would be O(n) per insert).
        cumulative_nodes: dict[str, Node] = {}
        cumulative_edges: dict[str, Edge] = {}

        iteration_count: int = 0
        current_search_query: str = question
        verifier_result: Optional[VerifierResult] = None
        all_feedback: list[str] = []

        # Seed nodes for first iteration come from vector search above;
        # subsequent iterations use keyword search with the verifier's query.
        current_iter_seeds = seed_nodes

        while True:
            # ── Iteration cap and time-budget guards ────────────────────────
            if iteration_count >= MAX_ITER:
                logger.info(
                    "QA loop reached max iterations (%d) for agent=%s",
                    MAX_ITER, agent_id,
                )
                break
            if (time.time() - loop_start) > TIME_BUDGET:
                logger.warning(
                    "QA loop hit time budget (%.1fs) after %d iterations for agent=%s",
                    TIME_BUDGET, iteration_count, agent_id,
                )
                break

            iteration_count += 1

            # ── Diplomat Protocol: strip over-clearance seeds ────────────────
            iter_seeds = [
                n for n in current_iter_seeds
                if int((n.properties or {}).get("clearance_level", _DEFAULT_CLEARANCE))
                <= agent_clearance
            ]

            # ── 1-hop expansion → accumulate into cumulative dicts (O(1)) ────
            if iter_seeds:
                expansions = await asyncio.gather(
                    *[
                        self._graph.get_subgraph(
                            n.id, depth=1, agent_id=n.agent_id, max_clearance=agent_clearance
                        )
                        for n in iter_seeds
                    ],
                    return_exceptions=True,
                )
                for exp in expansions:
                    if isinstance(exp, Exception):
                        continue
                    for n in exp.nodes:
                        this_clearance = int(
                            (n.properties or {}).get("clearance_level", _DEFAULT_CLEARANCE)
                        )
                        if this_clearance <= agent_clearance:
                            cumulative_nodes[n.id] = n  # O(1) insert + dedup
                    for e in exp.edges:
                        if use_v2:
                            src = cumulative_nodes.get(e.source_id)
                            if _synaptic_score_py(e.utility_weight, src) < _V2_FORGET_THRESHOLD:
                                continue
                        cumulative_edges[e.id] = e

            # ── Verify evidence sufficiency (Pydantic structured output) ─────
            described = await self._described(cumulative_nodes)
            verify_context = "\n".join([
                *notes, self._build_context(GraphPayload(nodes=list(cumulative_nodes.values())), described=described)
            ])
            verifier_result = await self._verify_evidence(question, verify_context)

            if verifier_result.missing_information_categories:
                all_feedback.extend(verifier_result.missing_information_categories)

            logger.info(
                "QA loop | agent=%s iter=%d sufficient=%s confidence=%.2f missing=%s",
                agent_id, iteration_count,
                verifier_result.is_sufficient,
                verifier_result.confidence,
                verifier_result.missing_information_categories,
            )

            # ── Break conditions ─────────────────────────────────────────────
            if verifier_result.is_sufficient:
                break

            next_query = verifier_result.next_search_query
            if not next_query:
                logger.debug("Verifier provided no next_search_query — stopping loop")
                break

            # ── Time-budget re-check before issuing another retrieval ─────────
            if (time.time() - loop_start) > TIME_BUDGET:
                logger.warning(
                    "QA loop hit time budget before re-query, iter=%d agent=%s",
                    iteration_count, agent_id,
                )
                break

            # ── Re-query: text search with verifier-supplied query ────────────
            current_search_query = next_query
            logger.debug(
                "QA loop re-querying | agent=%s iter=%d query=%r",
                agent_id, iteration_count, current_search_query,
            )
            current_iter_seeds = await self._graph.search_nodes(
                max_clearance=agent_clearance,
                query=current_search_query[:80],
                agent_id=agent_id,
                limit=top_k or _DEFAULT_TOP_K,
            )

        # ── 4. Build final subgraph from cumulative context ──────────────────
        valid_node_ids = set(cumulative_nodes.keys())
        clean_edges = {
            eid: e for eid, e in cumulative_edges.items()
            if e.source_id in valid_node_ids and e.target_id in valid_node_ids
        }
        subgraph = GraphPayload(
            nodes=list(cumulative_nodes.values()),
            edges=list(clean_edges.values()),
        )

        # ── 5. Merge swarm text context with accumulated node context ─────────
        vector_context = self._build_context(subgraph, context_nodes, await self._described(cumulative_nodes))
        if vector_context and vector_context != "No relevant entities found in the knowledge graph.":
            vector_lines = [
                f"[Source: {source_names.get(agent_id, agent_id)}] - {line.lstrip('• ')}"
                for line in vector_context.splitlines()
                if line.strip()
            ]
            merged_context = swarm_context + "\n" + "\n".join(vector_lines)
        else:
            merged_context = swarm_context

        # ── 6. Final synthesis LLM call ───────────────────────────────────────
        is_swarm = len(involved_agents) > 1
        served_by = answer_model or await serving_override(self._graph._driver, agent_id, agent_clearance)
        answer = await self._answer_with_context(
            question, merged_context,
            is_swarm=is_swarm,
            v2_mode=use_v2,
            **({"model_override": served_by} if served_by else {}),
        )
        answer = without_invented_years(answer, self._said_so(merged_context, question))

        # ── 6b. Concise answer span (factoid questions) ───────────────────────
        direct_answer = await self._extract_direct_answer(question, answer)

        # Fire-and-forget: boost energy on all accumulated nodes and light
        # them up on the Live Pheromone Stream.
        citations = await self._cited(agent_id, parse_citations(answer, context_nodes))
        query_id = str(uuid.uuid4())
        _used_ids = [item["node_id"] for item in citations]
        _boosted = _used_ids or list(cumulative_nodes.keys())
        _labels = {nid: getattr(n, "label", "") for nid, n in cumulative_nodes.items() if node_clearance(n) <= 1}
        # Reading through a grant never changes the source KB's memory.
        _source_kbs = [agent_id]
        spawn(self._cognitive.boost_nodes(_boosted, _source_kbs))
        spawn(self._publish_pheromone(_boosted, agent_id, _labels))

        # Implicit Hebbian reinforcement: in "on" mode a grounded, confident
        # answer strengthens ONLY the edges among the nodes the answer actually
        # used, not every co-retrieved bystander. Reinforcing the whole
        # subgraph pushes a node's edges up together, so utility_weight never
        # differentiates within a neighbourhood (weak ranking, and the RLHG
        # exporter finds no chosen/rejected divergence). Scoping to the
        # answer path — nodes whose label surfaces in the answer text — keeps
        # the signal precise: used facts rise, merely-retrieved neighbours do
        # not. Fire-and-forget, small step; explicit feedback nudges harder.
        _confidence = verifier_result.confidence if verifier_result else 1.0
        if memory_mode == "on" and _confidence >= settings.implicit_confidence_threshold:
            _answer_lc = (answer or "").lower()
            _answer_path = [
                nid for nid, n in cumulative_nodes.items()
                if len(getattr(n, "label", "") or "") >= 3
                and (getattr(n, "label", "") or "").lower() in _answer_lc
            ]
            # Fall back to the full set only when nothing surfaced (rare) so a
            # grounded answer never reinforces zero edges.
            _reinforce_targets = _used_ids if len(_used_ids) >= 2 else (
                _answer_path if len(_answer_path) >= 2 else _boosted
            )
            spawn(
                self._cognitive.reinforce_edges(_reinforce_targets, settings.hebbian_step_implicit, _source_kbs)
            )

        result = QueryResult(
            question=question,
            answer=answer,
            direct_answer=direct_answer,
            subgraph=subgraph,
            iterations_used=iteration_count,
            re_query_happened=(iteration_count > 1),
            confidence_score=verifier_result.confidence if verifier_result else 1.0,
            verifier_feedback=all_feedback if all_feedback else None,
            query_id=query_id,
            citations=citations,
            complete=verifier_result.is_sufficient if verifier_result else None,
            notes=[
                {"id": note["id"], "text": note["text"], **({"next_to": True} if "where" in note else {})}
                for note in _notes_of(fitting)
            ],
        )

        self._learn_from_answer(agent_id, memory_mode, result, context_nodes)
        if use_cache and answer_model is None:
            await self._cache_set(result, agent_id, agent_clearance)

        logger.info(
            "query_nl | agent=%s mode=%s swarm=%s iter=%d re_query=%s confidence=%.2f",
            agent_id, memory_mode, is_swarm,
            result.iterations_used, result.re_query_happened, result.confidence_score,
        )
        return result

    async def stream_query_nl(
        self,
        question: str,
        agent_id: str,
        top_k: Optional[int] = None,
        max_clearance: Optional[int] = None,
    ) -> AsyncIterator[str | dict]:
        """
        Streaming swarm-RAG — classic or synaptic routing based on the agent's memory_mode.
        Yields tokens as they arrive; V2 enriches context before streaming.
        """
        import asyncio

        agent_clearance = await self._effective_clearance(agent_id, max_clearance)
        cached = await self._cache_get(question, agent_id, agent_clearance)
        if cached:
            yield cached.answer
            yield {"type": "meta", "query_id": cached.query_id, "citations": cached.citations}
            return

        q_embedding = await self._embedding.embed(question)

        memory_mode, seed_nodes = await asyncio.gather(
            self._get_memory_mode(agent_id),
            self._graph.vector_search(
                embedding=q_embedding, agent_id=agent_id, top_k=top_k or _DEFAULT_TOP_K
            ),
        )
        fitting = await self._what_fits([question], [q_embedding], agent_id, agent_clearance)
        if fitting == []:
            yield NOTHING_STORED
            yield {"type": "meta", "query_id": None, "citations": []}
            return
        # off -> classic retrieval; explicit/implicit -> synaptic (v2) retrieval.
        use_v2 = memory_mode != "off"

        context_nodes: list = []
        source_names: dict = {}
        if use_v2:
            swarm_context, involved_agents = await self.retrieve_swarm_context_v2(
                target_agent_id=agent_id,
                query=question,
                agent_clearance=agent_clearance,
                top_k=top_k,
                cited_order=context_nodes,
                source_names=source_names,
            )
        else:
            swarm_context, involved_agents = await self.retrieve_swarm_context(
                target_agent_id=agent_id,
                query=question,
                agent_clearance=agent_clearance,
                top_k=top_k,
                cited_order=context_nodes,
                source_names=source_names,
            )

        notes = self._note_lines(fitting, context_nodes, source_names.get(agent_id, agent_id))
        if notes:
            swarm_context = "\n".join([*notes, swarm_context])

        if not seed_nodes:
            seed_nodes = await self._graph.search_nodes(
                max_clearance=agent_clearance,
                query=question[:50], agent_id=agent_id, limit=top_k or _DEFAULT_TOP_K
            )

        seed_nodes = [
            n for n in seed_nodes
            if int((n.properties or {}).get("clearance_level", _DEFAULT_CLEARANCE))
            <= agent_clearance
        ]

        subgraph_nodes: dict[str, Node] = {}
        subgraph_edges: dict[str, Edge] = {}
        if seed_nodes:
            expansions = await asyncio.gather(
                *[
                    self._graph.get_subgraph(
                        n.id, depth=1, agent_id=n.agent_id, max_clearance=agent_clearance
                    )
                    for n in seed_nodes
                ],
                return_exceptions=True,
            )
            for exp in expansions:
                if isinstance(exp, Exception):
                    continue
                for n in exp.nodes:
                    this_clearance = int(
                        (n.properties or {}).get("clearance_level", _DEFAULT_CLEARANCE)
                    )
                    if this_clearance <= agent_clearance:
                        subgraph_nodes[n.id] = n
                for e in exp.edges:
                    if use_v2:
                        src = subgraph_nodes.get(e.source_id)
                        if _synaptic_score_py(e.utility_weight, src) < _V2_FORGET_THRESHOLD:
                            continue
                    subgraph_edges[e.id] = e

        valid_node_ids = set(subgraph_nodes.keys())
        subgraph_edges = {
            eid: e for eid, e in subgraph_edges.items()
            if e.source_id in valid_node_ids and e.target_id in valid_node_ids
        }

        subgraph = GraphPayload(
            nodes=list(subgraph_nodes.values()),
            edges=list(subgraph_edges.values()),
        )

        # Light up the touched nodes on the Live Pheromone Stream and boost their
        # ACT-R activation, mirroring the non-streaming query_nl path. The studio
        # queries via /query/stream, so without this the pheromone feed never
        # updates even though the same nodes are retrieved. Fire-and-forget.
        _labels = {nid: getattr(n, "label", "") for nid, n in subgraph_nodes.items() if node_clearance(n) <= 1}

        vector_context = self._build_context(subgraph, context_nodes, await self._described(subgraph_nodes))
        if vector_context and vector_context != "No relevant entities found in the knowledge graph.":
            vector_lines = [
                f"[Source: {source_names.get(agent_id, agent_id)}] - {line.lstrip('• ')}"
                for line in vector_context.splitlines()
                if line.strip()
            ]
            merged_context = swarm_context + "\n" + "\n".join(vector_lines)
        else:
            merged_context = swarm_context

        is_swarm = len(involved_agents) > 1
        full_answer = ""
        served_by = await serving_override(self._graph._driver, agent_id, agent_clearance)
        tokens = self._stream_answer(
            question, merged_context,
            is_swarm=is_swarm,
            v2_mode=use_v2,
            **({"model_override": served_by} if served_by else {}),
        )
        async for token in stream_without_invented_years(tokens, self._said_so(merged_context, question)):
            full_answer += token
            yield token

        citations = await self._cited(agent_id, parse_citations(full_answer, context_nodes))
        query_id = str(uuid.uuid4())
        _boosted = [item["node_id"] for item in citations] or list(valid_node_ids)
        _source_kbs = [agent_id]
        spawn(self._cognitive.boost_nodes(_boosted, _source_kbs))
        spawn(self._publish_pheromone(_boosted, agent_id, _labels))

        result = QueryResult(
            question=question, answer=full_answer, subgraph=subgraph, query_id=query_id, citations=citations
        )
        self._learn_from_answer(agent_id, memory_mode, result, context_nodes)
        await self._cache_set(result, agent_id, agent_clearance)
        yield {"type": "meta", "query_id": query_id, "citations": citations}

    async def query_cypher(self, cypher: str, agent_id: str) -> list[dict]:
        """Execute a raw read-only Cypher query.

        The query is validated against a write-keyword blocklist and then run
        inside a Neo4j **read transaction**. The read transaction is the real
        guarantee: Neo4j rejects any write attempted in a read transaction, so
        a write smuggled past the blocklist (for instance via an APOC
        procedure) fails at the database rather than mutating the graph.
        """
        self._validate_read_only(cypher)

        async def _read(tx):
            result = await tx.run(cypher, agent_id=agent_id)
            return await result.data()

        async with self._graph._driver.session() as session:
            records = await session.execute_read(_read)
        logger.info("query_cypher | agent=%s records=%d", agent_id, len(records))
        return records

    async def traverse(
        self,
        start_node_id: str,
        depth: int,
        relation_filter: Optional[list[str]] = None,
        agent_id: Optional[str] = None,
        as_of: Optional[datetime] = None,
        max_clearance: int = 5,
    ) -> GraphPayload:
        """Walk RELATION edges up to ``depth`` hops from a node.

        With ``agent_id`` the walk stays inside that KB: the start node, every
        edge and every end node must belong to it. ``as_of`` shows the graph as
        it stood then.
        """
        # Neo4j does not allow parameters in variable-length bounds.
        hops = max(1, min(int(depth), 10))
        cypher = f"""
            MATCH path = (start:SpaiderNode {{id: $start_id}})-[rels:RELATION*1..{hops}]-(end:SpaiderNode)
            WHERE ($agent_id IS NULL OR (start.agent_id = $agent_id AND end.agent_id = $agent_id))
              AND all(r IN rels WHERE {edge_visible("r")}
                      AND ($rel_filter IS NULL OR r.relation IN $rel_filter)
                      AND ($agent_id IS NULL OR r.agent_id = $agent_id))
              AND all(x IN nodes(path) WHERE coalesce(x.clearance_level, 1) <= $max_clearance)
            WITH collect(path) AS paths
            WHERE size(paths) > 0
            UNWIND paths AS p UNWIND nodes(p) AS n
            WITH paths, collect(DISTINCT n) AS all_nodes
            UNWIND paths AS p UNWIND relationships(p) AS rel
            RETURN all_nodes, collect(DISTINCT rel) AS all_rels
        """
        async with self._graph._driver.session() as session:
            result = await session.run(
                cypher,
                start_id=start_node_id,
                rel_filter=relation_filter,
                agent_id=agent_id,
                as_of=to_utc_iso(as_of),
                max_clearance=max_clearance,
            )
            record = await result.single()

        if not record:
            return GraphPayload()

        nodes = [GraphService._record_to_node(n) for n in record["all_nodes"]]
        edges = [
            GraphService._record_to_edge(r, r.start_node["id"], r.end_node["id"])
            for r in record["all_rels"]
        ]
        return GraphPayload(nodes=nodes, edges=edges)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_context(
        subgraph: GraphPayload, cited_order: Optional[list] = None, described: frozenset = frozenset()
    ) -> str:
        """Convert a subgraph into a compact text context for the LLM.

        B3 + B4 — Hebbian-aware context assembly. Pre-patch, the [:30]
        node cap and [:5] edge cap operated on insertion-ordered
        collections, ignoring Pillar 1 signals entirely. Now:

          • Nodes are sorted by ``synaptic_score`` (descending) before
            the [:30] cap, so the slice keeps the highest-signal nodes
            rather than the earliest-iteration ones. Default 0 when the
            attribute is absent; today the Node Pydantic model does not
            carry this field, so the sort is a stable no-op until
            upstream propagates the score — the hook is in place.
          • Edges are sorted by ``utility_weight`` (descending) before
            the [:5] per-node cap, so high-Hebbian-weight edges win
            attention. Default 1.0 when missing (the Edge schema
            default), so unweighted edges keep prior behavior.

        Both sorts use Python's ``sorted`` (Timsort, stable) so ties
        preserve the prior insertion order.
        """
        if not subgraph.nodes:
            return "No relevant entities found in the knowledge graph."

        # B4 — order edges by utility_weight per source node so the
        # subsequent [:5] cap inside the node loop keeps the strongest
        # Hebbian-reinforced edges, not arbitrary insertion order.
        # Stable sort: ties preserve the original edge sequence.
        node_label: dict[str, str] = {n.id: n.label for n in subgraph.nodes}

        def _edge_weight(e) -> float:
            # An explicit utility_weight of 0.0 is a real (lowest) weight, not
            # "missing" — so we must NOT use `or 1.0`, which (0.0 being falsy)
            # would clobber it to 1.0 and sort the *weakest* edge to the top.
            # Only None/absent falls back to the Edge schema default of 1.0.
            w = getattr(e, "utility_weight", None)
            return w if w is not None else 1.0

        sorted_edges = sorted(subgraph.edges, key=_edge_weight, reverse=True)
        edge_map: dict[str, list[str]] = {}
        for e in sorted_edges:
            tgt = node_label.get(e.target_id, e.target_id)
            edge_map.setdefault(e.source_id, []).append(f"{e.relation} → {tgt}")

        # B3 — order nodes by synaptic_score before the [:30] cap so the
        # slice retains the highest-signal nodes. Uses getattr with a
        # default of 0 because the Node Pydantic model does not currently
        # declare a `synaptic_score` field — when upstream begins to
        # populate it (either as a model field or via properties) the
        # sort becomes load-bearing automatically with no code change.
        sorted_nodes = sorted(
            subgraph.nodes,
            key=lambda n: (
                getattr(n, "synaptic_score", None)
                or (n.properties or {}).get("synaptic_score", 0)
                or 0
            ),
            reverse=True,
        )

        lines: list[str] = []
        for node in sorted_nodes[:_CONTEXT_MAX_NODES]:
            props = node.properties or {}
            desc = "" if node.id in described else node.description or props.get("description", "")
            if desc and len(desc) > MAX_SOURCE_TEXT_CHARS:
                desc = desc[:MAX_SOURCE_TEXT_CHARS] + "..."
            # The raw extracted fact frequently carries the answer itself
            # ("Olivia (CTO) confirmed launch-readiness review") — a node whose
            # description is a generic gloss is useless to synthesis without
            # it. Bounded like description (token economics).
            source_text = props.get("source_text", "") or ""
            if source_text == desc:
                source_text = ""
            elif len(source_text) > MAX_SOURCE_TEXT_CHARS:
                source_text = source_text[:MAX_SOURCE_TEXT_CHARS] + "..."
            rels = "; ".join(edge_map.get(node.id, [])[:5])
            tag = ""
            if cited_order is not None:
                cited_order.append(node)
                tag = f"[n{len(cited_order)}] "
            line = f"• {tag}{node.label} ({node.type})"
            if desc:
                line += f": {desc}"
            if source_text:
                line += f' — "{source_text}"'
            if rels:
                line += f" | {rels}"
            lines.append(line)

        return "\n".join(lines)

    @staticmethod
    def _build_system_prompt(is_swarm: bool, *, v2_mode: bool = False) -> str:
        v2_addendum = (
            "\n\nThis context was retrieved via the V2 Cognitive Graph engine. "
            "Facts marked with [Strength: X.X] have been historically validated "
            "through repeated successful query cycles — treat them as highly reliable. "
            "Unmarked facts are valid but have less validation history."
        ) if v2_mode else ""

        citation_rule = (
            " Evidence lines start with a tag such as [n3]. Put the tag of the line you used "
            "right after each claim. Cite only tags that appear in the context."
            " Use only what these lines say. You may recognise a name: whatever you know about it from elsewhere "
            "does not belong in the answer. Give names, numbers and dates exactly as they stand. If a line says "
            "June 28, answer June 28 and do not add a year. A date marked as written says when a line was stored. "
            "It is not part of what the line says. If the lines mention something but do not say what it is, say "
            "what they do say about it."
        )
        if is_swarm:
            return (
                "You answer from the knowledge of a primary agent and the agents connected to it. "
                "Each context line names its origin as [Source: ...]. When you use a line, say "
                "which source it came from. Be precise and factual. If the context does not "
                "contain the answer, say so."
                + citation_rule
                + v2_addendum
            )
        return (
            "You are a knowledge graph assistant. "
            "Answer the user's question using only the graph data below. "
            "For simple factoid questions (who/what/when/how much), lead with "
            "the bare answer — the entity, date, number, or short phrase — "
            "before any qualification. "
            "For comparison or multi-hop questions (older/younger, more/less, "
            "higher/lower, or anything that requires combining two or more "
            "facts), first state the relevant facts and reason through them "
            "step by step, THEN give the conclusion — never assert a "
            "comparison you have not derived from the data. "
            "Check the Relationships section: the answer "
            "is often the node connected to the question's subject. "
            "Attribute a role, title, or attribute to a person or thing ONLY "
            "when a fact explicitly states it. Never infer a role from an "
            "entity merely appearing in the context. For a single-valued "
            "attribute (a company's current CEO, a headquarters), name only the "
            "one the facts support, not every candidate entity. "
            "Be factual. If the data doesn't contain the answer, say so."
            + citation_rule
            + v2_addendum
        )

    async def _verify_evidence(
        self, question: str, context_text: str, mode: str = "sufficiency"
    ) -> VerifierResult:
        """Call the LLM to assess context — sufficiency mode (default) or validator mode.

        Two prompt modes, same ``VerifierResult`` schema:

        - ``"sufficiency"`` (default, used by the agentic-QA loop):
          asks whether the accumulated context contains enough information
          to answer the question; returns ``is_sufficient`` + a re-query
          string when not. Used to drive iterative retrieval.

        - ``"validator"`` (used by the synthesis ensemble's Best-of-N
          ranking): scores a proposed answer adversarially — high
          confidence ONLY for verifiably-grounded answers, sharp drops
          for hallucinations, drift, or contradictions. The 1536d OpenAI
          embeddings make baseline retrieval highly accurate, so the
          validator's role is no longer to second-guess retrieval; it's
          to catch synthesis-stage failure modes.

        Uses ``response_format={"type": "json_object"}`` so the provider
        returns a JSON blob, then parses it strictly via
        ``VerifierResult.model_validate_json`` — raw ``json.loads`` is never
        called, satisfying the Pydantic structured-output guardrail.

        On any LLM or parse failure the method returns a safe default with
        ``is_sufficient=True`` to prevent infinite re-query loops.
        """
        if mode == "validator":
            # Adversarial critic for ensemble ranking. The 1536d embeddings
            # make the retrieved context highly accurate by default, so the
            # validator's job is to detect synthesis failures — hallucination,
            # factual drift, logical contradiction — not to second-guess the
            # baseline retrieval. Confidence stays HIGH unless a specific
            # failure is detected and named.
            system_prompt = (
                "You are an adversarial answer Validator for a knowledge-graph QA system. "
                "A proposed answer follows the context, separated by '---'. "
                "Score it strictly. "
                "The retrieved context is the ground truth — do not second-guess it. "
                "Your sole job is to detect synthesis-stage failures.\n\n"
                "Confidence rubric (be hyper-critical):\n"
                "  • 0.90-1.00 — every claim in the proposed answer is directly supported by the context, "
                "the answer is specific (named entities, numbers, dates), and no detail is invented.\n"
                "  • 0.50-0.89 — answer is plausible and mostly grounded but introduces hedging, "
                "over-broad summarisation, or generic phrasing that loses specificity (FACTUAL DRIFT).\n"
                "  • 0.20-0.49 — answer makes at least one claim NOT supported by the context (HALLUCINATION).\n"
                "  • 0.00-0.19 — answer directly contradicts the context (LOGICAL CONTRADICTION), "
                "or omits an unambiguous multi-hop connection the context makes explicit.\n\n"
                "Set is_sufficient=true when confidence ≥ 0.50, false otherwise. "
                "Use missing_information_categories to name the SPECIFIC failure detected "
                "('hallucinated_claim:<claim>', 'drift:over_broad', 'contradiction:<detail>', "
                "'missing_hop:<entity>'). Leave the list empty when no failure is detected. "
                "Set next_search_query=null — the validator never triggers re-retrieval.\n\n"
                "Respond ONLY with a valid JSON object matching this schema:\n"
                '{"is_sufficient": <bool>, "confidence": <float 0.0-1.0>, '
                '"missing_information_categories": [<str>, ...], '
                '"next_search_query": null}'
            )
            user_content = (
                f"Question: {question}\n\n"
                f"Context and Proposed Answer:\n{context_text}\n\n"
                "Score the proposed answer per the rubric. "
                "Default to a high score; only deduct when you can name a specific failure."
            )
        else:
            system_prompt = (
                "You are an evidence sufficiency verifier for a knowledge-graph QA system. "
                "Assess whether the provided context is sufficient to answer the question accurately. "
                "Respond ONLY with a valid JSON object that exactly matches this schema:\n"
                '{"is_sufficient": <bool>, "confidence": <float 0.0-1.0>, '
                '"missing_information_categories": [<str>, ...], '
                '"next_search_query": <str or null>}\n'
                "Judge two things separately.\n"
                "confidence: how clearly the context states something about what the question asks. "
                "0.9-1.0 when a fact is plainly about it, ALSO when that fact answers only a part of the question; "
                "about 0.5 when the facts are only loosely related; 0.0-0.2 when nothing is about it.\n"
                "is_sufficient: true only when nothing that was asked is missing. A right fact that leaves "
                "something open has a HIGH confidence and is_sufficient=false; name what is missing.\n"
                'Example: asked "How do we deploy the shop?", the context says "We deploy the shop with Heroku." '
                "That is right and on topic, so confidence 0.95, and the steps are missing, so is_sufficient=false.\n"
                "Set next_search_query to a targeted query string only when is_sufficient is false."
            )
            user_content = (
                f"Question: {question}\n\n"
                f"Context:\n{context_text}\n\n"
                "Is this context sufficient to answer the question? "
                "If not, list the missing information categories and provide a targeted "
                "search query that would surface the missing facts."
            )

        call_kwargs: dict = dict(
            model=settings.litellm_fast_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            temperature=0.0,
            max_tokens=256,
            response_format={"type": "json_object"},
            request_timeout=10,
        )
        if settings.llm_base_url:
            call_kwargs["api_base"] = settings.llm_base_url
        if settings.llm_api_key:
            call_kwargs["api_key"] = settings.llm_api_key

        try:
            response = await acompletion_with_retry(**call_kwargs)
            content = response.choices[0].message.content or ""
            # Strictly parsed via Pydantic — never raw json.loads
            return VerifierResult.model_validate_json(content)
        except Exception as exc:
            logger.warning(
                "_verify_evidence LLM call failed (%s) — treating context as sufficient",
                exc,
            )
            # Safe fallback: break the loop rather than spin indefinitely
            return VerifierResult(
                is_sufficient=True,
                confidence=0.5,
                missing_information_categories=[],
                next_search_query=None,
            )

    async def _extract_direct_answer(
        self, question: str, answer: str,
    ) -> Optional[str]:
        """Reduce a prose answer to its bare answer span for factoid questions.

        Factoid answers ("who/what/when/how much/which …") are graded against a
        terse gold string ("Olivia", "headcount freeze", "$90k"), but synthesis
        produces grounded-but-wordy prose ("No additional hiring in Q2;
        headcount freeze pending Series B close") — semantically correct yet
        penalised by token-overlap metrics. This isolates the minimal span,
        in the source's own words, so callers wanting just the fact don't
        re-trim it.

        Skips when the answer already looks terse, is a refusal, or the
        question is open-ended. One cheap, bounded LLM call; fail-safe (returns
        None, never raises, so the prose answer is always available).
        """
        a = (answer or "").strip()
        if not a or len(a.split()) <= 4:
            return None  # already terse — nothing to trim
        if not _FACTOID_RE.match(question.strip().lower()):
            return None  # open-ended question — a single span is meaningless
        low = a.lower()
        if low.startswith(("i don't", "the data", "no information", "not ", "unknown")):
            return None  # refusal — no span to extract

        prompt = (
            "Extract the single minimal answer to the question from the passage "
            "below — the bare entity, name, date, number, or short phrase, using "
            "the passage's own wording. No preamble, no punctuation beyond what's "
            "part of the answer, no explanation. If the passage does not answer "
            "the question, reply exactly: NONE.\n\n"
            f"Question: {question}\n\nPassage: {a}\n\nAnswer:"
        )
        call_kwargs: dict = dict(
            model=settings.litellm_fast_model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=40,
        )
        if settings.llm_base_url:
            call_kwargs["api_base"] = settings.llm_base_url
        if settings.llm_api_key:
            call_kwargs["api_key"] = settings.llm_api_key
        try:
            resp = await acompletion_with_retry(**call_kwargs)
            span = (resp.choices[0].message.content or "").strip().strip('"')
        except Exception as exc:
            logger.warning("direct-answer extraction failed (prose answer kept): %s", exc)
            return None
        if not span or span.upper() == "NONE" or len(span) > 200:
            return None
        return span

    async def _answer_with_context(
        self,
        question: str,
        context: str,
        *,
        is_swarm: bool = False,
        v2_mode: bool = False,
        model_override: Optional[dict] = None,
    ) -> str:
        """Single or Best-of-N ensemble synthesis (V1/V2-aware).

        Fast path (synthesis_ensemble_n == 1, default):
            One deterministic LLM call — identical to the original behaviour,
            zero ensemble overhead.

        Ensemble path (synthesis_ensemble_n > 1):
            1. Generate N candidate answers in parallel at
               synthesis_ensemble_temperature (higher temp → more diversity).
            2. Filter out any Exception objects captured by return_exceptions=True
               so a single flaky API call never aborts the whole gather.
            3. Verify each valid candidate in parallel by appending it to the
               context and calling _verify_evidence — the verifier's confidence
               score acts as the ranking signal.
            4. Return the candidate with the highest confidence_score.
        """
        import asyncio

        base_kwargs: dict = dict(
            model=settings.litellm_model,
            messages=[
                {
                    "role": "system",
                    "content": self._build_system_prompt(is_swarm, v2_mode=v2_mode),
                },
                {
                    "role": "user",
                    "content": f"Graph data:\n{context}\n\nQuestion: {question}",
                },
            ],
            max_tokens=512,
            request_timeout=20,
        )
        if settings.llm_base_url:
            base_kwargs["api_base"] = settings.llm_base_url
        if settings.llm_api_key:
            base_kwargs["api_key"] = settings.llm_api_key
        if model_override:
            base_kwargs.pop("api_base", None)
            base_kwargs.update(model_override)

        # ── Fast path: N=1 (default — zero ensemble overhead) ────────────────
        if settings.synthesis_ensemble_n <= 1:
            response = await acompletion_with_retry(**base_kwargs, temperature=0.0)
            return response.choices[0].message.content or "No answer available."

        # ── Ensemble path: Best-of-N generation → verifier ranking ───────────
        n = settings.synthesis_ensemble_n
        ensemble_kwargs = {**base_kwargs, "temperature": settings.synthesis_ensemble_temperature}

        # Step 1: Generate N candidates in parallel.
        # return_exceptions=True: a 502 / rate-limit on one call is captured as
        # an Exception value rather than propagating and cancelling the others.
        raw_results = await asyncio.gather(
            *[acompletion_with_retry(**ensemble_kwargs) for _ in range(n)],
            return_exceptions=True,
        )

        valid_candidates: list[str] = []
        for res in raw_results:
            if isinstance(res, Exception):
                logger.warning(
                    "_answer_with_context ensemble | generation call failed: %s", res
                )
                continue
            text = (res.choices[0].message.content or "").strip()
            if text:
                valid_candidates.append(text)

        if not valid_candidates:
            raise RuntimeError(
                f"Synthesis ensemble: all {n} generation calls failed — "
                "no valid candidates to rank."
            )

        # Step 2: Verify each valid candidate in parallel via the Validator-mode
        # prompt — adversarial critic that defaults to a HIGH score unless it
        # detects a specific synthesis failure (hallucination, drift,
        # contradiction). Stops the ensemble from overriding accurate baseline
        # retrieval with hedged or invented answers on the 1536d embedding
        # stack. The "sufficiency" mode is reserved for the agentic-QA loop.
        async def _verify_candidate(candidate: str) -> tuple[str, VerifierResult]:
            augmented_context = context + "\n\n---\nProposed Answer:\n" + candidate
            result = await self._verify_evidence(
                question, augmented_context, mode="validator"
            )
            return candidate, result

        verify_results = await asyncio.gather(
            *[_verify_candidate(c) for c in valid_candidates],
            return_exceptions=True,
        )

        ranked: list[tuple[str, float]] = []
        for vr in verify_results:
            if isinstance(vr, Exception):
                logger.warning(
                    "_answer_with_context ensemble | verification call failed: %s", vr
                )
                continue
            candidate_text, verifier = vr
            ranked.append((candidate_text, float(verifier.confidence)))

        if not ranked:
            # All verifications failed — surface first valid candidate rather than crash.
            logger.warning(
                "_answer_with_context ensemble | all verifications failed, "
                "returning first valid candidate as fallback"
            )
            return valid_candidates[0]

        # Step 3: Return the highest-confidence candidate.
        best_answer, best_score = max(ranked, key=lambda x: x[1])
        logger.info(
            "_answer_with_context ensemble | n=%d valid=%d ranked=%d best_confidence=%.2f",
            n, len(valid_candidates), len(ranked), best_score,
        )
        return best_answer

    async def _stream_answer(
        self,
        question: str,
        context: str,
        *,
        is_swarm: bool = False,
        v2_mode: bool = False,
        model_override: Optional[dict] = None,
    ) -> AsyncIterator[str]:
        """Streaming LLM call — yields tokens as they arrive (V1/V2-aware)."""
        call_kwargs: dict = dict(
            model=settings.litellm_model,
            messages=[
                {
                    "role": "system",
                    "content": self._build_system_prompt(is_swarm, v2_mode=v2_mode),
                },
                {
                    "role": "user",
                    "content": f"Graph data:\n{context}\n\nQuestion: {question}",
                },
            ],
            temperature=0.0,
            max_tokens=512,
            stream=True,
            request_timeout=20,
        )
        if settings.llm_base_url:
            call_kwargs["api_base"] = settings.llm_base_url
        if settings.llm_api_key:
            call_kwargs["api_key"] = settings.llm_api_key
        if model_override:
            call_kwargs.pop("api_base", None)
            call_kwargs.update(model_override)

        response = await acompletion_with_retry(**call_kwargs)
        async for chunk in response:
            token = chunk.choices[0].delta.content or ""
            if token:
                yield token

    def _validate_read_only(self, cypher: str) -> None:
        match = _WRITE_KEYWORDS.search(cypher)
        if match:
            raise ValueError(
                f"Write operation '{match.group()}' is not permitted. "
                "Only read-only queries are allowed."
            )

    @staticmethod
    def _records_to_subgraph(records: list[dict]) -> GraphPayload:
        nodes: list[Node] = []
        seen: set[str] = set()
        for rec in records:
            for val in rec.values():
                if isinstance(val, dict) and "id" in val and "label" in val:
                    nid = val["id"]
                    if nid not in seen:
                        nodes.append(Node(
                            id=nid,
                            label=val.get("label", ""),
                            type=val.get("type", "Other"),
                            properties={k: v for k, v in val.items()
                                        if k not in ("id", "label", "type", "embedding")},
                        ))
                        seen.add(nid)
        return GraphPayload(nodes=nodes, edges=[])
