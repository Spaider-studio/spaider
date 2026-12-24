"""
Audit-log service: record workflow events durably and read them back.

Events are written to two places:

- **Kafka** (``kafka_topic_workflow_events``) — the streaming transport,
  unchanged for any consumer that tails the topic live.
- **ClickHouse** (``spaider.workflow_events``) — the durable audit store.
  Kafka retention is ~7 days, which made the audit trail evaporate;
  ClickHouse keeps it queryable indefinitely and makes the read endpoints
  fast (indexed lookups instead of a full topic scan).

Reads prefer ClickHouse and fall back to the legacy Kafka scan when
ClickHouse is unavailable, so the API degrades instead of breaking.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

from app.config import settings
from app.core.clickhouse import BACKLOG_RETRY_SECONDS, WriteBuffer, log_write_failure
from app.core.throttled_log import warn_throttled
from app.services.audit_result import FINAL_EVENTS, USE, AuditResult, AuditStoreUnavailable, Before, about

logger = logging.getLogger(__name__)

# ClickHouse DDL — executed once on start(), same pattern as AnalyticsService.
_WORKFLOW_EVENTS_DDL = [
    """
    CREATE DATABASE IF NOT EXISTS spaider
    """,
    """
    CREATE TABLE IF NOT EXISTS spaider.workflow_events (
        timestamp        DateTime64(3),
        event_id         String,
        workflow_id      String,
        agent_id         LowCardinality(String),
        event_type       LowCardinality(String),
        payload          String,
        graph_state_hash String
    ) ENGINE = MergeTree()
    PARTITION BY toYYYYMM(timestamp)
    ORDER BY (workflow_id, timestamp)
    """,
]


# How often a service that was not there is tried again.
_RECONNECT_SECONDS = 30.0
# How long an event waits for Kafka before it is given up on. A dead broker otherwise
# blocks the send for tens of seconds.
_KAFKA_SEND_TIMEOUT = 5.0


class ReplayService:
    """Records workflow events (Kafka + ClickHouse) and serves the audit log."""

    def __init__(self) -> None:
        self._producer: Optional[AIOKafkaProducer] = None
        self._ch_client = None
        self._ch_ready = False
        self._buffer = WriteBuffer()
        self._retry_task: Optional[asyncio.Task] = None
        self._last_connect_try = float("-inf")

    async def start(self) -> None:
        """Connect the ClickHouse audit store and the Kafka producer.

        ClickHouse is the audit store and Kafka is a second copy and the seven-day
        fallback, so either one is enough to start. The service used to need Kafka,
        which meant audit reads answered 503 and new events were dropped whenever
        Kafka was down or late, although ClickHouse was running.
        """
        await self._start_producer()
        await self._init_clickhouse()
        if self._producer is None and not self._ch_ready:
            raise RuntimeError("Neither Kafka nor ClickHouse is reachable")

    async def _start_producer(self) -> None:
        producer = AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
            key_serializer=lambda k: k.encode("utf-8") if k else None,
            acks="all",
            enable_idempotence=True,
        )
        try:
            await producer.start()
        except Exception as exc:  # noqa: BLE001
            try:
                await producer.stop()
            except Exception:  # noqa: BLE001 - the start error is the one that matters
                pass
            logger.warning("ReplayService: Kafka is not reachable (%s); events go to ClickHouse only until it is", exc)
            return
        self._producer = producer
        logger.info("ReplayService producer started")

    async def _ensure_connected(self) -> None:
        """Pick up ClickHouse or Kafka that was not there when the service started, at most every 30 seconds."""
        want_clickhouse = bool(settings.clickhouse_host) and not self._ch_ready
        want_kafka = bool(settings.kafka_bootstrap_servers) and self._producer is None
        if not (want_clickhouse or want_kafka):
            return
        now = time.monotonic()
        if now - self._last_connect_try < _RECONNECT_SECONDS:
            return
        self._last_connect_try = now
        if want_clickhouse:
            await self._init_clickhouse()
        if want_kafka:
            await self._start_producer()

    async def _init_clickhouse(self) -> None:
        """Best-effort ClickHouse connection. The audit log degrades to the
        Kafka scan when ClickHouse is down — never blocks event recording."""
        try:
            from app.core.clickhouse import create_client

            self._ch_client = await asyncio.get_event_loop().run_in_executor(None, create_client)
            for ddl in _WORKFLOW_EVENTS_DDL:
                await asyncio.get_event_loop().run_in_executor(
                    None, lambda q=ddl: self._ch_client.command(q)
                )
            self._ch_ready = True
            if self._retry_task is None:
                self._retry_task = asyncio.create_task(self._retry_loop())
            logger.info("ReplayService: ClickHouse audit store ready")
        except Exception as exc:
            logger.warning(
                "ReplayService: ClickHouse unavailable — audit log will use "
                "the Kafka scan fallback (7-day retention): %s", exc,
            )
            self._ch_ready = False

    async def stop(self) -> None:
        """Stop the internal producer and the ClickHouse client."""
        if self._retry_task is not None:
            self._retry_task.cancel()
            self._retry_task = None
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None
            logger.info("ReplayService producer stopped")
        if self._ch_client is not None:
            try:
                await asyncio.get_event_loop().run_in_executor(
                    None, self._ch_client.close
                )
            except Exception:
                pass
            self._ch_client = None
            self._ch_ready = False

    async def record_event(
        self,
        workflow_id: str,
        agent_id: str,
        event_type: str,
        payload: dict,
        *,
        graph_state_hash: Optional[str] = None,
    ) -> str:
        """
        Record a workflow event to the events topic.

        Args:
            workflow_id: Unique identifier for the workflow run.
            agent_id: Agent that produced the event.
            event_type: Category of event (e.g. "task_started", "task_completed",
                        "llm_request", "llm_response", "graph_mutation").
            payload: Event-specific data.
            graph_state_hash: Optional hash of the graph state before this event,
                              enabling deterministic reconstruction.

        Returns:
            event_id: Unique identifier for this event.
        """
        await self._ensure_connected()
        if self._producer is None and not self._ch_ready:
            raise RuntimeError("No audit store is reachable (neither Kafka nor ClickHouse).")

        event_id = str(uuid.uuid4())
        event = {
            "event_id": event_id,
            "workflow_id": workflow_id,
            "agent_id": agent_id,
            "event_type": event_type,
            "payload": payload,
            "graph_state_hash": graph_state_hash,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "schema_version": "1.0",
        }

        # ClickHouse is the audit store, so its row is scheduled first and never waits for Kafka.
        if self._ch_ready:
            asyncio.create_task(self._insert_event_clickhouse(event))
        if self._producer is not None:
            try:
                await asyncio.wait_for(
                    self._producer.send_and_wait(
                        topic=settings.kafka_topic_workflow_events,
                        value=event,
                        key=workflow_id,
                    ),
                    timeout=_KAFKA_SEND_TIMEOUT,
                )
            except Exception as exc:  # noqa: BLE001 - the event is already on its way to ClickHouse
                warn_throttled(
                    logger, "replay_kafka_send", "Audit event could not be sent to Kafka: %s", exc or type(exc).__name__
                )
        logger.info(
            "Recorded workflow event | event_id=%s workflow_id=%s type=%s",
            event_id,
            workflow_id,
            event_type,
        )
        return event_id

    async def _insert_rows(self, table: str, columns: list[str], rows: list) -> None:
        await asyncio.get_event_loop().run_in_executor(
            None, lambda: self._ch_client.insert(table, rows, column_names=columns)
        )

    async def _write(self, table: str, rows: list, columns: list[str]) -> None:
        """Insert rows; if ClickHouse cannot take them now, keep them for the retry loop."""
        try:
            await self._insert_rows(table, columns, rows)
        except Exception as exc:  # noqa: BLE001
            log_write_failure(table.rsplit(".", 1)[-1], exc)
            for row in rows:
                self._buffer.add(table, columns, row)

    async def flush_buffer(self) -> int:
        written = await self._buffer.flush(self._insert_rows)
        if written:
            logger.info("Wrote %d audit events that had been waiting for ClickHouse", written)
        return written

    async def _retry_loop(self) -> None:
        """Try the rows that could not be written every few seconds, for as long as the service runs."""
        while True:
            await asyncio.sleep(BACKLOG_RETRY_SECONDS)
            try:
                await self.flush_buffer()
            except Exception as exc:  # noqa: BLE001 - never let the retry loop die
                logger.debug("ClickHouse backlog retry failed: %s", exc)

    async def _insert_event_clickhouse(self, event: dict) -> None:
        try:
            ts = self._parse_event_ts(event.get("timestamp", ""))
            # With its time zone. The driver takes a time without one for local time.
            data = [[
                ts.astimezone(timezone.utc) if ts else datetime.now(timezone.utc),
                event.get("event_id", ""),
                event.get("workflow_id", ""),
                event.get("agent_id") or "",
                event.get("event_type", ""),
                json.dumps(event.get("payload") or {}, ensure_ascii=False),
                event.get("graph_state_hash") or "",
            ]]
            cols = ["timestamp", "event_id", "workflow_id", "agent_id",
                    "event_type", "payload", "graph_state_hash"]
            await self._write("spaider.workflow_events", data, cols)
        except Exception as exc:
            log_write_failure("workflow_events", exc)

    @staticmethod
    def _parse_event_ts(ts_str: str) -> Optional[datetime]:
        """Parse an ISO-8601 timestamp string to a timezone-aware datetime."""
        if not ts_str:
            return None
        try:
            dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            return None

    @staticmethod
    def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
        """Normalise a datetime to UTC, treating naive datetimes as UTC."""
        if dt is None:
            return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt

    async def get_workflow_events(
        self,
        workflow_id: str,
        *,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        event_types: Optional[list[str]] = None,
        limit: int = 1000,
    ) -> list[dict]:
        """
        Fetch all events for a given workflow_id.

        Reads from the durable ClickHouse audit store when available
        (indexed by workflow_id — fast, survives Kafka retention); falls
        back to the legacy Kafka topic scan otherwise.

        Args:
            workflow_id: The workflow run to fetch events for.
            start_time: Only return events after this timestamp.
            end_time: Only return events before this timestamp.
            event_types: Optional filter for specific event types.
            limit: Maximum number of events to return.

        Returns:
            List of event dicts, ordered by timestamp.
        """
        await self._ensure_connected()
        clickhouse_failed = False
        if self._ch_ready:
            events = await self._get_workflow_events_clickhouse(
                workflow_id,
                start_time=self._ensure_utc(start_time),
                end_time=self._ensure_utc(end_time),
                event_types=event_types,
                limit=limit,
            )
            if events is not None:
                return AuditResult(events)
            clickhouse_failed = True
        events = await self._get_workflow_events_kafka(
            workflow_id,
            start_time=start_time,
            end_time=end_time,
            event_types=event_types,
            limit=limit,
        )
        if clickhouse_failed and not events:
            raise AuditStoreUnavailable("ClickHouse failed and the Kafka fallback found no events.")
        return AuditResult(events, source="kafka", complete=False)

    async def _get_workflow_events_clickhouse(
        self,
        workflow_id: str,
        *,
        start_time: Optional[datetime],
        end_time: Optional[datetime],
        event_types: Optional[list[str]],
        limit: int,
    ) -> Optional[list[dict]]:
        """ClickHouse read path. Returns None on failure so the caller can
        fall back to the Kafka scan. All user-supplied values are bound as
        server-side parameters — never interpolated."""
        sql = (
            "SELECT timestamp, event_id, workflow_id, agent_id, event_type, "
            "payload, graph_state_hash "
            "FROM spaider.workflow_events "
            "WHERE workflow_id = {wf:String}"
        )
        params: dict = {"wf": workflow_id, "lim": limit}
        if start_time is not None:
            sql += " AND timestamp >= parseDateTime64BestEffort({start:String}, 6, 'UTC')"
            params["start"] = self._ensure_utc(start_time).isoformat()
        if end_time is not None:
            sql += " AND timestamp <= parseDateTime64BestEffort({end:String}, 6, 'UTC')"
            params["end"] = self._ensure_utc(end_time).isoformat()
        if event_types:
            sql += " AND event_type IN {types:Array(String)}"
            params["types"] = list(event_types)
        sql += " ORDER BY timestamp ASC LIMIT {lim:UInt32}"

        try:
            result = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self._ch_client.query(sql, parameters=params)
            )
        except Exception as exc:
            logger.warning(
                "ClickHouse audit read failed — falling back to Kafka: %s", exc
            )
            return None
        return [self._ch_row_to_event(dict(zip(result.column_names, row)))
                for row in result.result_rows]

    @staticmethod
    def _ch_row_to_event(row: dict) -> dict:
        """Reshape a ClickHouse row into the same event dict the Kafka path
        returns, so both backends are interchangeable to the API."""
        ts = row.get("timestamp")
        if isinstance(ts, datetime):
            ts = ts.replace(tzinfo=timezone.utc).isoformat()
        try:
            payload = json.loads(row.get("payload") or "{}")
        except (json.JSONDecodeError, TypeError):
            payload = {}
        return {
            "event_id": row.get("event_id", ""),
            "workflow_id": row.get("workflow_id", ""),
            "agent_id": row.get("agent_id", ""),
            "event_type": row.get("event_type", ""),
            "payload": payload,
            "graph_state_hash": row.get("graph_state_hash") or None,
            "timestamp": ts or "",
            "schema_version": "1.0",
        }

    async def _get_workflow_events_kafka(
        self,
        workflow_id: str,
        *,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        event_types: Optional[list[str]] = None,
        limit: int = 1000,
    ) -> list[dict]:
        """Legacy Kafka topic scan (bounded by topic retention)."""
        start_utc = self._ensure_utc(start_time)
        end_utc = self._ensure_utc(end_time)

        topic = settings.kafka_topic_workflow_events
        group_id = f"{settings.kafka_replay_consumer_group}-{uuid.uuid4().hex[:8]}"

        consumer = AIOKafkaConsumer(
            topic,
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=group_id,
            auto_offset_reset="earliest",
            enable_auto_commit=False,
            value_deserializer=lambda raw: json.loads(raw.decode("utf-8")),
            consumer_timeout_ms=5000,
        )

        events: list[dict] = []
        try:
            await consumer.start()

            # If start_time given, seek to offsets near that timestamp
            if start_utc is not None:
                partitions = consumer.assignment()
                if not partitions:
                    # Force assignment by polling
                    await asyncio.wait_for(consumer.getmany(timeout_ms=100), timeout=5)
                    partitions = consumer.assignment()

                ts_ms = int(start_utc.timestamp() * 1000)
                offsets = await consumer.offsets_for_times(
                    {tp: ts_ms for tp in partitions}
                )
                for tp, offset_and_ts in offsets.items():
                    if offset_and_ts is not None:
                        consumer.seek(tp, offset_and_ts.offset)

            # Read messages until we hit the limit or run out of data
            empty_polls = 0
            while len(events) < limit and empty_polls < 3:
                batch = await consumer.getmany(timeout_ms=2000, max_records=500)
                if not batch:
                    empty_polls += 1
                    continue

                empty_polls = 0
                for _tp, messages in batch.items():
                    for msg in messages:
                        event = msg.value
                        if event.get("workflow_id") != workflow_id:
                            continue

                        event_ts_dt = self._parse_event_ts(event.get("timestamp", ""))
                        if start_utc and (event_ts_dt is None or event_ts_dt < start_utc):
                            continue
                        if end_utc and (event_ts_dt is None or event_ts_dt > end_utc):
                            continue
                        if event_types and event.get("event_type") not in event_types:
                            continue

                        events.append(event)
                        if len(events) >= limit:
                            break
                    if len(events) >= limit:
                        break

        except Exception as exc:
            logger.exception("Error fetching workflow events: %s", exc)
            raise
        finally:
            await consumer.stop()

        events.sort(key=lambda e: e.get("timestamp", ""))
        return events

    async def list_workflows(
        self,
        *,
        agent_ids: Optional[list[str]] = None,
        limit: int = 50,
        before: Before = None,
    ) -> list[dict]:
        """
        List distinct workflow runs (workflow_id, agent_id, first/last event
        timestamps, event count), newest first. ClickHouse-first; Kafka-scan fallback.
        """
        await self._ensure_connected()
        clickhouse_failed = False
        if self._ch_ready:
            workflows = await self._list_workflows_clickhouse(agent_ids=agent_ids, limit=limit, before=before)
            if workflows is not None:
                return AuditResult(workflows)
            clickhouse_failed = True
        workflows = await self._list_workflows_kafka(agent_ids=agent_ids, limit=limit, before=before)
        if clickhouse_failed and not workflows:
            raise AuditStoreUnavailable("ClickHouse failed and the Kafka fallback found no workflows.")
        return AuditResult(workflows, source="kafka", complete=False)

    async def usage(self, agent_id: str, since: str) -> list[dict]:
        """How often this KB was written to and asked, by day and by whom. Counts only."""
        if self._ch_client is None:
            raise AuditStoreUnavailable("ClickHouse is not connected")
        sql = (
            "SELECT toString(toDate(timestamp, 'UTC')) AS day, event_type AS type, "
            "JSONExtractString(payload, 'actor_id') AS by, uniqExact(workflow_id) AS n "
            "FROM spaider.workflow_events WHERE agent_id = {agent:String} AND event_type IN {types:Array(String)} "
            "AND timestamp >= parseDateTime64BestEffort({since:String}, 6, 'UTC') GROUP BY day, type, by"
        )
        params = {"agent": agent_id, "types": list(USE), "since": since}
        try:
            result = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self._ch_client.query(sql, parameters=params)
            )
        except Exception as exc:
            raise AuditStoreUnavailable(type(exc).__name__) from exc
        return [dict(zip(result.column_names, row)) for row in result.result_rows]

    async def _list_workflows_clickhouse(
        self,
        *,
        agent_ids: Optional[list[str]] = None,
        limit: int,
        before: Before = None,
    ) -> Optional[list[dict]]:
        """Aggregate workflow summaries from the audit table. Returns None on
        failure so the caller falls back to Kafka."""
        sql = (
            # The alias must not be agent_id: ClickHouse then reads the WHERE
            # below as a filter on the aggregate and rejects the query.
            "SELECT workflow_id, any(agent_id) AS run_agent_id, "
            "min(timestamp) AS first_event, max(timestamp) AS last_event, "
            "count() AS event_count, "
            "argMax(event_type, (timestamp, event_type IN {final:Array(String)})) AS last_type, "
            "argMin(payload, timestamp) AS first_payload, "
            "argMax(payload, (timestamp, event_type IN {final:Array(String)})) AS last_payload "
            "FROM spaider.workflow_events"
        )
        params: dict = {"lim": limit, "final": list(FINAL_EVENTS)}
        if agent_ids is not None:
            sql += " WHERE agent_id IN {agents:Array(String)}"
            params["agents"] = agent_ids
        sql += " GROUP BY workflow_id"
        if before:
            sql += (
                " HAVING (last_event, workflow_id)"
                " < (parseDateTime64BestEffort({before_at:String}, 6, 'UTC'), {before_id:String})"
            )
            params["before_at"], params["before_id"] = before
        sql += " ORDER BY last_event DESC, workflow_id DESC LIMIT {lim:UInt32}"
        try:
            result = await asyncio.get_event_loop().run_in_executor(
                None, lambda: self._ch_client.query(sql, parameters=params)
            )
        except Exception as exc:
            logger.warning(
                "ClickHouse workflow list failed — falling back to Kafka: %s", exc
            )
            return None

        def _iso(value) -> str:
            if isinstance(value, datetime):
                return value.replace(tzinfo=timezone.utc).isoformat()
            return str(value or "")

        out: list[dict] = []
        for row in result.result_rows:
            record = dict(zip(result.column_names, row))
            out.append({
                "workflow_id": record.get("workflow_id", ""),
                "agent_id": record.get("run_agent_id", ""),
                "first_event": _iso(record.get("first_event")),
                "last_event": _iso(record.get("last_event")),
                "event_count": int(record.get("event_count") or 0),
                "last_type": record.get("last_type"),
                **about(record.get("first_payload"), record.get("last_payload")),
            })
        return out

    async def _list_workflows_kafka(
        self,
        *,
        agent_ids: Optional[list[str]] = None,
        limit: int = 50,
        before: Before = None,
    ) -> list[dict]:
        """Legacy Kafka topic scan (bounded by topic retention)."""
        topic = settings.kafka_topic_workflow_events
        group_id = f"{settings.kafka_replay_consumer_group}-{uuid.uuid4().hex[:8]}"

        consumer = AIOKafkaConsumer(
            topic,
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=group_id,
            auto_offset_reset="earliest",
            enable_auto_commit=False,
            value_deserializer=lambda raw: json.loads(raw.decode("utf-8")),
            consumer_timeout_ms=5000,
        )

        workflows: dict[str, dict] = {}
        try:
            await consumer.start()

            empty_polls = 0
            while empty_polls < 3:
                batch = await consumer.getmany(timeout_ms=2000, max_records=500)
                if not batch:
                    empty_polls += 1
                    continue

                empty_polls = 0
                for _tp, messages in batch.items():
                    for msg in messages:
                        event = msg.value
                        wf_id = event.get("workflow_id")
                        if not wf_id:
                            continue

                        ev_agent = event.get("agent_id", "")
                        if agent_ids is not None and ev_agent not in agent_ids:
                            continue

                        ts = event.get("timestamp", "")

                        if wf_id not in workflows:
                            workflows[wf_id] = {
                                "workflow_id": wf_id,
                                "agent_id": ev_agent,
                                "first_event": ts,
                                "last_event": ts,
                                "event_count": 0,
                                "last_type": event.get("event_type"),
                                "first": event.get("payload"),
                                "last": event.get("payload"),
                            }

                        wf = workflows[wf_id]
                        wf["event_count"] += 1
                        if ts < wf["first_event"]:
                            wf["first_event"] = ts
                            wf["first"] = event.get("payload")
                        if ts > wf["last_event"]:
                            wf["last_event"] = ts
                            wf["last_type"] = event.get("event_type")
                            wf["last"] = event.get("payload")

        except Exception as exc:
            logger.error("Error listing workflows: %s", exc)
            raise
        finally:
            await consumer.stop()

        for run in workflows.values():
            run |= about(run.pop("first"), run.pop("last"))
        found = sorted(workflows.values(), key=lambda run: (run["last_event"], run["workflow_id"]), reverse=True)
        if before:
            found = [run for run in found if (run["last_event"], run["workflow_id"]) < before]
        return found[:limit]
