"""
SpAIder FastAPI application entry point.
Handles lifespan (startup/shutdown), middleware, routing, and health checks.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import studio_files
from app.api.router import api_router
from app.config import settings
from app.lib import model_rules
from app.lib.outage import Outage, outage
from app.logging_config import configure_logging
from app.middleware.logging_middleware import RequestLoggingMiddleware
from app.middleware.rate_limiter import RateLimiterMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.services.finetune import service as finetune_service
from app.services.graph_service import VectorIndexUnavailableError

configure_logging()

logger = logging.getLogger(__name__)

_DEFAULT_NEO4J_PASSWORD = "spaider-dev-2024"


# ---------------------------------------------------------------------------
# Neo4j Graph Migrations
# ---------------------------------------------------------------------------


async def run_graph_migrations(driver) -> None:
    """
    Idempotent startup migrations applied once per boot.

    Migration 1 — SystemSettings singleton:
        Ensures the global settings node exists with its `auto_reflection`
        field. (Retrieval engine selection is now per-agent, not global.)

    Migration 2 — Synapse weights:
        Backfills `utility_weight = 1.0` on every relationship that was
        created before the V2 Cognitive Graph feature existed.  Safe to
        re-run: the WHERE guard prevents touching already-weighted edges.

    Migration 3 — Edge id backfill:
        Assigns a `randomUUID()` to any RELATION edge missing an `id` (a
        legacy ingest path created edges without one). Without this the
        multiverse graph response fails Edge validation. Safe to re-run.

    Migration 4 — Promote description/source_text out of the properties JSON:
        Older ingest paths stored both only inside the `properties` JSON
        string, leaving the top-level columns NULL — which made the fulltext
        index blind to the fact text and crippled retrieval recall. Backfills
        the columns via APOC JSON parsing; the WHERE guard keeps it a no-op
        once applied. Requires APOC (shipped in the compose stack); fails
        soft like every other migration if APOC is absent.
    """
    migrations = [
        (
            "SystemSettings bootstrap (auto_reflection)",
            """
            MERGE (s:SystemSettings {id: "global"})
            ON CREATE SET s.auto_reflection = false
            """,
            {},
        ),
        (
            "Backfill utility_weight on existing edges",
            """
            MATCH ()-[r]->()
            WHERE r.utility_weight IS NULL
            SET r.utility_weight = 1.0
            """,
            {},
        ),
        (
            "Backfill id on legacy RELATION edges",
            """
            MATCH ()-[r:RELATION]->()
            WHERE r.id IS NULL
            SET r.id = randomUUID()
            """,
            {},
        ),
        (
            "Promote description/source_text from properties JSON",
            """
            MATCH (n:SpaiderNode)
            WHERE n.properties IS NOT NULL
              AND (n.description IS NULL OR n.source_text IS NULL)
            WITH n, apoc.convert.fromJsonMap(n.properties) AS p
            WHERE p IS NOT NULL
            SET n.description = coalesce(n.description, p.description),
                n.source_text = coalesce(n.source_text, p.source_text)
            """,
            {},
        ),
    ]

    async with driver.session() as session:
        for name, cypher, params in migrations:
            try:
                await session.run(cypher, **params)
                logger.info("Migration OK: %s", name)
            except Exception as exc:
                # Migrations are non-fatal — log and continue
                logger.error("Migration FAILED (%s): %s", name, exc)


async def tidy_descriptions(driver) -> None:
    """Up to 0.6, a model could describe a name with what it knew from elsewhere."""
    from app.services.evidence import drop_invented_descriptions

    try:
        if dropped := await drop_invented_descriptions(driver):
            logger.info("Removed %d descriptions that said something their text does not", dropped)
    except Exception as exc:  # noqa: BLE001 — tried again at the next start
        logger.warning("Could not check the descriptions: %s", type(exc).__name__)


async def report_unfinished_replacements(driver) -> None:
    """Facts that 0.5 replaced can still be recalled. A person has to look at them first, so only say so."""
    from app.scripts.retire_superseded import COUNT_PENDING

    try:
        async with driver.session() as session:
            record = await (await session.run(COUNT_PENDING)).single()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not look for facts replaced before 0.6: %s", type(exc).__name__)
        return
    if record["n"]:
        logger.warning(
            "%d fact(s) were replaced before 0.6, and other copies of them can still be recalled. "
            "List and settle them with: python -m app.scripts.retire_superseded", record["n"],
        )


async def check_embedding_dimension_consistency(driver) -> None:
    """guard against silent vector-index corruption when
    operators switch embedding providers without re-seeding the agent.

    Probes the graph for at least one existing embedding and compares its
    dimensionality against ``settings.embedding_dimensions``. Logs a
    loud ERROR on mismatch but does NOT crash the boot — the operator
    sees the warning and decides whether to revert env or rotate agents.

    No-op when the graph has no embeddings yet (fresh deployment).
    """
    expected = settings.embedding_dimensions
    try:
        async with driver.session() as session:
            result = await session.run(
                """
                MATCH (n:SpaiderNode)
                WHERE n.embedding IS NOT NULL
                RETURN size(n.embedding) AS dim, count(n) AS total
                LIMIT 1
                """
            )
            record = await result.single()
            if not record or record["total"] == 0:
                logger.info(
                    "Embedding dimension check: no existing embeddings; "
                    "fresh deployment will use %d-dim vectors.", expected,
                )
                return
            actual = record["dim"]
            if actual != expected:
                logger.error(
                    "EMBEDDING_DIMENSIONS=%d but existing graph has %d-dim vectors. "
                    "Mixing dimensions corrupts the Neo4j vector index — search "
                    "results will silently degrade. Either revert the env var to %d, "
                    "or rotate the agent and re-seed with the new dimension.",
                    expected, actual, actual,
                )
            else:
                logger.info(
                    "Embedding dimension check OK: existing %d-dim vectors match "
                    "EMBEDDING_DIMENSIONS=%d.", actual, expected,
                )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Embedding dimension check skipped: %s", exc)


# ---------------------------------------------------------------------------
# Service singletons (initialised in lifespan)
# ---------------------------------------------------------------------------

_graph_service = None
_kafka_producer = None
_kafka_connect_task = None
# Tasks that wait for a service that was not up at startup. Cancelled on shutdown.
_startup_tasks: list = []
_redis_client = None
_analytics_service = None
_swarm_listener_task = None
_mcp_exit_stack: "AsyncExitStack | None" = None


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown hooks."""
    global _graph_service, _kafka_producer, _redis_client, _analytics_service, _swarm_listener_task
    global _kafka_connect_task
    global _mcp_exit_stack

    # --- Startup ---

    # 0. Refuse to run wide open in production; shout about it anywhere else.
    if settings.spaider_insecure_dev:
        if settings.environment == "production":
            raise RuntimeError("SPAIDER_INSECURE_DEV cannot be used with ENVIRONMENT=production.")
        logger.warning("SECURITY: SPAIDER_INSECURE_DEV is set; every request is an unauthenticated owner.")
    if settings.environment != "development" and settings.neo4j_password == _DEFAULT_NEO4J_PASSWORD:
        raise RuntimeError("Refusing to start: NEO4J_PASSWORD is still the default.")

    # Neo4j, Redis, ClickHouse and Postgres: set each up now if it answers,
    # otherwise keep trying in the background. After a Docker restart they all
    # come up at the same time as the API, usually a little later.
    # 1. Neo4j: indexes, migrations, embedding dimension check.
    await _set_up_or_keep_trying("neo4j", _prepare_neo4j)

    # 2. Redis (and its stream; the swarm listener starts once it answers).
    await _set_up_or_keep_trying("redis", _prepare_redis)

    # 3. Kafka producer
    if settings.kafka_bootstrap_servers:
        # In the background: Kafka often comes up after the API, and the API
        # must not wait for it or give up on it.
        _kafka_connect_task = asyncio.create_task(_connect_kafka())

    # 4. ClickHouse analytics
    if settings.clickhouse_host:
        await _set_up_or_keep_trying("clickhouse", _prepare_analytics)

    logger.info("%s started in %s mode", settings.app_name, settings.environment)

    # 4.5. Connector tables, in Postgres or else in SQLite (idempotent)
    await _set_up_or_keep_trying("postgres", _prepare_postgres)

    # 5. Connector scheduler — polls connector configs every 5 min for
    #    SQL/URL ingest dispatch (non-blocking). NOT memory consolidation —
    #    that is the Airflow ``graph_maintenance`` DAG.
    from app.scheduler import start_connector_scheduler
    _scheduler_task = asyncio.create_task(start_connector_scheduler(), name="connector-scheduler")
    logger.info("Connector scheduler started")

    # 5b. Hibernation scheduler — per-agent, frequency-driven consolidation.
    #     Safe to always start: every agent defaults to interval 0 (off), so
    #     the loop is a no-op until an agent opts into a cadence.
    if _graph_service is not None and settings.consolidation_scheduler_enabled:
        from app.workers.rem_sleep_worker import REMSleepWorker
        _hibernation_worker = REMSleepWorker(_graph_service._driver)
        _hibernation_task = asyncio.create_task(
            _hibernation_worker.run(), name="hibernation-scheduler"
        )
        logger.info("Hibernation scheduler started")

    # 6. Swarm Listener — Stigmergic Event Consumer (non-blocking)
    # Only started when both Redis and Neo4j are available, as the listener
    # depends on both.  Missing either is non-fatal: the app runs without the
    # swarm routing layer (pheromones accumulate in Neo4j until next boot).
    _start_swarm_listener()
    if _swarm_listener_task is None:
        logger.warning(
            "Swarm listener NOT started yet (Redis=%s, Neo4j=%s) — it starts as soon as Redis answers",
            "ok" if _redis_client else "unavailable",
            "ok" if _graph_service else "unavailable",
        )

    # 7. MCP Streamable HTTP session manager. The manager owns an internal
    #    task group that must stay open for the app's lifetime (one instance per
    #    process, can't be reused after its run() closes). Only started when the
    #    MCP surface is enabled — mirrors the mount gate below.
    if settings.spaider_mcp_enabled:
        try:
            from app.api.v1.mcp_server import mcp_session_manager
            _mcp_exit_stack = AsyncExitStack()
            await _mcp_exit_stack.enter_async_context(mcp_session_manager.run())
            logger.info("MCP Streamable HTTP session manager started")
        except Exception as exc:  # noqa: BLE001
            logger.error("MCP session manager failed to start: %s", exc)
            _mcp_exit_stack = None

    yield

    # --- Shutdown ---

    # MCP session manager first — drains in-flight streams before the data layer
    # closes underneath it.
    if _mcp_exit_stack is not None:
        try:
            await _mcp_exit_stack.aclose()
            logger.info("MCP session manager stopped")
        except Exception as exc:  # noqa: BLE001
            logger.warning("MCP session manager stop error: %s", exc)

    # Cancel background tasks in reverse startup order
    if _swarm_listener_task is not None:
        _swarm_listener_task.cancel()
        await asyncio.gather(_swarm_listener_task, return_exceptions=True)
        logger.info("Swarm listener stopped")

    _scheduler_task.cancel()
    await asyncio.gather(_scheduler_task, return_exceptions=True)
    logger.info("Background scheduler stopped")

    if _analytics_service is not None:
        try:
            await _analytics_service.close()
        except Exception:
            pass

    if _kafka_connect_task is not None:
        _kafka_connect_task.cancel()
        await asyncio.gather(_kafka_connect_task, return_exceptions=True)

    for task in _startup_tasks:
        task.cancel()
    await asyncio.gather(*_startup_tasks, return_exceptions=True)
    _startup_tasks.clear()

    if _kafka_producer is not None:
        try:
            await _kafka_producer.stop()
            logger.info("Kafka producer stopped")
        except Exception as exc:
            logger.warning("Kafka producer stop error: %s", exc)

    try:
        from app.api.v1.replay import shutdown_replay_service
        await shutdown_replay_service()
        logger.info("Replay service stopped")
    except Exception as exc:
        logger.warning("Replay service stop error: %s", exc)

    from app.core.jobs import drain_background, get_job_queue
    from app.core.kv import close_kv

    await get_job_queue().stop()
    await drain_background()
    await close_kv()

    if _graph_service is not None:
        try:
            await _graph_service.close()
            logger.info("Neo4j connection closed")
        except Exception as exc:
            logger.warning("Neo4j close error: %s", exc)

    logger.info("%s shutdown complete", settings.app_name)


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------


