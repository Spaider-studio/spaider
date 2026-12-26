"""
SpAIder as an MCP **server** (Phase 3 of the workflow plan).

This is the opposite direction of the MCP **client** that already lives in
``app/connectors/mcp_connector.py``: that one *pulls* resources from external
MCP servers into SpAIder's graph. *This* module *exposes* SpAIder over MCP so
any MCP client (Claude Code in particular) can use it as durable, agent-scoped
memory.

Architecture
------------
- Mounted under ``/api/v1/mcp`` in ``app/main.py`` (and ``app/mcp_standalone.py``).
- A single **Streamable HTTP** endpoint (the modern MCP transport): clients POST
  JSON-RPC to ``/api/v1/mcp`` and may open a GET stream on the same URL. Served
  by ``StreamableHTTPSessionManager`` in stateless mode.
- Auth is HTTP-layer: every request must carry
  ``Authorization: Bearer <api-key>``. The key resolves to a principal, whose
  default knowledge base is the namespace every tool operates in.
  The agent_id is then bound to a ``contextvars.ContextVar`` so the per-tool
  handlers can read it without leaking it through the MCP message envelope.
- The session manager's ``run()`` context must be entered in the host app's
  lifespan (done in ``app.main`` and ``app.mcp_standalone``).
- Same process as the main FastAPI app — reuses ``QueryService``,
  ``GraphService`` and the identity service. No new datastore.

Tools exposed (read-only first per the plan's cut-point — ``spaider.ingest_fact``
ships in a follow-up)::

    spaider.query(question, top_k=10)
        Wraps QueryService.query_nl; returns the LLM answer and a brief
        subgraph summary.

    spaider.list_recent(limit=10)
        Lists the most recently-created SpaiderNodes for the calling agent
        — useful for a "what did we last talk about?" session-start probe.

Per-developer setup
-------------------
1. Create a ``dev-{username}`` agent::

       POST /api/v1/agents  {"name": "dev-{username}", ...}

   Capture the returned ``api_key``.

2. Add the server to your Claude Code user config ``~/.claude.json`` (or run
   ``spaider mcp install``, which does it without putting the key on a command line)::

       {
         "mcpServers": {
           "spaider": {
             "type":    "http",
             "url":     "http://localhost:8000/api/v1/mcp",
             "headers": {"Authorization": "Bearer sk-..."}
           }
         }
       }

3. In a session, invoke the tools by name (``spaider.query``, etc.). All
   reads are scoped to the agent the API key resolves to — different
   developers see different graphs.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
import uuid
from dataclasses import replace
from typing import Any, Mapping, Optional

import mcp.types as mcp_types
from fastapi import HTTPException
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from app.config import settings
from app.core.authorship import Author, author_for
from app.core.authz import Action, Principal, authorize, resolve_token
from app.core.relevance import Question
from app.core.review_mode import ReviewMode, get_review_mode
from app.core.secret_guard import find_secret, refuse_secrets
from app.lib.outage import Outage, outage
from app.services.embedding_service import EmbeddingService
from app.services.episode_store import EpisodeInput, EpisodeStore
from app.services.graph_service import GraphService, get_graph_service
from app.services.ingest_pipeline import fire_replay_event
from app.services.provenance import for_an_agent, in_words, origins
from app.services.query_service import QueryService
from app.services.recall_service import RecallQuery, RecallService
from app.services.review_service import Draft, ReviewService, episodes_draft, propose, text_draft
from app.services.sleep_service import SleepBusy, SleepOrchestrator, latest_report

logger = logging.getLogger(__name__)

# Per-request agent_id binding. Set in the ASGI auth wrapper after the bearer
# token is verified, read inside the tool callbacks. ContextVar (not a global)
# so concurrent requests don't trample each other's identity.
_AGENT_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "spaider_mcp_agent_id", default=None,
)
_CLIENT: contextvars.ContextVar[str] = contextvars.ContextVar("spaider_mcp_client", default="mcp")
_PRINCIPAL: contextvars.ContextVar[Optional[Principal]] = contextvars.ContextVar(
    "spaider_mcp_principal", default=None,
)
_WRITE_TOOLS = frozenset({"spaider.ingest_fact", "spaider.feedback", "spaider.remember"})
_MANAGE_TOOLS = frozenset({"spaider.compact"})


# ---------------------------------------------------------------------------
# Tool registration on a single MCP Server instance
# ---------------------------------------------------------------------------

# The MCP Server is constructed at the bottom of this module (mcp 2.x takes its
# tool handlers as constructor callbacks, so they must be defined first).

# Lazy singletons — same pattern as the rest of app/api/v1.
_query_service: Optional[QueryService] = None
_graph_service: Optional[GraphService] = None


def _get_graph_service() -> GraphService:
    return _graph_service or get_graph_service()


def _get_query_service() -> QueryService:
    global _query_service
    graph = _get_graph_service()
    if _query_service is None or _query_service._graph is not graph:
        _query_service = QueryService(graph_service=graph)
    return _query_service



async def list_tools() -> list[mcp_types.Tool]:
    """Tool catalogue. Read tools (`spaider.query`, `spaider.list_recent`)
    plus the write tool (`spaider.ingest_fact`)."""
    return [
        mcp_types.Tool(
            name="spaider.query",
            description=(
                "Ask SpAIder a question. Searches the calling agent's knowledge and returns "
                "an answer with the facts it rests on. `Confidence` says how clearly these facts "
                "are about the question, `Complete: no` that the search did not find a part of it."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "Natural-language question.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Optional retrieval depth (default 10).",
                        "default": 10,
                    },
                },
                "required": ["question"],
            },
        ),
        mcp_types.Tool(
            name="spaider.list_recent",
            description=(
                "List the most recently created SpaiderNodes belonging to the "
                "calling agent. Useful as a session-start probe to recall "
                "prior context."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of nodes to return (default 10).",
                        "default": 10,
                    },
                },
            },
        ),
        mcp_types.Tool(
            name="spaider.ingest_fact",
            description=(
                "Store a fact for future sessions and for everyone who shares this memory: a "
                "decision, a preference, how something is done. Keep the user's words. Add only what "
                "a reader without this conversation needs to understand it, and nothing you were not "
                "told: no guesses about which project it belongs to. Leave out local paths, session "
                "details, secrets, and SpAIder itself, unless the fact is about SpAIder."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": (
                            "One or two plain sentences, as close to what was said as "
                            "possible. Said: 'we deploy the shop with Heroku'. Store: 'We "
                            "deploy the shop with Heroku.'"
                        ),
                    },
                    "source": {
                        "type": "string",
                        "description": (
                            "Where the fact comes from, if not from this "
                            "conversation. Defaults to the name of your client."
                        ),
                    },
                    "metadata": {
                        "type": "object",
                        "description": (
                            "Optional free-form dict attached to the ingest "
                            "request — surfaced to downstream services."
                        ),
                        "additionalProperties": True,
                    },
                },
                "required": ["text"],
            },
        ),
        mcp_types.Tool(
            name="spaider.feedback",
            description=(
                "Say whether facts from `spaider.query` were right. `success: true` when they "
                "were right and about the question, also if they answered only a part of it. "
                "`success: false` only when a fact is wrong, outdated or misleading: that makes "
                "it weaker for everyone and teaches a lesson from it. Something missing is not a "
                "failure. When in doubt, do not call this."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "used_node_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Node IDs from a recent `spaider.query` "
                            "response (machine-readable trailer "
                            "`Node IDs (for feedback): id1, id2, ...`)."
                        ),
                        "minItems": 1,
                    },
                    "success": {
                        "type": "boolean",
                        "description": (
                            "True: right and on topic, complete or not. False: wrong, "
                            "outdated or misleading. Not for incomplete answers."
                        ),
                    },
                    "rationale": {
                        "type": "string",
                        "description": (
                            "Optional one-sentence note for log analysis. "
                            "Not stored on edges; only logged."
                        ),
                    },
                },
                "required": ["used_node_ids", "success"],
            },
        ),
        mcp_types.Tool(
            name="spaider.remember",
            description=(
                "Store an observation immediately, with no LLM call. Use this for "
                "frequent writes; the sleep cycle extracts knowledge later."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "What happened."},
                    "kind": {"type": "string"},
                    "session_id": {"type": "string"},
                    "idempotency_key": {"type": "string", "description": "Makes retries safe."},
                },
                "required": ["content"],
            },
        ),
        mcp_types.Tool(
            name="spaider.recall",
            description=(
                "Search what was said, without a language model. Faster and cheaper than "
                "spaider.query; returns the statements themselves, not an answer. Says so when "
                "nothing stored clearly fits."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                    "federated": {"type": "boolean", "description": "Also search KBs shared with this one."},
                },
                "required": ["query"],
            },
        ),
        mcp_types.Tool(
            name="spaider.sleep_report",
            description=(
                "Read the latest sleep report for this knowledge base (READ-ONLY): "
                "what each consolidation pass did, in counts."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
        mcp_types.Tool(
            name="spaider.compact",
            description=(
                "Fold old episodes into summaries now instead of waiting for the next "
                "sleep cycle. Needs the steward role."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
        mcp_types.Tool(
            name="spaider.status",
            description=(
                "Read the calling agent's memory configuration (READ-ONLY). "
                "Returns its synaptic memory mode (on/off), autonomous "
                "consolidation cadence + last run, and clearance level. These "
                "settings are governed by a human operator in the Studio; this "
                "tool only reports them and cannot change them."
            ),
            inputSchema={"type": "object", "properties": {}},
        ),
    ]


_NOTHING_FITS = (
    "Nothing stored here fits this. That is an answer: do not search again in other words more than once, "
    "and do not guess what the memory might hold."
)

# Where a question and a note say the same in other words, their similarity can be as low as that of things that have
# nothing to do with each other. No limit tells them apart, but whoever asked can.
_NEAREST = (
    "Nothing stored here clearly fits this. These are the nearest, and they may be about something else. Use one only "
    "if it is about your question, and do not search again in other words more than once:\n"
)
_NEAREST_SIMILARITY = 0.25


async def _all_is_reviewed(agent_id: str) -> bool:
    """Whether everything needs an approval. Where editors write directly, theirs is as good as one."""
    return await get_review_mode(_get_graph_service()._driver, agent_id) is ReviewMode.EVERYONE


# A question with a credential in it is answered, but not remembered.
_READ_ONLY = {"query", "question"}


def _refuse_secrets(arguments: dict) -> None:
    try:
        refuse_secrets(*(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
                         for name, value in arguments.items() if name not in _READ_ONLY))
    except HTTPException as exc:
        raise ValueError(exc.detail) from None


def _audit(agent_id: str, principal: Principal, event: str, *, run: Optional[str] = None, **details) -> str:
    """What an agent did, never what it said or read. Returns the id of the run, for the event that ends it."""
    run = run or f"mcp-{uuid.uuid4()}"
    fire_replay_event(run, agent_id, event, {"actor_id": principal.id, "source": _CLIENT.get(), **details})
    return run


def _facts_behind(question: str, result, *, nearest: bool, limit: int = 8) -> list:
    """The facts an answer rests on: those it cites, then others that are about the question."""
    facts = [n for n in (result.subgraph.nodes if result.subgraph else []) if n.type == "FACT" and n.description]
    cited = {item.get("node_id") for item in getattr(result, "citations", None) or []}
    asked = Question(question, [n.description for n in facts])
    scored = [(n.id in cited, asked.covered_by(n.description), n) for n in facts]
    fitting = [item for item in scored if item[0] or item[1] >= settings.recall_min_relevance]
    fitting.sort(key=lambda item: item[:2], reverse=True)
    # The words may differ from the question's. Then the first ones say more than none.
    return [n for *_, n in (fitting or (scored[:3] if nearest else []))][:limit]


async def _hold(agent_id: str, author: Author, draft: Draft) -> list[mcp_types.TextContent]:
    held = (await propose(_get_graph_service()._driver, agent_id, author, [draft]))[0]
    state = "is already waiting" if held["duplicate"] else "now waits"
    text = (
        f"Not stored yet. This statement {state} for a person to review it (proposal {held['id']}).\n"
        "Until someone approves it, no one can recall it, you included. Do not submit it again; "
        "`spaider.status` shows what became of your proposals."
    )
    return [mcp_types.TextContent(type="text", text=text)]


async def _review_status(agent_id: str, principal: Principal) -> str:
    """Whether the caller's writes wait for review, and what became of earlier ones."""
    author = await author_for(principal, agent_id)
    summary = await ReviewService(_get_graph_service()._driver).own_summary(principal, agent_id)
    counts = summary["counts"]
    if not (author.needs_review or counts):
        return ""
    lines = ["", "Your writes: " + ("wait for a person to approve them" if author.needs_review else "stored directly")]
    if counts:
        listed = ", ".join(f"{count} {state.replace('_', ' ')}" for state, count in sorted(counts.items()))
        lines.append(f"Your proposals: {listed}")
    for item in summary["rejected"]:
        lines.append(f"- rejected: {item['text']}" + (f" (reason: {item['reason']})" if item["reason"] else ""))
    return "\n".join(lines)


