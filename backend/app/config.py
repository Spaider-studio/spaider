from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    # Dev-only fallback. Every real deployment overrides this via NEO4J_PASSWORD
    # in .env (`spaider init` generates a random one).
    neo4j_password: str = "spaider-dev-2024"

    # Kafka
    # Empty disables Kafka; async ingest then uses the in-process job queue.
    kafka_bootstrap_servers: str = ""
    kafka_topic_ingest: str = "spaider.ingest.raw"
    kafka_topic_dlq: str = "spaider.ingest.dlq"
    kafka_consumer_group: str = "spaider-compressor-workers"
    kafka_agent_namespace: str = "default"
    kafka_topic_workflow_events: str = "spaider.workflow.events"
    kafka_replay_consumer_group: str = "spaider-replay-readers"

    # Redis
    # Empty selects the in-process store (see app/core/kv.py).
    redis_url: str = ""

    # LLM (via LiteLLM)
    llm_provider: str = "openai"
    llm_model: str = "gpt-4o-mini"
    llm_api_key: str = ""
    llm_base_url: Optional[str] = None
    llm_temperature: float = 0.0
    llm_max_tokens: int = 4096

    # Embeddings
    embedding_provider: str = "openai"
    embedding_model: str = "text-embedding-3-small"
    embedding_api_key: str = ""
    embedding_base_url: Optional[str] = None
    embedding_dimensions: int = Field(
        default=1536,
        description=(
            "Dimensionality of the embedding vectors produced by `embedding_model`. "
            "Defaults to 1536 (OpenAI text-embedding-3-small / text-embedding-ada-002). "
            "\n\n"
            "Bring Your Own Vectors (BYOV) support\n"
            "--------------------------------------\n"
            "Callers may supply pre-computed embeddings on Node objects instead of\n"
            "letting EntityResolver call the embedding service.  EntityResolver\n"
            "validates each supplied embedding against this value:\n"
            "  - Correct dimension  → embedding is preserved as-is (zero LLM cost).\n"
            "  - Wrong dimension, API caller   → HTTP 422 raised immediately.\n"
            "  - Wrong dimension, Kafka caller → warning logged, node re-embedded.\n"
            "  - No embedding supplied         → node is embedded normally.\n"
            "\n"
            "Override via environment variable EMBEDDING_DIMENSIONS when switching\n"
            "to a different model (e.g. 768 for text-embedding-3-large truncated,\n"
            "384 for all-MiniLM-L6-v2, etc.)."
        ),
    )

    # Auth
    # Disables authentication entirely. Refused when ENVIRONMENT=production.
    spaider_insecure_dev: bool = False
    # Enables POST /auth/bootstrap until the first organization exists.
    spaider_bootstrap_token: str = ""
    # Lets connectors reach private addresses and local databases.
    spaider_allow_private_net: bool = False
    # Comma-separated exact commands the MCP connector may spawn. Empty disables stdio.
    mcp_stdio_allowed_commands: str = ""

    # ClickHouse
    # Empty disables ClickHouse; audit events then go to Neo4j.
    clickhouse_host: str = ""
    clickhouse_port: int = 8123
    clickhouse_database: str = "spaider"
    clickhouse_user: str = "default"
    clickhouse_password: str = ""

    # PostgreSQL (connector state & secrets store)
    # Scheme MUST be postgresql+asyncpg:// — the sync psycopg2 scheme will
    # deadlock inside an asyncio event loop.
    # Empty stores connector state in SQLite under data_dir.
    postgres_url: str = ""
    # Local persistent files (SQLite state, generated artifacts).
    data_dir: str = "data"

    # Connector secret encryption key — 32-byte value base64-encoded.
    # Used as the Key Encryption Key (KEK) for envelope-encrypting connector
    # credentials at rest in ConnectorSecret.ciphertext.
    # Generate with: python -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"
    connector_secret_key: str = ""

    # Rate Limiting
    rate_limit_requests_per_minute: int = 600

    # Recall leaves out what covers less of the question than this, by its words (0 to 1), and what is less similar
    # than this by its meaning (cosine). 0.4 fits text-embedding-3-small: there, unrelated questions reached 0.39 and
    # related ones began at 0.44. Other embedding models differ.
    recall_min_relevance: float = Field(default=0.3, ge=0.0, le=1.0)
    recall_min_similarity: float = Field(default=0.4, ge=0.0, le=1.0)
    # A question is only put to the language model if something stored comes this close. Lower than for recall,
    # because the model can still say that the facts do not answer it.
    query_min_relevance: float = Field(default=0.2, ge=0.0, le=1.0)
    query_min_similarity: float = Field(default=0.35, ge=0.0, le=1.0)

    # Refuse texts that contain an API key, a private key or a password. See app/core/secret_guard.py.
    refuse_secrets: bool = Field(default=True)
    # After this many days without anyone writing, confirming or using a fact, the review page asks whether it is still
    # true. Nothing happens by itself. 0 switches it off, and every knowledge base can have its own.
    still_true_after_days: int = Field(default=180, ge=0, le=3650)

    # How long a browser stays signed in to the Studio.
    studio_session_days: int = Field(default=7, ge=1, le=90)

    # Web origins that may call the API from a browser, comma separated. The
    # Studio reaches the API through its own proxy for most calls, but uploads,
    # exports and long LLM calls go to the API directly, and those need the
    # Studio's origin here. Set CORS_ORIGINS when it is served from another host or port.
    cors_origins: str = (
        "http://localhost:3000,http://localhost:3001,http://localhost:8080,"
        "http://127.0.0.1:3000,http://127.0.0.1:3001,http://127.0.0.1:8080"
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    # LiteLLM call retry — exponential backoff on transient provider
    # errors (RateLimitError, APIConnectionError, Timeout, 5xx). Without
    # this, gpt-4o-class models under burst load reliably produce 429s
    # that propagate as workflow failures. See backend/app/lib/litellm_retry.py.
    litellm_retry_max_attempts: int = Field(
        default=5,
        ge=1,
        le=10,
        description=(
            "Maximum number of attempts (including the first) for each "
            "litellm.acompletion call. Set to 1 to disable retry. "
            "Env var: LITELLM_RETRY_MAX_ATTEMPTS."
        ),
    )
    litellm_retry_base_delay: float = Field(
        default=1.0,
        ge=0.0,
        le=30.0,
        description=(
            "Initial backoff delay in seconds. Doubles each retry, with "
            "±50%% jitter. Provider-supplied Retry-After hints override "
            "this when present. Env var: LITELLM_RETRY_BASE_DELAY."
        ),
    )

    # Agentic QA loop guardrails
    max_qa_iterations: int = Field(
        default=3,
        description=(
            "Maximum number of retrieve-verify iterations before the loop "
            "forces a final synthesis with accumulated context."
        ),
    )
    qa_time_budget_seconds: float = Field(
        default=15.0,
        description=(
            "Wall-clock budget for the full QA loop (seconds). When exceeded "
            "the loop breaks immediately and synthesises from whatever context "
            "has been accumulated so far."
        ),
    )

    # Multi-subquery seed expansion. When enabled, query_nl runs a small
    # LLM call to split the natural-language question into 1-5 focused
    # sub-questions, then performs vector search per sub-question and
    # unions the seed-node sets before traversal. Targets bridge /
    # comparison questions where a single embedding misses an entity.
    # Adds ~1 LLM call (~$0.001 with gpt-4o-mini) per query; off by
    # default so existing deployments are unchanged.
    query_decomposition_enabled: bool = Field(
        default=False,
        description=(
            "Decompose multi-entity questions into focused sub-questions before "
            "vector search; union the resulting seed-node sets."
        ),
    )

    # Synthesis Ensemble — Best-of-N parallel generation.
    # N=1 keeps the existing single-call fast path (no overhead).
    # N>1 generates N candidates in parallel at the given temperature,
    # evaluates each with the verifier, and returns the highest-confidence answer.
    synthesis_ensemble_n: int = Field(
        default=1,
        description=(
            "Number of parallel synthesis candidates to generate. "
            "1 = single-call fast path (default). "
            ">1 enables Best-of-N verifier ranking. "
            "Env var: SYNTHESIS_ENSEMBLE_N."
        ),
    )
    synthesis_ensemble_temperature: float = Field(
        default=0.7,
        description=(
            "LiteLLM temperature used for ensemble candidate generation. "
            "Higher values increase diversity across candidates. "
            "Ignored when synthesis_ensemble_n == 1. "
            "Env var: SYNTHESIS_ENSEMBLE_TEMPERATURE."
        ),
    )

    # MCP server (SpAIder-as-MCP-server, Streamable HTTP at /api/v1/mcp).
    # Set to false to skip mounting the MCP routes entirely — useful when
    # ops policy requires LLM agents to reach SpAIder only through the
    # REST API, or when the deployment doesn't issue agent API keys to
    # external MCP clients. Defaults to true; the routes are still
    # auth-gated whether enabled or not.
    spaider_mcp_enabled: bool = Field(
        default=True,
        description="Mount the SpAIder-as-MCP-server routes at /api/v1/mcp/*.",
    )

    # Airflow REST API integration — used by the on-demand consolidate
    # endpoint to trigger the graph_maintenance DAG outside
    # its normal weekly cadence. When unset, POST /api/v1/system/consolidate
    # returns 503 with a message pointing operators at the CLI fallback
    # (``python -m app.scripts.run_consolidation``).
    airflow_base_url: str = Field(
        default="",
        description=(
            "Base URL of the Airflow webserver (e.g. http://airflow-webserver:8080). "
            "Empty disables on-demand DAG triggering."
        ),
    )
    airflow_username: str = Field(
        default="admin",
        description="Airflow basic-auth username (matches docker-compose.airflow.yml default)."
    )
    airflow_password: str = Field(
        default="spaider-airflow",
        description="Airflow basic-auth password (matches docker-compose.airflow.yml default)."
    )
    airflow_consolidate_dag_id: str = Field(
        default="spaider_graph_maintenance",
        description="DAG id triggered by POST /api/v1/system/consolidate.",
    )

    # ------------------------------------------------------------------
    # Cognitive memory (the synaptic graph)
    #
    # Retrieval mode is per-agent (SystemAgent.memory_mode), and these are the
    # global defaults + tuning knobs it reads. Two modes:
    #   off  classic retrieval, no synaptic scoring, no auto-reinforcement
    #   on   synaptic retrieval; a grounded answer auto-reinforces the edges it
    #        used and disuse decays them, and explicit spaider.feedback still
    #        applies on top (the default)
    # Explicit feedback works in either mode; "on" adds automatic learning.
    # The tuning defaults below preserve today's numbers.
    # ------------------------------------------------------------------
    default_memory_mode: str = Field(
        default="on",
        description="Default SystemAgent.memory_mode: off | on.",
    )
    cognitive_base_decay: float = Field(
        default=0.05,
        description="ACT-R baseline hourly energy decay (lambda_0). ~20h half-life.",
    )
    cognitive_consolidation_factor: float = Field(
        default=0.5,
        description="Consolidation strength per sqrt(retrieval_count); slows decay for used nodes.",
    )
    cognitive_forget_threshold: float = Field(
        default=0.3,
        description="Synaptic score below which nodes/edges are excluded from retrieval.",
    )
    hebbian_step_explicit: float = Field(
        default=0.1,
        description="utility_weight step for an explicit spaider.feedback call (capped [0.1, 2.0]).",
    )
    hebbian_step_implicit: float = Field(
        default=0.02,
        description="utility_weight step for implicit reinforcement on a grounded query.",
    )
    edge_decay_rate: float = Field(
        default=0.99,
        description="Multiplicative utility_weight decay per consolidation pass (floored at 0.1).",
    )
    implicit_confidence_threshold: float = Field(
        default=0.5,
        description="Minimum query confidence for implicit reinforcement to fire.",
    )

    # ------------------------------------------------------------------
    # Per-agent hibernation (autonomous consolidation cadence)
    #
    # Each agent picks how often it consolidates (SystemAgent
    # .consolidation_interval_hours; 0 = off). A background scheduler wakes
    # every consolidation_scheduler_interval_s, finds agents whose interval
    # has elapsed since last_consolidated_at, and runs the per-agent passes.
    # Safe on by default: every agent defaults to 0 (off), so the loop is a
    # no-op until an agent opts in.
    # ------------------------------------------------------------------
    consolidation_scheduler_enabled: bool = Field(
        default=True,
        description="Run the per-agent hibernation scheduler loop. Env: CONSOLIDATION_SCHEDULER_ENABLED.",
    )
    consolidation_scheduler_interval_s: int = Field(
        default=300,
        description="Seconds between hibernation scheduler ticks. Env: CONSOLIDATION_SCHEDULER_INTERVAL_S.",
    )
    default_consolidation_interval_hours: int = Field(
        default=0,
        description="Default SystemAgent.consolidation_interval_hours (0 = off).",
    )
    consolidation_max_concurrent_agents: int = Field(
        default=4,
        description="Max agents consolidated concurrently per scheduler tick.",
    )

    # ------------------------------------------------------------------
    # Ingest-time supersession (contradiction / update resolution)
    #
    # Per-agent (SystemAgent.supersede), like memory_mode and hibernation. When
    # on, a newly ingested current-STATE fact that updates a functional
    # relationship (a company's current CEO, a headquarters) marks the prior fact
    # superseded and excludes it from retrieval. Off is the archive behaviour
    # (keep the full history); on is the working-memory behaviour (current state
    # only). This global is just the DEFAULT for new agents. Without it, a new
    # agent follows its reviews: on while they are, because somebody then
    # answers what the wording leaves open, and can undo the rest.
    # ------------------------------------------------------------------
    default_supersession: Optional[bool] = Field(
        default=None,
        description="Default SystemAgent.supersede for new agents. Unset: on while reviews are. "
        "Env: DEFAULT_SUPERSESSION.",
    )
    supersession_max_candidates: int = Field(
        default=10,
        description="Max prior facts considered as supersession candidates per new edge.",
    )
    llm_fast_model: str = Field(default="", description="Cheaper model for routing and background work.")
    finetune_openai_api_key: str = ""
    finetune_together_api_key: str = ""
    finetune_tinker_api_key: str = ""
    finetune_tinker_base_url: str = "https://api.thinkingmachines.ai/v1"
    query_deadline_seconds: float = Field(default=90.0, gt=0, description="A query that runs longer returns 504.")
    sleep_lease_ttl_seconds: int = Field(default=120, ge=1)
    sleep_extract_batch: int = Field(default=50, ge=1)
    sleep_extract_min_age_seconds: int = Field(default=300, ge=0)
    sleep_contradictions_batch: int = Field(default=200, ge=1)
    sleep_archive_energy: float = Field(default=0.05, ge=0.0, le=1.0)
    sleep_archive_after_days: int = Field(default=90, ge=1, description="Idle time before a node may be archived.")
    sleep_lessons_batch: int = Field(default=20, ge=1)
    sleep_skill_similarity: float = Field(default=0.5, ge=0.0, le=1.0)
    sleep_skill_min_support: int = Field(default=3, ge=2)
    sleep_compact_after_days: int = Field(default=7, ge=0)
    sleep_compact_min_group: int = Field(default=5, ge=2)
    ranker_min_examples: int = Field(default=20, ge=2)
    supersession_max_concurrency: int = Field(
        default=8,
        description="Max simultaneous supersession LLM calls for one ingest.",
    )
    supersession_judge_model: str = Field(
        default="",
        description="Model for the supersession judge; empty = use litellm_model. A "
                    "stronger model is more reliable at event-vs-update discrimination. "
                    "Env: SUPERSESSION_JUDGE_MODEL.",
    )

    # Alchemist Pass — Tier 3 proactive knowledge-graph completion.
    # Off by default; set CONSOLIDATION_PROPOSE_EDGES=true to activate.
    # The cosine band [cosine_min, cosine_max] targets pairs that are
    # semantically related but not identical — too similar pairs are likely
    # duplicates (handled by the fuse pass); too distant pairs are unrelated.
    consolidation_propose_edges: bool = Field(
        default=False,
        description=(
            "Enable the Alchemist inverse pass: use an LLM to propose new "
            "RELATION edges between semantically similar nodes that have no "
            "existing path of length ≤ 2. Env var: CONSOLIDATION_PROPOSE_EDGES."
        ),
    )
    consolidation_propose_path_max: int = Field(
        default=1,
        ge=1,
        le=4,
        description=(
            "Maximum existing path length between a candidate pair before the "
            "alchemist will propose a new edge. With default=1, the alchemist "
            "only proposes when there is no DIRECT edge between the pair "
            "(useful when MENTIONS-style ingestion already creates 2-hop "
            "connectivity across most semantically-related entities). "
            "Set to 2 to require true 2-hop unconnectedness; setting higher "
            "values only matters on sparser graph topologies. "
            "Env var: CONSOLIDATION_PROPOSE_PATH_MAX."
        ),
    )
    consolidation_propose_cosine_min: float = Field(
        default=0.78,
        description=(
            "Lower bound of the cosine-similarity band for candidate pairs. "
            "Pairs below this are too dissimilar to propose a link. "
            "Env var: CONSOLIDATION_PROPOSE_COSINE_MIN."
        ),
    )
    consolidation_propose_cosine_max: float = Field(
        default=0.92,
        description=(
            "Upper bound of the cosine-similarity band for candidate pairs. "
            "Pairs above this are near-duplicates (fuse pass handles them). "
            "Env var: CONSOLIDATION_PROPOSE_COSINE_MAX."
        ),
    )
    consolidation_propose_min_confidence: float = Field(
        default=0.8,
        description=(
            "Minimum LLM confidence score required to persist a proposed edge. "
            "Proposals below this threshold are discarded silently. "
            "Env var: CONSOLIDATION_PROPOSE_MIN_CONFIDENCE."
        ),
    )

    # App
    app_name: str = "SpAIder"
    debug: bool = False
    environment: str = "development"

    model_config = {"env_file": ".env", "populate_by_name": True, "extra": "ignore"}

    @property
    def litellm_fast_model(self) -> str:
        return self._with_provider(self.llm_fast_model) if self.llm_fast_model.strip() else self.litellm_model

    @property
    def litellm_model(self) -> str:
        return self._with_provider(self.llm_model)

    def _with_provider(self, model_name: str) -> str:
        """Return model with provider prefix for LiteLLM when missing."""
        model = (model_name or "").strip()
        if not model:
            return model
        if "/" in model:
            return model

        provider = (self.llm_provider or "").strip().lower()
        base_url = (self.llm_base_url or "").strip().lower()
        if "ollama.com/api" in base_url or base_url.endswith(":11434"):
            provider = "ollama"
        if provider == "openai":
            return model
        return f"{provider}/{model}" if provider else model

    @property
    def litellm_embedding_model(self) -> str:
        """Return embedding model with provider prefix when required."""
        model = (self.embedding_model or "").strip()
        if not model:
            return model
        if "/" in model:
            return model

        provider = (self.embedding_provider or "").strip().lower()
        base_url = (self.embedding_base_url or "").strip().lower()
        if "ollama.com/api" in base_url or base_url.endswith(":11434"):
            provider = "ollama"
        if provider == "openai":
            return model
        return f"{provider}/{model}" if provider else model


settings = Settings()