app = FastAPI(
    title=settings.app_name,
    description=(
        "SpAIder — A multi-agent semantic knowledge graph platform powered by LLMs and Neo4j. "
        "Ingest unstructured text, build a persistent knowledge graph, query it in natural language, "
        "and synthesise fine-tuning datasets for downstream models."
    ),
    version="0.10.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)

app.add_middleware(RateLimiterMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

# Outermost middleware — wraps CORS so every request (including OPTIONS
# preflights and auth failures) gets a request_id header + structured log.
app.add_middleware(RequestLoggingMiddleware)


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(api_router, prefix="/api/v1")

# MCP server sub-app — mounted directly on the FastAPI app because
# `APIRouter.include_router(prefix=...)` doesn't propagate Starlette
# `Mount` nodes (only `APIRoute`s). Result: putting the mount inside
# api_router silently 404s. See app/api/v1/mcp_server.py for the rest
# of the rationale.
#
# Gated on `settings.spaider_mcp_enabled` so deployments that don't want
# the MCP surface (compliance / policy / "REST only") can disable it
# without code changes.
if settings.spaider_mcp_enabled:
    from app.api.v1.mcp_server import mount as _mount_mcp
    _mount_mcp(app)
    logger.info("MCP server mounted at /api/v1/mcp")
else:
    logger.info("MCP server disabled via settings.spaider_mcp_enabled=False")

# WebSocket routes — no /api/v1 prefix so frontend connects at ws://host/ws/{agent_id}
from app.api.v1.ws import router as _ws_router  # noqa: E402  (mounted after app init)

app.include_router(_ws_router)


# ---------------------------------------------------------------------------
# Health endpoint
# ---------------------------------------------------------------------------


_HEALTH_TTL_SECONDS = 10.0
_health_cache: "dict[str, tuple[float, bool]]" = {}


def reset_health_cache() -> None:
    _health_cache.clear()


async def _probe(name: str, check) -> bool:
    """Ask a service whether it answers, at most once every ten seconds.

    /health is polled by the Studio, Docker and the CLI, so a real check per
    request would be a load of its own.
    """
    now = time.monotonic()
    cached = _health_cache.get(name)
    if cached is not None and now - cached[0] < _HEALTH_TTL_SECONDS:
        return cached[1]
    try:
        reachable = bool(await check())
    except Exception:  # noqa: BLE001 - a probe that raises means the service is not answering
        reachable = False
    _health_cache[name] = (now, reachable)
    return reachable


async def _kafka_reachable() -> bool:
    return _kafka_producer is not None and await _kafka_producer.is_reachable()


async def _clickhouse_reachable() -> bool:
    return _analytics_service is not None and await _analytics_service.ping()


async def _postgres_reachable() -> bool:
    from sqlalchemy import text

    from app.db.postgres import get_engine

    async with get_engine().connect() as connection:
        await asyncio.wait_for(connection.execute(text("SELECT 1")), 1.0)
    return True


async def _set_up_or_keep_trying(name: str, prepare) -> None:
    """Try once now. If the service does not answer yet, keep trying in the background."""
    from app.core.startup import retry_until_ready

    try:
        ready = await prepare()
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s setup raised: %s", name, exc)
        ready = False
    if not ready:
        _startup_tasks.append(asyncio.create_task(retry_until_ready(name, prepare), name=f"{name}-setup"))


async def _prepare_neo4j() -> bool:
    """Indexes, migrations and the embedding dimension check. False while Neo4j does not answer."""
    global _graph_service
    from app.services.graph_service import get_graph_service

    _graph_service = get_graph_service()
    try:
        await _graph_service.initialize()
    except Exception as exc:  # noqa: BLE001
        logger.error("Neo4j initialisation failed: %s", exc)
        return False
    logger.info("Neo4j connected and initialised")
    try:
        await run_graph_migrations(_graph_service._driver)
        logger.info("Graph migrations complete")
    except Exception as exc:  # noqa: BLE001
        logger.error("Graph migration runner failed: %s", exc)
    # Catches the operator-switched-providers-without-reseed corruption case
    # before it produces silently-wrong search results.
    try:
        await check_embedding_dimension_consistency(_graph_service._driver)
        await report_unfinished_replacements(_graph_service._driver)
        from app.core.jobs import spawn

        spawn(tidy_descriptions(_graph_service._driver), name="tidy-descriptions")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Embedding dimension check failed unexpectedly: %s", exc)
    return True


async def _prepare_redis() -> bool:
    """The key-value store and its stream. The swarm listener starts once it answers."""
    global _redis_client
    try:
        from app.core.kv import get_kv, kv_is_external

        client = get_kv()
        await client.ping()
        logger.info("Key-value store ready (%s)", "redis" if kv_is_external() else "in-process")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Redis connection failed: %s", exc)
        return False
    _redis_client = client
    try:
        from app.services.redis_service import initialize_stream

        await initialize_stream(client)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Redis Stream init failed: %s", exc)
        return False
    _start_swarm_listener()
    return True


def _start_swarm_listener() -> None:
    """Start the swarm listener once, as soon as both Redis and Neo4j objects exist."""
    global _swarm_listener_task
    if _swarm_listener_task is not None or _redis_client is None or _graph_service is None:
        return
    from app.workers.swarm_listener import swarm_listener

    _swarm_listener_task = asyncio.create_task(
        swarm_listener(redis_client=_redis_client, graph_service=_graph_service),
        name="swarm-listener",
    )
    logger.info("Swarm listener started — subscribed to Redis channel 'swarm_events'")


async def _prepare_analytics() -> bool:
    global _analytics_service
    from app.services.analytics_service import AnalyticsService

    service = _analytics_service or AnalyticsService()
    await service.initialize()
    if not service._ready:
        return False
    _analytics_service = service
    return True


async def _prepare_postgres() -> bool:
    from app.db.postgres import init_db

    try:
        await init_db()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Connector table init failed: %s", exc)
        return False
    logger.info("Connector tables ready")
    return True


async def _connect_kafka() -> None:
    """Connect the API's Kafka producer, however long Kafka takes to appear."""
    global _kafka_producer
    from app.services.kafka_producer import start_with_retry

    _kafka_producer = await start_with_retry()
    logger.info("Kafka producer started")


# The second address is for the Studio when the API serves it.
@app.get("/api/health", include_in_schema=False)
@app.get("/health", tags=["health"], summary="Service health check")
async def health() -> dict[str, Any]:
    """
    Check the liveness and readiness of all backend services.
    Returns a per-service status dict and an overall healthy flag.
    """
    status: dict[str, Any] = {
        "app": settings.app_name,
        "version": "0.10.0",
        "environment": settings.environment,
        # How the API runs: in a container, or directly on the machine (`spaider start` without Docker).
        "runtime": "container" if any(map(os.path.exists, ("/.dockerenv", "/run/.containerenv"))) else "native",
        # Whether the Studio is served on this address.
        "studio": studio_files.included(),
        # When the provider switches the configured model off. Nothing is learned after that day.
        "model_ends": model_rules.first_to_end(settings),
        "services": {},
    }

    # Neo4j
    neo4j_ok = False
    try:
        if _graph_service is not None:
            await _graph_service.ping()
            neo4j_ok = True
    except Exception as exc:
        logger.debug("Neo4j health check failed: %s", exc)
    status["services"]["neo4j"] = "ok" if neo4j_ok else "unavailable"

    # The same for a trained model that answers for a knowledge base. It is a field of its own, because
    # clients that read "model_ends" would tell people to change a setting.
    status["trained_model_ends"] = None
    if neo4j_ok:
        try:
            models = await finetune_service.served_models(_graph_service._driver)
            status["trained_model_ends"] = model_rules.first_trained_to_end(models)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not read the answer models: %s", type(exc).__name__)

    # Redis. Without REDIS_URL the key-value store runs in the process, which
    # is a choice (the Lite profile), not a failure.
    redis_ok = False
    try:
        if _redis_client is not None:
            await _redis_client.ping()
            redis_ok = True
    except Exception as exc:
        logger.debug("Redis health check failed: %s", exc)
    if not settings.redis_url:
        status["services"]["redis"] = "disabled"
    else:
        status["services"]["redis"] = "ok" if redis_ok else "unavailable"

    # Kafka: "disabled" when it is not configured (the Lite profile), otherwise
    # whether the broker really answers, not whether a producer object exists.
    if not settings.kafka_bootstrap_servers:
        status["services"]["kafka"] = "disabled"
    else:
        status["services"]["kafka"] = "ok" if await _probe("kafka", _kafka_reachable) else "unavailable"

    # ClickHouse (audit log and analytics) and Postgres (connector state): off
    # unless configured, otherwise a real query decides.
    if not settings.clickhouse_host:
        status["services"]["clickhouse"] = "disabled"
    else:
        reachable = await _probe("clickhouse", _clickhouse_reachable)
        status["services"]["clickhouse"] = "ok" if reachable else "unavailable"
    if not settings.postgres_url:
        status["services"]["postgres"] = "disabled"
    else:
        reachable = await _probe("postgres", lambda: _postgres_reachable())
        status["services"]["postgres"] = "ok" if reachable else "unavailable"

    # Neo4j vector index — surfaced separately so operators can tell
    # "DB reachable but semantic search broken" apart from "DB down".
    vector_index_ok = bool(
        _graph_service is not None and _graph_service.vector_index_available
    )
    status["services"]["vector_index"] = "ok" if vector_index_ok else "unavailable"

    all_ok = neo4j_ok and redis_ok
    status["healthy"] = all_ok
    # "healthy" stays for older clients. "status" is what a person should read:
    # down without Neo4j, degraded when anything that is switched on does not
    # answer, ok otherwise.
    if not neo4j_ok:
        status["status"] = "down"
    elif "unavailable" in status["services"].values():
        status["status"] = "degraded"
    else:
        status["status"] = "ok"

    return status


@app.get(
    "/health/embedding",
    tags=["health"],
    summary="Embedding-dimension consistency check",
)
async def health_embedding() -> dict[str, Any]:
    """On-demand check that every stored embedding matches
    ``EMBEDDING_DIMENSIONS``. Kept off the frequent ``/health`` path
    because it scans for distinct vector sizes. Used by ``spaider doctor``.

    ``consistent`` is true when the graph has no embeddings yet, or when the
    only dimension present equals the configured one. A mismatch means vector
    search silently degrades until the offending data is re-seeded.
    """
    expected = settings.embedding_dimensions
    report: dict[str, Any] = {
        "expected_dims": expected,
        "present_dims": [],
        "embedded_nodes": 0,
        "consistent": True,
    }
    if _graph_service is None:
        report["consistent"] = False
        report["error"] = "graph service unavailable"
        return report
    try:
        async with _graph_service._driver.session() as session:
            result = await session.run(
                """
                MATCH (n:SpaiderNode)
                WHERE n.embedding IS NOT NULL
                RETURN size(n.embedding) AS dim, count(n) AS cnt
                ORDER BY cnt DESC
                """
            )
            rows = await result.data()
    except Exception as exc:  # noqa: BLE001
        report["consistent"] = False
        report["error"] = str(exc)
        return report

    report["present_dims"] = [r["dim"] for r in rows]
    report["embedded_nodes"] = sum(r["cnt"] for r in rows)
    report["consistent"] = not rows or report["present_dims"] == [expected]
    return report


# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------


@app.exception_handler(VectorIndexUnavailableError)
async def vector_index_unavailable_handler(
    request: Request, exc: VectorIndexUnavailableError
) -> JSONResponse:
    logger.error(
        "Vector index unavailable on %s %s — returning 503",
        request.method, request.url,
    )
    return JSONResponse(
        status_code=503,
        content={
            "detail": str(exc)
            or "Semantic search is unavailable because the Neo4j "
            "vector index is missing. Check /health.",
            "type": "VectorIndexUnavailableError",
        },
    )


@app.exception_handler(Outage)
async def outage_handler(request: Request, exc: Outage) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc), "type": "Outage"})


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc), "type": "ValueError"})


@app.exception_handler(PermissionError)
async def permission_error_handler(request: Request, exc: PermissionError) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc), "type": "PermissionError"})


@app.exception_handler(KeyError)
async def key_error_handler(request: Request, exc: KeyError) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={"detail": f"Resource not found: {exc}", "type": "KeyError"},
    )


@app.exception_handler(Exception)
async def generic_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled exception on %s %s", request.method, request.url)
    away = outage(exc)
    if away:
        return JSONResponse(status_code=503, content={"detail": str(away), "type": "Outage"})
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred.", "type": type(exc).__name__},
    )


studio_files.mount(app)