async def call_tool(name: str, arguments: dict[str, Any]) -> list[mcp_types.TextContent]:
    """Dispatch tool calls. The caller was authenticated in `mcp_app`; each tool
    is authorized here because keys can be read-only on their KB."""
    agent_id = _AGENT_ID.get()
    principal = _PRINCIPAL.get()
    if agent_id is None or principal is None:
        raise ValueError("Tool called without an authenticated caller (auth bug?)")
    required = Action.MANAGE if name in _MANAGE_TOOLS else Action.WRITE if name in _WRITE_TOOLS else Action.READ
    await authorize(principal, agent_id, required)
    _refuse_secrets(arguments)

    if name == "spaider.status":
        graph = _get_graph_service()
        async with graph._driver.session() as session:
            result = await session.run(
                """
                MATCH (a:SystemAgent {agent_id: $aid})
                RETURN coalesce(a.memory_mode, 'on') AS memory_mode,
                       coalesce(a.consolidation_interval_hours, 0) AS interval_hours,
                       toString(a.last_consolidated_at) AS last_consolidated_at,
                       coalesce(a.clearance_level, 1) AS clearance_level
                """,
                aid=agent_id,
            )
            rec = await result.single()
        if rec is None:
            text = f"No SystemAgent record found for agent {agent_id}."
        else:
            hrs = int(rec["interval_hours"])
            cadence = {0: "off", 1: "hourly", 24: "daily", 168: "weekly"}.get(
                hrs, f"every {hrs}h"
            )
            text = (
                f"Agent: {agent_id}\n"
                f"Synaptic memory: {rec['memory_mode']}\n"
                f"Consolidation cadence: {cadence}\n"
                f"Last consolidated: {rec['last_consolidated_at'] or 'never'}\n"
                f"Clearance level: L{int(rec['clearance_level'])}\n"
                "(These settings are managed in the Studio; this tool is read-only.)"
            ) + await _review_status(agent_id, principal)
        return [mcp_types.TextContent(type="text", text=text)]

    if name == "spaider.query":
        question = arguments.get("question")
        if not isinstance(question, str) or not question.strip():
            raise ValueError("`question` is required and must be a non-empty string")
        # Default top_k bumped to 15 (was 10) — for synthesis questions the
        # model needs enough context that the relevant FACT-type nodes
        # actually surface alongside the entity nodes.
        top_k = arguments.get("top_k", 15)
        asked = _audit(agent_id, principal, "query_received", question_length=len(question))
        result = await _get_query_service().query_nl(
            question,
            agent_id,
            top_k=top_k,
            max_clearance=_PRINCIPAL.get().clearance_level if _PRINCIPAL.get() else None,
        )
        nodes = result.subgraph.nodes if result.subgraph else []
        _audit(agent_id, principal, "query_answered", run=asked, nodes_in_result=len(nodes))

        # FACT nodes carry what was said, word for word. The subgraph also holds their
        # neighbours, so only facts that the answer cites or that are about the question are shown.
        notes = list(getattr(result, "notes", None) or [])
        beside = [note for note in notes if note.get("next_to")]
        notes = [note for note in notes if not note.get("next_to")]
        fact_nodes = _facts_behind(question, result, nearest=not notes)
        shown = {n.id for n in fact_nodes}
        linked = {
            end for edge in (result.subgraph.edges if result.subgraph else [])
            for end in (edge.source_id, edge.target_id) if shown & {edge.source_id, edge.target_id}
        }
        entity_nodes = [n for n in nodes if n.type != "FACT" and (n.id in linked or not shown)]

        # Lead with the bare answer span for factoid questions so a caller
        # answering "in as few words as possible" echoes it verbatim instead of
        # re-paraphrasing the prose; the full grounded answer follows for
        # callers that want the explanation.
        sections: list[str] = []
        direct = getattr(result, "direct_answer", None)
        if direct:
            sections.append(f"Direct answer: {direct}")
        sections.append(f"Answer:\n{result.answer}")
        sections.append(
            f"Confidence: {result.confidence_score:.2f}  |  "
            f"Iterations: {result.iterations_used}  |  "
            f"From cache: {result.from_cache}"
        )
        if nodes and getattr(result, "complete", None) is False:
            missing = ", ".join(dict.fromkeys(result.verifier_feedback or []))
            sections.append(
                "Complete: no. The search did not find the rest"
                + (f" ({missing})" if missing else "") + ". Try other words or an exact name. "
                "That does not make these facts wrong."
            )

        if fact_nodes or notes:
            # Cap the per-fact preview so a single huge ingest can't blow
            # past the model's context. 600 chars ≈ 150 tokens, plenty for
            # the facts we ingest in `spaider.ingest_fact` (capped at 50k).
            behind = [*((note["id"], note["text"]) for note in notes), *((n.id, n.description) for n in fact_nodes)]
            known = await origins(_get_graph_service()._driver, agent_id, [item for item, _ in behind])
            reviewed = await _all_is_reviewed(agent_id)
            fact_lines = [
                f"- {text.strip()[:600]}" + (f" [{said}]" if (said := in_words(known.get(item, {}), reviewed)) else "")
                for item, text in behind
            ]
            sections.append("Top supporting facts:\n" + "\n".join(fact_lines))

        if beside:
            sections.append(
                "Written next to these (same source, right before or after):\n"
                + "\n".join(f"- {note['text'].strip()[:600]}" for note in beside)
            )

        entity_summary = ", ".join(
            f"{n.label}({n.type})" for n in entity_nodes[:8]
        ) or "(no supporting entities)"
        sections.append(f"Top supporting entities: {entity_summary}")

        # Machine-parseable trailer. Lets a feedback-loop-aware
        # caller (e.g. the benchmark runner) echo these node IDs back to
        # /api/v1/feedback so Hebbian utility_weight updates fire on every
        # successful query. Strictly additive — clients ignoring this line
        # behave exactly as before. Only the facts above and what they are linked to: a
        # verdict on this answer must not reach facts that had no part in it.
        node_ids = [n.id for n in [*fact_nodes, *entity_nodes] if getattr(n, "id", None)][:50]
        if node_ids:
            sections.append("Node IDs (for feedback): " + ", ".join(node_ids))

        # Machine-parseable backend token line (counts only, no prompt text).
        # The benchmark runner parses this to add SpAIder's server-side
        # grounding spend to the agent-side tokens for a true total cost.
        # Always emitted (0/0 on a cache hit) so the parser never has to
        # special-case its absence.
        _raw_tok = getattr(result, "token_usage", None)
        _tok = _raw_tok if isinstance(_raw_tok, dict) else {}
        sections.append(
            f"Backend tokens: in={int(_tok.get('prompt_tokens', 0))} "
            f"out={int(_tok.get('completion_tokens', 0))}"
        )

        return [mcp_types.TextContent(type="text", text="\n\n".join(sections))]

    if name == "spaider.remember":
        content = arguments.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("`content` is required and must be a non-empty string")
        author = await author_for(principal, agent_id)
        episode = EpisodeInput(
            content=content[:100_000],
            kind=str(arguments.get("kind") or "observation"),
            session_id=arguments.get("session_id"),
            idempotency_key=arguments.get("idempotency_key"),
            source=_CLIENT.get(),
            author=author,
        )
        if author.needs_review:
            return await _hold(agent_id, author, episodes_draft([episode]))
        written = await EpisodeStore(_get_graph_service()._driver).write_batch(agent_id, [episode])
        _audit(agent_id, principal, "note_stored", source=episode.source, text_length=len(episode.content))
        return [mcp_types.TextContent(type="text", text=json.dumps(written[0]))]

    if name == "spaider.recall":
        text = arguments.get("query")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("`query` is required and must be a non-empty string")
        service = RecallService(_get_graph_service()._driver, EmbeddingService().embed)
        query = RecallQuery(
            agent_id=agent_id,
            text=text,
            limit=min(int(arguments.get("limit") or 10), 100),
            clearance=principal.clearance_level,
            federated=bool(arguments.get("federated")),
            provenance=True,
            exact=True,
            neighbours=True,
        )
        results = await service.recall(query)
        said = ""
        if not results:
            nearest = replace(query, limit=min(query.limit, 3), meaning=True, min_similarity=_NEAREST_SIMILARITY)
            results, said = await service.recall(nearest), _NEAREST
        _audit(agent_id, principal, "memory_searched", question_length=len(text), hits=len(results))
        if not results:
            return [mcp_types.TextContent(type="text", text=_NOTHING_FITS)]
        reviewed = await _all_is_reviewed(agent_id)
        results = [for_an_agent(item, reviewed) for item in results]
        return [mcp_types.TextContent(type="text", text=said + json.dumps(results, default=str))]

    if name == "spaider.sleep_report":
        report = await latest_report(_get_graph_service()._driver, agent_id)
        text = json.dumps(report, indent=2) if report else "This knowledge base has not slept yet."
        return [mcp_types.TextContent(type="text", text=text)]

    if name == "spaider.compact":
        try:
            report = await SleepOrchestrator(_get_graph_service()).run(agent_id, passes=("compaction",))
        except SleepBusy:
            raise ValueError("This knowledge base is already sleeping; try again shortly.")
        return [mcp_types.TextContent(type="text", text=json.dumps(report["passes"]["compaction"]))]

    if name == "spaider.ingest_fact":
        text = arguments.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("`text` is required and must be a non-empty string")
        # Reasonable upper bound — bigger payloads should go through
        # `/api/v1/ingest/file` etc. instead.
        if len(text) > 50_000:
            raise ValueError("`text` must be <= 50_000 characters")
        source = arguments.get("source") or _CLIENT.get()
        if not isinstance(source, str):
            raise ValueError("`source` must be a string when provided")
        metadata = arguments.get("metadata")
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("`metadata` must be an object when provided")

        author = await author_for(principal, agent_id)
        if author.needs_review:
            return await _hold(agent_id, author, text_draft(text, source))

        # Late-import the ingest endpoint module to avoid a circular import
        # at module load time (ingest.py imports a lot of services).
        from app.api.v1 import ingest as _ingest_module
        from app.models.requests import IngestRequest

        request_obj = IngestRequest(
            text=text,
            agent_id=agent_id,
            source=source,
            metadata=metadata,
        )
        # MCP has already authenticated this session and pinned agent_id, so the
        # REST handler's IDOR check is a matching no-op — pass the identity through.
        result = await _ingest_module.ingest_text_sync(request_obj, auth=principal)
        body = (
            f"Ingested under agent {agent_id}.\n"
            f"Nodes: {result.nodes_created} created / {result.nodes_merged} merged\n"
            f"Edges: {result.edges_created} created / {result.edges_merged} merged\n"
            f"Latency: {result.latency_ms:.1f} ms"
        )
        return [mcp_types.TextContent(type="text", text=body)]

    if name == "spaider.list_recent":
        limit = int(arguments.get("limit", 10))
        if limit < 1 or limit > 200:
            raise ValueError("`limit` must be between 1 and 200")
        cypher = (
            "MATCH (n:SpaiderNode {agent_id: $agent_id}) "
            f"WHERE n.created_at IS NOT NULL AND coalesce(n.clearance_level, 1) <= {int(principal.clearance_level)} "
            "AND NOT coalesce(n.superseded, false) AND coalesce(n.status, 'active') = 'active' "
            "RETURN n.label AS label, n.type AS type, n.created_at AS created_at "
            "ORDER BY n.created_at DESC "
            f"LIMIT {limit}"
        )
        rows = await _get_query_service().query_cypher(cypher, agent_id)
        if not rows:
            return [mcp_types.TextContent(type="text", text="(no nodes yet)")]
        lines = [
            f"- {row.get('label', '?')} [{row.get('type', '?')}]  "
            f"({row.get('created_at', '?')})"
            for row in rows
        ]
        return [mcp_types.TextContent(type="text", text="\n".join(lines))]

    if name == "spaider.feedback":
        # Hebbian feedback from a Claude Code session, mirroring
        # what the benchmark runner does. Synchronous (we await the
        # Cypher write) so the caller gets confirmation rather than a fire-
        # and-forget 202.
        used_node_ids = arguments.get("used_node_ids")
        if not isinstance(used_node_ids, list) or not used_node_ids:
            raise ValueError(
                "`used_node_ids` is required and must be a non-empty array"
            )
        if not all(isinstance(nid, str) and nid for nid in used_node_ids):
            raise ValueError("`used_node_ids` must contain only non-empty strings")
        # Defensive cap matching the REST endpoint's pydantic dedup behaviour.
        if len(used_node_ids) > 200:
            raise ValueError("`used_node_ids` must contain at most 200 IDs")
        # De-duplicate while preserving insertion order — same as the
        # validator on `FeedbackPayload.used_node_ids`.
        seen: set[str] = set()
        used_node_ids = [
            x for x in used_node_ids if not (x in seen or seen.add(x))
        ]
        success = arguments.get("success")
        if not isinstance(success, bool):
            raise ValueError("`success` is required and must be a boolean")
        rationale = arguments.get("rationale")
        if rationale is not None and not isinstance(rationale, str):
            raise ValueError("`rationale` must be a string when provided")

        # Late-import to avoid a circular at module load.
        import uuid as _uuid
        from datetime import datetime as _dt
        from datetime import timezone as _tz

        from app.api.v1 import feedback as _feedback_module

        query_id = str(_uuid.uuid4())
        await _feedback_module._apply_hebbian_update(
            query_id=query_id,
            node_ids=used_node_ids,
            success=success,
            received_at=_dt.now(_tz.utc).isoformat(),
            agent_id=agent_id,
        )
        body = (
            f"Feedback applied for agent {agent_id}.\n"
            f"Direction: {'↑ +0.1 (success)' if success else '↓ -0.1 (failure)'}\n"
            f"Nodes touched: {len(used_node_ids)} (every RELATION edge between "
            f"them was nudged within [0.1, 2.0]).\n"
            f"query_id: {query_id}"
        )
        if rationale:
            body += f"\nrationale: {rationale}"
        return [mcp_types.TextContent(type="text", text=body)]

    raise ValueError(f"Unknown tool: {name!r}")


