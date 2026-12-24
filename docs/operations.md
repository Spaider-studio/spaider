# Operations

Running, scaling, and maintaining a self-hosted SpAIder deployment.

## Docker services

| Service | Port(s) | Image | Description |
|---|---|---|---|
| `neo4j` | 7474, 7687 | neo4j:5.23-community | Graph database + APOC + Full-Text Search |
| `zookeeper` | 2181 | confluentinc/cp-zookeeper:7.6.0 | Kafka coordinator |
| `kafka` | 9092, 29092 | confluentinc/cp-kafka:7.6.0 | Message queue for ingestion pipeline |
| `redis` | 6379 | redis:7.4-alpine | Cache, session store, API key hashes |
| `postgres` | 5432 | postgres:16-alpine | Connector run state & encrypted credentials |
| `clickhouse` | 8123, 9000 | clickhouse/clickhouse-server:24 | Analytics and audit logs |
| `backend-api` | 8000 | ./backend | FastAPI application |
| `backend-worker` | n/a | ./backend (Dockerfile.worker) | Kafka consumer / compressor / ConnectorScheduler |
| `frontend` | 3000 | ./frontend | Next.js Studio UI. The API image serves the same Studio on its own port |
| `kong` | 8080 (proxy), 8001 (admin) | kong:3.7 | API gateway (rate-limiting, CORS, routing) |

## After a restart of Docker or the machine

Docker starts every container at once and ignores the order the compose file asks
for. Neo4j, Redis, ClickHouse, Postgres and Kafka each need longer than the API and
the worker, so for the first half minute or so they are not there yet. Nothing needs
to be restarted by hand:

- The API and the worker try each service again with growing waits (1, 2, 4 ... up
  to 30 seconds) until it answers, and start what depends on it then: the Neo4j
  indexes and migrations, the swarm listener once Redis is up, the audit store, the
  connector tables and the Kafka producer.
- Audit and analytics rows that could not be written while ClickHouse was away are
  kept in memory (5000 per table) and written when it is back. A restart of the API
  loses whatever was still waiting.
- Kong keeps a DNS answer for five seconds, so a recreated container is found
  quickly instead of after minutes of `502`.

`GET /health` shows where things stand. Each service is `ok`, `unavailable` (switched
on and not answering) or `disabled` (not configured, which is normal in the Lite
profile), and `status` is `ok`, `degraded` or `down`. `spaider doctor` warns for every
service that is switched on and not answering. After a restart it should be `ok`
within about two minutes. If a service stays `unavailable` longer, look at that
container's log.

If the audit page says it shows only recent runs, the audit store (ClickHouse) did not
answer and the list comes from Kafka's retention, seven days. If it says the audit store
is unavailable, nothing could be read at all. Both clear by themselves when ClickHouse
is back.

## Disk use of ClickHouse

ClickHouse keeps the audit and analytics tables of SpAIder, and it also writes its own diagnostics to
`system.*_log` tables, which it never deletes by itself. On a stack that ran for 13 days they held 6.3 GB,
while the audit rows were about 1 MB. `clickhouse/system-logs.xml`, mounted by the compose file, gives
each of those logs a lifetime: three days for the busy ones (`text_log`, `trace_log`, `metric_log`,
`asynchronous_metric_log`), two weeks for the small ones. It does not touch SpAIder's own tables.

A new install has this from the first start. **An existing install keeps its old logs once:** the first
time ClickHouse starts with the file it renames each old table to `<name>_0` and creates a new one with the
lifetime. The old data stays on disk and no longer grows. To get the space back:

```bash
docker exec spaider-clickhouse sh -c 'for t in text_log trace_log metric_log asynchronous_metric_log \
  query_log part_log processors_profile_log error_log; do \
  clickhouse-client --user default --password "$CLICKHOUSE_PASSWORD" -q "DROP TABLE IF EXISTS system.${t}_0 SYNC"; done'
```

To see where the space is: `SELECT table, formatReadableSize(sum(bytes_on_disk)) FROM system.parts WHERE active
GROUP BY database, table ORDER BY sum(bytes_on_disk) DESC LIMIT 10`.

## Upgrading from 0.6

Start 0.7 on your existing data. Nothing has to be migrated. What you will notice:

- **Everyone signs in to the Studio once more.** The browser used to keep the key and now keeps a session.
- **Fewer results.** Recall and `query` used to return whatever was nearest. Now they return what fits, and say so if
  nothing does. `RECALL_MIN_RELEVANCE=0` in `.env` brings the old behavior back.
- **Questions on the review page**, if **Supersede updates** is on. A contradiction that was not certain used to
  disappear. In your existing knowledge bases the switch stays as it is. In new ones it is on while reviews are.
