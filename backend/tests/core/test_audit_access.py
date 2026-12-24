"""What the audit list says to someone who may not read any audit log."""
from __future__ import annotations

import pytest

URL = "/api/v1/replay/workflows"


@pytest.mark.asyncio
async def test_a_reader_asking_for_all_audit_logs_is_told_they_have_no_access(auth_world):
    """It answered 200 with an empty list, which the page showed as "no runs yet"."""
    kb = await auth_world.create_kb("kb")
    reader = await auth_world.member(kb["id"], "reader")

    response = await auth_world.client.get(URL, headers=auth_world.headers(reader["api_key"]))

    assert response.status_code == 403
    assert "audit" in response.json()["detail"].lower()


@pytest.mark.asyncio
async def test_an_auditor_gets_the_list(auth_world):
    kb = await auth_world.create_kb("kb")
    auditor = await auth_world.member(kb["id"], "auditor")

    response = await auth_world.client.get(URL, headers=auth_world.headers(auditor["api_key"]))

    assert response.status_code == 200


@pytest.mark.asyncio
async def test_the_owner_of_an_org_with_no_knowledge_bases_gets_an_empty_list_not_an_error(auth_world):
    response = await auth_world.client.get(URL, headers=auth_world.headers(auth_world.owner_key))

    assert response.status_code == 200
    assert response.json()["total"] == 0


# ---------------------------------------------------------------------------
# The list itself
# ---------------------------------------------------------------------------


async def _runs(world, **params):
    response = await world.client.get(URL, params=params, headers=world.headers(world.owner_key))
    assert response.status_code == 200, response.text
    return response.json()


async def _event(world, kb, run, kind, payload=None, second=0):
    from app.services.audit_store import AuditStore

    await AuditStore(world.driver).record_event(run, kb, kind, payload or {})
    async with world.driver.session() as session:
        await session.run(
            "MATCH (e:AuditEvent {workflow_id: $run, event_type: $kind}) SET e.timestamp = $at",
            run=run, kind=kind, at=f"2026-01-01T00:00:{second:02d}+00:00",
        )


@pytest.mark.asyncio
async def test_a_run_says_what_happened_last_and_where_its_text_came_from(auth_world):
    kb = (await auth_world.create_kb("kb"))["id"]
    await _event(auth_world, kb, "w1", "ingest_received", {"source": "cursor"}, second=1)
    await _event(auth_world, kb, "w1", "ingest_completed", second=2)

    (run,) = (await _runs(auth_world, agent_id=kb))["workflows"]

    assert (run["last_type"], run["source"], run["event_count"]) == ("ingest_completed", "cursor", 2)


@pytest.mark.asyncio
async def test_every_run_is_reached_page_by_page_and_only_once(auth_world):
    """Two of them ended at the same moment, on the border between two pages."""
    kb = (await auth_world.create_kb("kb"))["id"]
    for name, second in (("a", 5), ("b", 4), ("c", 4), ("d", 3), ("e", 2)):
        await _event(auth_world, kb, name, "query_answered", second=second)

    seen, before = [], None
    for _ in range(3):
        page = await _runs(auth_world, agent_id=kb, limit=2, **({"before": before} if before else {}))
        seen.append([run["workflow_id"] for run in page["workflows"]])
        before = page["next"]

    assert seen == [["a", "c"], ["b", "d"], ["e"]] and before is None


@pytest.mark.asyncio
async def test_an_auditor_of_one_knowledge_base_gets_full_pages_of_it(auth_world):
    """The newest runs of the whole organization used to be fetched first and filtered afterwards."""
    mine, other = (await auth_world.create_kb("mine"))["id"], (await auth_world.create_kb("other"))["id"]
    auditor = await auth_world.member(mine, "auditor")
    for number in range(3):
        await _event(auth_world, mine, f"mine-{number}", "query_answered", second=number)
        await _event(auth_world, other, f"other-{number}", "query_answered", second=30 + number)

    answer = await auth_world.client.get(URL, params={"limit": 2}, headers=auth_world.headers(auditor["api_key"]))

    assert [run["workflow_id"] for run in answer.json()["workflows"]] == ["mine-2", "mine-1"]
    assert answer.json()["next"]


@pytest.mark.asyncio
async def test_a_made_up_page_is_refused(auth_world):
    response = await auth_world.client.get(
        URL, params={"before": "yesterday"}, headers=auth_world.headers(auth_world.owner_key)
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_the_list_names_who_did_it(auth_world):
    """Whoever decided counts, not whoever proposed. Someone who is gone since keeps their name."""
    kb = (await auth_world.create_kb("kb"))["id"]
    agent, person = await auth_world.user("Agent"), await auth_world.user("Person")
    await _event(auth_world, kb, "review:1", "review_opened", {"actor_id": agent["id"]}, second=1)
    await _event(auth_world, kb, "review:1", "review_accepted", {"actor_id": person["id"]}, second=2)
    await _event(auth_world, kb, "ingest", "ingest_received", {"actor_id": agent["id"]}, second=3)
    await _event(auth_world, kb, "ingest", "ingest_completed", second=4)
    await _event(auth_world, kb, "older", "query_answered", second=5)
    await auth_world.identity.disable_principal(auth_world.org_id, person["id"])

    runs = (await _runs(auth_world, agent_id=kb))["workflows"]
    events = await auth_world.client.get(f"{URL}/review:1/events", headers=auth_world.headers(auth_world.owner_key))

    assert {run["workflow_id"]: run["by_name"] for run in runs} == {"review:1": "Person", "ingest": "Agent", "older": None}
    assert [event["by_name"] for event in events.json()["events"]] == ["Agent", "Person"]


@pytest.mark.asyncio
async def test_a_page_can_tell_whether_to_ask_for_the_audit_log(auth_world):
    kb = (await auth_world.create_kb("kb"))["id"]
    may = {}
    for role in ("reader", "editor", "steward", "auditor"):
        key = (await auth_world.member(kb, role))["api_key"]
        may[role] = (await auth_world.client.get("/api/v1/auth/whoami", headers=auth_world.headers(key))).json()["may_audit"]
    assert may == {"reader": False, "editor": False, "steward": True, "auditor": True}