# ---------------------------------------------------------------------------
# MCP 2.x server construction.
#
# mcp 2.0 removed the @server.list_tools()/@server.call_tool() decorators in
# favour of constructor callbacks. These thin adapters keep the tool logic above
# untouched — list_tools() still returns list[Tool] and call_tool(name, args)
# still returns list[TextContent] — and wrap them in the v2 result types,
# reading name/arguments off CallToolRequestParams. A raised error inside a tool
# is returned as an error result (v1 behaviour) rather than a JSON-RPC error, so
# clients keep getting a readable message instead of a transport failure.
# ---------------------------------------------------------------------------


async def _on_list_tools(
    ctx, params: "mcp_types.PaginatedRequestParams | None" = None
) -> mcp_types.ListToolsResult:
    # mcp 2.2.0 invokes list-tools handlers with (context, params); earlier 2.x
    # passed only the context. Accept both so the handler matches whatever the
    # installed SDK dispatches (params is unused — the tool set is static).
    return mcp_types.ListToolsResult(tools=await list_tools())


# Libraries and browsers, not the program someone works with.
_NOT_A_CLIENT = re.compile(
    r"^(node|node-fetch|undici|axios|got|bun|deno|mozilla|python|python-httpx|httpx|python-requests|aiohttp"
    r"|python-urllib|go-http-client|okhttp|reqwest|curl|mcp|mcp-remote)$"
)