- **Some descriptions are gone.** At the first start, descriptions that a model wrote about a name are removed if the
  text they came from does not say so. The texts themselves are not touched. The log says how many it were.
- **A text with a key in it is refused.** `REFUSE_SECRETS=false` in `.env` switches that off.
- **A grant whose end is not a date has ended.** Any text used to be accepted there, and "tomorrow" never came.
- Run `spaider mcp install` once more for your clients. They then say who they are, and get the current skill.
- To build the images yourself, you need Docker Compose 2.17 or later.

## Upgrading from 0.5

Start 0.7 on your existing data. Nothing has to be migrated, and two things are worth knowing.

**Facts that 0.5 replaced.** With **Supersede updates** switched on, 0.5 marked an outdated relation but left
other copies of the sentence in place, so it can still be recalled. The API says so in its log when it starts.
0.6 does not clean this up by itself, because the model behind 0.5 also replaced facts that were still true, such
as a second supported login method. Look at the list first:

```bash
docker exec spaider-backend-api python -m app.scripts.retire_superseded                 # Lite: spaider-backend-lite
docker exec spaider-backend-api python -m app.scripts.retire_superseded --restore ID    # this one is still true
docker exec spaider-backend-api python -m app.scripts.retire_superseded --apply         # withhold the others
```

`spaider review undo` takes back a single one afterwards.

**Facts that 0.5 never compared.** If **Supersede updates** and hibernation are both on, the sleep cycle now also
looks at older facts such as "The owner of the billing service is Team Falcon", oldest first. What it replaces
is in `spaider review list --status automatic`. A fact in which 0.5 recognised nothing at all is still left out.
Write it again to have it compared.

**Descriptions of entities.** From 0.6 on, each one records which text it came from, and goes with it. For older
ones that is unknown. If you delete or replace a fact, the older descriptions of the entities it mentions are
removed too, even if they said something else. The facts themselves stay.

## Signing in to the Studio

A browser signs in with a key or with a code from `spaider studio`, and gets a cookie (`spaider_session`: HttpOnly,
SameSite=Strict, Secure over HTTPS). The sessions are kept on the server. `STUDIO_SESSION_DAYS` says for how long,
7 by default. More in [the Studio](studio.md).

If the Studio and the API run on different addresses, name the Studio's in `CORS_ORIGINS`. The session belongs to the
address of the API, so both have to be on the same host name for the browser to send it.

## Who used it

**Usage** in the Studio, and `GET /api/v1/analytics/usage`, count per day and per person how often a knowledge base was
written to and asked. The numbers come from the audit log, with and without ClickHouse. Stewards and auditors see them.
What agents do through MCP is in the audit log since 0.7: that they asked, searched or wrote, never what.

## Copy or restore one knowledge base

```bash
spaider export team.json
spaider import team.json                  # restore it, if it no longer exists here
spaider import team.json --merge          # add what is missing to the one it came from
spaider import team.json --into <id>      # copy it into another one, under new ids
```

The file holds everything the memory believes and used to believe: retired facts stay retired, and dates,
clearance levels, authors, raw notes and settings are kept. An import only adds. It never changes or removes an
entry that exists, and importing the same file twice adds nothing the second time.

- Importing needs an organization admin's key and does not wait for review.
- Something you deleted after the export comes back with an import of the older file.
- Open proposals, disputes and the records needed for undo are not in the file. Neither are keys.
- An export contains only what the key's clearance allows.
- Files written by 0.5 or earlier did not record which facts were retired. An import of one says so.

This is no backup of the whole server. For that, stop SpAIder and copy the Neo4j data: the Docker volume, or
`~/.spaider/native/data` without Docker.

## Serving the Studio from another host or port

Most calls from the Studio go through its own proxy. Uploads, exports and long
LLM calls go to the API directly, so two settings matter when the Studio is not on
`localhost:3000`:

- `CORS_ORIGINS` (API): the origins allowed to call the API from a browser, comma
  separated. The default covers `localhost` and `127.0.0.1` on ports 3000, 3001 and 8080.
- `NEXT_PUBLIC_BACKEND_URL` (Studio build): where the browser reaches the API. Without
  it the address follows the host the Studio was opened on, on port 8000. The value is
  fixed when the image is built.

The shipped limit is 600 requests a minute per key (`RATE_LIMIT_REQUESTS_PER_MINUTE`);
the Studio makes a few requests per page and polls in the background.

## Scaling `backend-worker`

