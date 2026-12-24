"""The audit store against a real ClickHouse.

These tests exist because the mocked ones could not show that the replay
service and ClickHouse agree on the SQL, or that concurrent callers are safe.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest

from app.config import settings
from app.services.replay_service import ReplayService
from tests import _safety


def clickhouse_port() -> int:
    return urlsplit(_safety.clickhouse_url_for_tests()).port


async def _started_service() -> ReplayService:
    service = ReplayService()
    await service._init_clickhouse()
    assert service._ch_ready, "the replay service could not reach the test ClickHouse"
    return service


async def _record(service: ReplayService, workflow_id: str, agent_id: str) -> None:
    await service._insert_event_clickhouse(
        {
            "event_id": f"{workflow_id}-1",
            "workflow_id": workflow_id,
            "agent_id": agent_id,
            "event_type": "query",
            "payload": {"q": "who?"},
            "graph_state_hash": "h",
            "timestamp": "2026-11-22T10:00:00+00:00",
        }
    )


@pytest.mark.asyncio
async def test_a_recorded_event_is_listed(clickhouse_test):
    service = await _started_service()
    await _record(service, "wf-1", "kb-a")

    runs = await service.list_workflows(limit=10)

    assert [(run["workflow_id"], run["agent_id"], run["event_count"]) for run in runs] == [("wf-1", "kb-a", 1)]


@pytest.mark.asyncio
async def test_the_listing_can_be_filtered_by_kb(clickhouse_test):
    """Calls ClickHouse directly: through list_workflows a Kafka fallback hides a rejected query."""
    service = await _started_service()
    await _record(service, "wf-a", "kb-a")
    await _record(service, "wf-b", "kb-b")

    runs = await service._list_workflows_clickhouse(agent_ids=["kb-a"], limit=10)

    assert runs is not None, "ClickHouse rejected the filtered query"
    assert [(run["workflow_id"], run["agent_id"]) for run in runs] == [("wf-a", "kb-a")]


async def _recorded_analytics(agent_id: str):
    from app.services.analytics_service import AnalyticsService

    service = AnalyticsService()
    await service.initialize()
    assert service._ready, "the analytics service could not reach the test ClickHouse"
    await service._insert_ingest(
        agent_id=agent_id,
        text_length=10,
        chunk_count=1,
        nodes_created=2,
        nodes_merged=0,
        edges_created=1,
        latency_ms=12.5,
    )
    return service


@pytest.mark.asyncio
async def test_the_analytics_route_reads_what_ingest_recorded(auth_world, clickhouse_test, monkeypatch):
    """Ingest writes to the service the app started, so the route has to read from that one."""
    import app.main as main

    kb = await auth_world.create_kb("analytics-kb")
    monkeypatch.setattr(main, "_analytics_service", await _recorded_analytics(kb["id"]))

    response = await auth_world.client.get(
        "/api/v1/analytics/overview",
        params={"agent_id": kb["id"]},
        headers=auth_world.headers(auth_world.owner_key),
    )

    assert response.status_code == 200, response.text
    assert response.json()["ingest"]["total_ingests"] == 1
    # No query was recorded, so ClickHouse averages nothing. That is null, not nan.
    assert response.json()["query"]["avg_query_latency_ms"] is None


@pytest.mark.asyncio
async def test_a_hostile_kb_id_cannot_read_other_kbs(clickhouse_test):
    """The value is checked against the KB list before it gets here, but the SQL must not rely on that."""
    service = await _recorded_analytics("kb-a")

    overview = await service.get_overview("x' OR '1'='1")

    assert overview["ingest"].get("total_ingests", 0) == 0


@pytest.mark.asyncio
async def test_concurrent_audit_listings_all_succeed(clickhouse_test):
    """One client is shared by every request. ClickHouse refuses parallel queries in one session."""
    service = await _started_service()
    await _record(service, "wf-1", "kb-a")

    runs = await asyncio.gather(*[service._list_workflows_clickhouse(agent_ids=None, limit=10) for _ in range(30)])

    failed = sum(run is None for run in runs)
    assert failed == 0, f"{failed} of 30 concurrent audit listings failed"
    assert all(len(run) == 1 for run in runs)


@pytest.mark.asyncio
async def test_concurrent_analytics_queries_all_succeed(clickhouse_test):
    service = await _recorded_analytics("kb-a")

    overviews = await asyncio.gather(*[service.get_overview("kb-a") for _ in range(30)])

    failed = sum(overview["ingest"].get("total_ingests") != 1 for overview in overviews)
    assert failed == 0, f"{failed} of 30 concurrent analytics queries returned nothing"


@pytest.mark.asyncio
async def test_audit_and_analytics_can_run_at_the_same_time(clickhouse_test):
    audit = await _started_service()
    await _record(audit, "wf-1", "kb-a")
    analytics = await _recorded_analytics("kb-a")

    listings, overviews = await asyncio.gather(
        asyncio.gather(*[audit._list_workflows_clickhouse(agent_ids=["kb-a"], limit=10) for _ in range(10)]),
        asyncio.gather(*[analytics.get_overview("kb-a") for _ in range(10)]),
    )

    assert all(run is not None for run in listings)
    assert all(overview["ingest"].get("total_ingests") == 1 for overview in overviews)


class _DownOnce:
    """A real ClickHouse client whose inserts fail for a while, as during an outage."""

    def __init__(self, real, failures: int) -> None:
        self._real, self.failures = real, failures

    def insert(self, *args, **kwargs):
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("clickhouse is down")
        return self._real.insert(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.asyncio
async def test_audit_events_written_during_an_outage_arrive_when_clickhouse_is_back(clickhouse_test):
    service = await _started_service()
    service._ch_client = _DownOnce(service._ch_client, failures=3)

    for number in range(3):
        await _record(service, f"wf-{number}", "kb-a")
    assert service._buffer.pending() == 3
    assert await service._list_workflows_clickhouse(agent_ids=None, limit=10) == []

    await service.flush_buffer()

    runs = await service._list_workflows_clickhouse(agent_ids=None, limit=10)
    assert sorted(run["workflow_id"] for run in runs) == ["wf-0", "wf-1", "wf-2"]
    assert service._buffer.pending() == 0


@pytest.mark.asyncio
async def test_ingests_from_clickhouse_and_decisions_from_neo4j_make_one_list(auth_world, clickhouse_test, monkeypatch):
    """Reviews, deletions and grants are always written to Neo4j, so with ClickHouse the audit page never showed them."""
    from app.api.v1 import replay
    from app.services.audit_store import AuditStore

    kb = (await auth_world.create_kb("kb"))["id"]
    service = await _started_service()
    monkeypatch.setattr(replay, "_replay_service", service)
    for name, second in (("ingest-1", 1), ("ingest-2", 3), ("ingest-3", 3)):
        await service._insert_event_clickhouse({
            "event_id": name, "workflow_id": name, "agent_id": kb, "event_type": "ingest_completed",
            "payload": {"source": "cursor"}, "graph_state_hash": "", "timestamp": f"2026-01-01T00:00:0{second}.500000+00:00",
        })
    await AuditStore(auth_world.driver).record_event("review:1", kb, "review_accepted", {"actor_id": "x"})
    async with auth_world.driver.session() as session:
        await session.run("MATCH (e:AuditEvent {workflow_id: 'review:1'}) SET e.timestamp = '2026-01-01T00:00:02.123456+00:00'")
    headers = auth_world.headers(auth_world.owner_key)

    seen, before = [], None
    while True:
        params = {"agent_id": kb, "limit": 1, **({"before": before} if before else {})}
        page = (await auth_world.client.get("/api/v1/replay/workflows", params=params, headers=headers)).json()
        seen += [(run["workflow_id"], run["last_type"], run["source"]) for run in page["workflows"]]
        before = page["next"]
        if not before:
            break
    events = await auth_world.client.get("/api/v1/replay/workflows/review:1/events", headers=headers)

    assert seen == [
        ("ingest-3", "ingest_completed", "cursor"),
        ("ingest-2", "ingest_completed", "cursor"),
        ("review:1", "review_accepted", None),
        ("ingest-1", "ingest_completed", "cursor"),
    ]
    assert [event["event_type"] for event in events.json()["events"]] == ["review_accepted"]


async def _payloads(service) -> dict[str, dict]:
    rows = await asyncio.to_thread(
        lambda: service._ch_client.query("SELECT workflow_id, payload FROM spaider.workflow_events").result_rows
    )
    return {workflow: json.loads(payload) for workflow, payload in rows}


async def _answered(service, workflow_id: str, kb: str, answer: str) -> None:
    await service._insert_event_clickhouse({
        "event_id": workflow_id, "workflow_id": workflow_id, "agent_id": kb, "event_type": "query_answered",
        "payload": {"answer": answer}, "graph_state_hash": "", "timestamp": "2026-01-01T00:00:00+00:00",
    })


@pytest.mark.asyncio
async def test_erasing_a_knowledge_base_reaches_clickhouse(auth_world, clickhouse_test, monkeypatch):
    """Its audit entries stayed there for ever, with the texts of answers."""
    from app.api.v1 import replay

    gone, kept = (await auth_world.create_kb("gone"))["id"], (await auth_world.create_kb("kept"))["id"]
    service = await _started_service()
    monkeypatch.setattr(replay, "_replay_service", service)
    await _answered(service, "a", gone, "Ana lives in Rome.")
    await _answered(service, "b", kept, "Ana lives in Rome.")
    headers = auth_world.headers(auth_world.owner_key)

    monkeypatch.setattr(settings, "clickhouse_port", 1)
    refused = await auth_world.client.delete(f"/api/v1/agents/{gone}", headers=headers)
    assert refused.status_code == 503 and "nothing was deleted" in refused.json()["detail"]
    assert gone in {agent["id"] for agent in (await auth_world.client.get("/api/v1/agents", headers=headers)).json()["agents"]}

    monkeypatch.setattr(settings, "clickhouse_port", clickhouse_port())
    assert (await auth_world.client.delete(f"/api/v1/agents/{gone}", headers=headers)).status_code == 200
    assert set(await _payloads(service)) == {"b"}


@pytest.mark.asyncio
async def test_deleting_a_fact_empties_old_answers_that_quote_it(auth_world, clickhouse_test):
    from app.services.audit_store import AuditStore

    kb = (await auth_world.create_kb("kb"))["id"]
    service = await _started_service()
    store = AuditStore(auth_world.driver)
    for name, answer in (("quotes", 'It says "Ana\'s café is open."'), ("other", "Tom is away.")):
        await _answered(service, name, kb, answer)
        await store.record_event(name, kb, "query_answered", {"answer": answer})
    async with auth_world.driver.session() as session:
        await session.run(
            "CREATE (:SpaiderNode {id: 'f1', agent_id: $kb, type: 'FACT', label: 'x', description: $text})",
            kb=kb, text="ANA's café is open.",
        )

    response = await auth_world.client.delete(
        "/api/v1/node/f1", params={"agent_id": kb}, headers=auth_world.headers(auth_world.owner_key)
    )

    assert response.status_code == 200, response.text
    assert await _payloads(service) == {"quotes": {}, "other": {"answer": "Tom is away."}}
    assert [event["payload"] for name in ("quotes", "other") for event in await store.get_workflow_events(name)] == [
        {}, {"answer": "Tom is away."},
    ]


@pytest.fixture(params=["UTC", "Europe/Berlin", "America/New_York"])
def machine_in(request, monkeypatch):
    """The API runs on a machine in this time zone."""
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield request.param
    monkeypatch.undo()
    time.tzset()


@pytest.mark.asyncio
async def test_times_are_the_same_wherever_the_api_runs(clickhouse_test, machine_in):
    """Without a time zone the driver took them for local time, and in Berlin they were stored an hour early."""
    service = await _started_service()
    at = "2026-07-01T10:00:00.500000+00:00"
    await service._insert_event_clickhouse({
        "event_id": "e", "workflow_id": "w", "agent_id": "kb", "event_type": "query", "payload": {}, "timestamp": at,
    })
    moment = datetime.fromisoformat(at)

    async def found(**window):
        return [event["timestamp"] for event in await service.get_workflow_events("w", **window)]

    assert await found() == [at]
    assert (await service.list_workflows(limit=1))[0]["last_event"] == at
    assert await found(start_time=moment, end_time=moment) == [at]
    # Another way to write the same moment, and one that is a second off on either side.
    assert await found(start_time=moment.astimezone(timezone(timedelta(hours=5)))) == [at]
    assert await found(start_time=moment + timedelta(seconds=1)) == await found(end_time=moment - timedelta(seconds=1)) == []


@pytest.mark.asyncio
async def test_usage_is_counted_at_the_right_time(clickhouse_test, machine_in):
    service = await _recorded_analytics("kb")
    rows = await service._query("SELECT dateDiff('second', timestamp, now()) AS age FROM spaider.ingest_events")
    assert [abs(row["age"]) < 60 for row in rows] == [True]


@pytest.mark.asyncio
async def test_usage_counts_what_clickhouse_and_neo4j_hold(auth_world, clickhouse_test, monkeypatch):
    from app.api.v1 import replay

    kb = await auth_world.create_kb("usage")
    service = await _started_service()
    monkeypatch.setattr(replay, "_replay_service", service)
    for event in ("query_received", "query_answered"):
        await service._insert_event_clickhouse({
            "event_id": event, "workflow_id": "run", "agent_id": kb["id"], "event_type": event,
            "payload": {"actor_id": "someone"}, "graph_state_hash": "", "timestamp": datetime.now(timezone.utc).isoformat(),
        })
    response = await auth_world.client.get(
        "/api/v1/analytics/usage", params={"agent_id": kb["id"], "days": 2},
        headers=auth_world.headers(auth_world.owner_key),
    )
    assert response.status_code == 200, response.text
    assert response.json()["complete"] is True and response.json()["days"][-1]["asked"] == 1
    assert response.json()["people"][0]["id"] == "someone"
    # Counts of other organizations stay out of the ranking.
    analytics = await _recorded_analytics(kb["id"])
    assert await analytics.get_top_agents(10, ["another"]) == []
    assert [row["agent_id"] for row in await analytics.get_top_agents(10, [kb["id"]])] == [kb["id"]]