def _client_name(client_info: Any, headers: Mapping[str, str]) -> str:
    """Which program is writing, as far as it says: ``claude-code``, ``cursor``, or ``mcp`` if it does not.

    Newer clients name themselves with every call. For the others `spaider mcp install` adds a
    header, and some name themselves in the User-Agent. All of it is a claim, not a proof.
    """
    named = getattr(client_info, "name", None)
    agent = re.split(r"[/ (]", headers.get("user-agent") or "", maxsplit=1)[0]
    for candidate in (named, headers.get("x-spaider-client"), agent):
        name = re.sub(r"[^a-z0-9._]+", "-", str(candidate or "").lower()).strip("-")[:40]
        if find_secret(str(candidate or "")):
            continue
        if name and not _NOT_A_CLIENT.match(name):
            return name
    return "mcp"


async def _on_call_tool(
    ctx, params: mcp_types.CallToolRequestParams
) -> mcp_types.CallToolResult:
    initialized = getattr(getattr(ctx, "session", None), "client_params", None)
    _CLIENT.set(_client_name(
        getattr(initialized, "client_info", None),
        getattr(getattr(ctx, "request", None), "headers", None) or {},
    ))
    try:
        content = await call_tool(params.name, params.arguments or {})
        return mcp_types.CallToolResult(content=content)
    except Exception as exc:  # noqa: BLE001 — surface as a tool error, not a crash
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=f"Error: {outage(exc) or exc}")],
            isError=True,
        )