The Kafka consumer / compressor pipeline is horizontally scalable. Bring up N replicas:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --scale backend-worker=4
```

Compose auto-names replicas `spaider-backend-worker-1..N`. All replicas join the same consumer group (`spaider-compressor-workers`) and split the topic's partitions between them.

Caveats:

- Only the **async** Kafka ingest path (`POST /api/v1/ingest`) benefits. The **sync** MCP path (`spaider.ingest_fact` → `ingest_text_sync`) runs inline in `backend-api` and bypasses Kafka entirely.
- Kafka topics are created with **3 partitions** by default (`KAFKA_NUM_PARTITIONS=3`). Scaling beyond 3 workers gives diminishing returns until the partition count is also raised.

## Embedding provider: OpenAI vs local Ollama

The default `EMBEDDING_PROVIDER=openai` (`text-embedding-3-small`, 1536-dim) is recommended for any production-scale ingest. Per-call latency is ~10 ms vs ~500–1000 ms for local Ollama on a CPU host; on a 4,000-fact benchmark seed that's a 1.5×–10× total ingest speedup. Cost: ~$0.02 per 1M tokens, sub-$1 for typical corpora.

To switch to local Ollama (free, but slow), edit `.env`:

```
EMBEDDING_PROVIDER=ollama
EMBEDDING_MODEL=embeddinggemma:300m
EMBEDDING_BASE_URL=http://host.docker.internal:11434
EMBEDDING_DIMENSIONS=768          # ← MUST match the model
```

### Dimension-mismatch caveat

`EMBEDDING_DIMENSIONS` controls the dimensionality of the vectors the backend writes to Neo4j. **Mixing dimensions in a single agent's graph corrupts the vector index**, so switching providers requires either a fresh agent or a re-seed.

The backend logs a loud `ERROR` at startup if `EMBEDDING_DIMENSIONS` differs from any existing embedding in the graph. The boot does not crash (so you can revert), but search-result quality silently degrades until you fix it. The right pattern when switching providers:

1. Provision a fresh agent (`scripts/dev/setup_bench_agent.sh`, `setup_mcp_dev_agent.sh`, or `POST /api/v1/agents`).
2. Update `EMBEDDING_*` env vars.
3. Re-seed.

## Graph maintenance

Memory consolidation runs three passes:

1. **Orphan prune**: delete `SpaiderNode`s with zero relationships older than `ORPHAN_MIN_AGE_DAYS` (default 7).
2. **Duplicate fusion**: merge node pairs whose embeddings are within `MERGE_SIMILARITY_THRESHOLD` cosine similarity (default 0.95). The higher-degree node wins; edges from the dropped one are redirected.
3. **Stats snapshot**: log per-agent node counts.

The logic lives in [`backend/app/lib/consolidation.py`](../backend/app/lib/consolidation.py) and is invoked from one of two places; pick whichever fits your deployment.

### Path A: Airflow (recommended for production)

```bash
make airflow-up
# UI at http://localhost:8090   login: admin / spaider-airflow
```

The `spaider_graph_maintenance` DAG runs on `MAINTENANCE_DAG_SCHEDULE` (default `"0 3 * * 0"`, Sunday 03:00 UTC). The Airflow container bind-mounts `backend/app/lib/` at `/opt/airflow/spaider_lib` so the DAG imports the same code as the CLI, with no duplication.

Trigger off-schedule (e.g. after a heavy ingest):

```bash
# Make target: runs `airflow dags trigger` inside the scheduler container
make airflow-trigger

# REST endpoint: useful for UIs / programmatic clients
curl -X POST http://localhost:8080/api/v1/system/consolidate \
     -H "Content-Type: application/json" -d '{"note": "after big ingest"}'
```

The REST endpoint requires `AIRFLOW_BASE_URL` (and credentials) in `.env`; it returns 503 with a CLI fallback hint when Airflow isn't reachable. Tear down with `make airflow-down`.

### Path B: CLI (for deployments without Airflow)

```bash
docker exec spaider-backend-api python -m app.scripts.run_consolidation
```

Wire it into cron / k8s `CronJob` / systemd timer: same passes, same env-var tunables. The CLI exits 0 on success, 1 on consolidation error.

### Tunables (read by both paths)

| Env var | Default | What it controls |
|---|---|---|
| `MAINTENANCE_DAG_SCHEDULE` | `0 3 * * 0` | Airflow cron. `0 3 * * *` = daily; `0 * * * *` = hourly. (CLI ignores this.) |
| `ORPHAN_MIN_AGE_DAYS` | `7` | Minimum age (days) before an orphan is eligible for pruning. |
| `MERGE_SIMILARITY_THRESHOLD` | `0.95` | Cosine threshold for merging near-duplicate nodes. |