_RESOURCE_KINDS = {"skills": "SKILL", "lessons": "LESSON"}


def _resource_scope() -> tuple[str, int]:
    agent_id, principal = _AGENT_ID.get(), _PRINCIPAL.get()
    if agent_id is None or principal is None:
        raise ValueError("Not authenticated.")
    return agent_id, principal.clearance_level


async def _on_list_resources(ctx, params=None) -> mcp_types.ListResourcesResult:
    """Skills and lessons this caller may read. Listing them costs no LLM call."""
    agent_id, clearance = _resource_scope()
    await authorize(_PRINCIPAL.get(), agent_id, Action.READ)
    folders = {node_type: folder for folder, node_type in _RESOURCE_KINDS.items()}
    async with _get_graph_service()._driver.session() as session:
        result = await session.run(
            """
            MATCH (n:SpaiderNode {agent_id: $kb})
            WHERE n.type IN ['SKILL', 'LESSON'] AND coalesce(n.clearance_level, 1) <= $clearance
              AND coalesce(n.status, 'active') = 'active'
            RETURN n.id AS id, n.type AS type, n.label AS label
            ORDER BY n.updated_at DESC LIMIT 200
            """,
            kb=agent_id,
            clearance=clearance,
        )
        resources = [
            mcp_types.Resource(
                name=record["label"],
                uri=f"spaider://{folders[record['type']]}/{record['id']}",
                mime_type="text/plain",
            )
            async for record in result
        ]
    return mcp_types.ListResourcesResult(resources=resources)


async def read_resource(uri: str) -> str:
    agent_id, clearance = _resource_scope()
    await authorize(_PRINCIPAL.get(), agent_id, Action.READ)
    match = re.fullmatch(r"spaider://(skills|lessons)/([\w.-]+)", str(uri))
    if match is None:
        raise ValueError("Unknown resource.")
    async with _get_graph_service()._driver.session() as session:
        record = await (
            await session.run(
                """
                MATCH (n:SpaiderNode {id: $id, agent_id: $kb, type: $type})
                WHERE coalesce(n.clearance_level, 1) <= $clearance
                RETURN n.description AS text
                """,
                id=match.group(2),
                kb=agent_id,
                type=_RESOURCE_KINDS[match.group(1)],
                clearance=clearance,
            )
        ).single()
    # The same answer for missing and hidden, so ids cannot be probed.
    if record is None:
        raise ValueError("Unknown resource.")
    return record["text"]


async def _on_read_resource(ctx, params: mcp_types.ReadResourceRequestParams) -> mcp_types.ReadResourceResult:
    text = await read_resource(str(params.uri))
    return mcp_types.ReadResourceResult(
        contents=[mcp_types.TextResourceContents(uri=str(params.uri), mime_type="text/plain", text=text)]
    )


def _spaider_version() -> str:
    """Package version for the MCP serverInfo. v1's Server auto-derived this;
    v2 does not, so derive it from the installed distribution (falls back when
    the package is not installed, e.g. in an isolated test)."""
    try:
        from importlib.metadata import version as _pkg_version
        return _pkg_version("spaider-backend")
    except Exception:  # noqa: BLE001
        return "0.0.0"


# The core rules, sent to every client that honors server instructions, so memory is used reliably with nothing
# installed. They enter the system prompt of every session for every connected SpAIder server (three for a user
# with a dev, a uni and a business server), so they stay at a few lines. The `spaider` skill is the long version.
SERVER_INSTRUCTIONS = (
    "SpAIder is durable memory across sessions.\n"
    "- Before work that may depend on earlier sessions: spaider.recall (fast, no LLM) or spaider.query "
    "(an answer with sources).\n"
    "- While you work: spaider.remember for a quick note, spaider.ingest_fact for a durable, non-obvious fact. "
    "Keep the user's words; no local paths, no secrets.\n"
    "- Results say when something was written and by whom. Say so when it matters, above all if it is old.\n"
    "- If a retrieved fact is wrong or outdated, say so: spaider.feedback(used_node_ids, success=false). A right but "
    "incomplete answer is not a failure.\n"
    "- Skip memory for trivial one-off requests. If a tool fails, carry on without it and say so once."
)


mcp_server = Server(
    "spaider",
    version=_spaider_version(),
    instructions=SERVER_INSTRUCTIONS,
    on_list_tools=_on_list_tools,
    on_call_tool=_on_call_tool,
    on_list_resources=_on_list_resources,
    on_read_resource=_on_read_resource,
)


# ---------------------------------------------------------------------------
# Streamable HTTP transport wired into FastAPI
# ---------------------------------------------------------------------------

# One session manager per process (an SDK requirement — it can't be reused once
# its run() context has closed). `stateless=True` is deliberate: each HTTP
# request is handled independently and the MCP server loop runs *inside* the
# request's task, so the `_AGENT_ID` ContextVar we set just before
# `handle_request` propagates into the tool callbacks (per-agent isolation). A
# stateful manager spawns the session task once and would never see a later
# request's identity. These four tools need no cross-request session, server
# push, or resumability, so stateless is both correct and simpler.
PATH = "/api/v1/mcp"

mcp_session_manager = StreamableHTTPSessionManager(
    app=mcp_server,
    event_store=None,
    json_response=False,
    stateless=True,
)


def _bearer_token_from_scope(scope: dict) -> Optional[str]:
    """Pull the raw bearer token out of the ASGI scope headers, or None."""
    for key, value in scope.get("headers", []):
        if key == b"authorization":
            raw = value.decode("latin-1")
            if raw.startswith("Bearer "):
                return raw[len("Bearer "):].strip() or None
            return None
    return None


async def _send_json(send, status: int, detail: str) -> None:
    """Emit an error straight onto the ASGI channel (no Starlette Request needed)."""
    body = json.dumps({"detail": detail}).encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            *([(b"www-authenticate", b"Bearer")] if status == 401 else []),
        ],
    })
    await send({"type": "http.response.body", "body": body})


async def mcp_app(scope, receive, send) -> None:
    """ASGI entrypoint for the Streamable HTTP MCP endpoint.

    Auth happens here: the bearer token is resolved to an agent_id and bound to
    the `_AGENT_ID` ContextVar *before* handing the request to the session
    manager. Because the manager is stateless, the MCP server loop runs in a
    task spawned within this request — inheriting the context — so the tool
    callbacks (which read `_AGENT_ID.get()`) execute in the right agent's
    namespace.

    Mounted at `/api/v1/mcp` by both `app.main` and `app.mcp_standalone`. The
    session manager's `run()` lifespan must be active (entered in those apps'
    lifespans) before any request arrives.
    """
    if scope["type"] != "http":
        # The streamable transport is HTTP-only; let the manager reject anything
        # else (mounted sub-apps never receive the lifespan scope).
        await mcp_session_manager.handle_request(scope, receive, send)
        return

    token = _bearer_token_from_scope(scope)
    if not token:
        await _send_json(send, 401, "Missing Bearer token")
        return
    try:
        principal = await resolve_token(token)
    except Outage as exc:
        await _send_json(send, 503, str(exc))
        return
    if principal is None:
        await _send_json(send, 401, "Invalid token")
        return
    agent_id = principal.default_kb or ("default" if principal.insecure else None)
    if not agent_id:
        await _send_json(send, 401, "This key has no default knowledge base")
        return

    principal_token = _PRINCIPAL.set(principal)
    ctx_token = _AGENT_ID.set(agent_id)
    try:
        await mcp_session_manager.handle_request(scope, receive, send)
    finally:
        _AGENT_ID.reset(ctx_token)
        _PRINCIPAL.reset(principal_token)


class _Endpoint:
    """``mcp_app`` for a route. A plain function would be taken for one that returns a response."""

    async def __call__(self, scope, receive, send) -> None:
        await mcp_app(scope, receive, send)


def mount(app) -> None:
    """Serve MCP at ``/api/v1/mcp``, with and without a slash at the end.

    `spaider mcp install` writes the address without one. Left to a mount alone, that is a redirect, and clients follow
    it only to the same origin, which it is not behind a proxy that ends HTTPS.
    """
    app.add_route(PATH, _Endpoint(), include_in_schema=False)
    app.mount(PATH, mcp_app)
