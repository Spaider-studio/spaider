"""Signing a browser in to the Studio: a cookie that scripts cannot read, instead of the key."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

STUDIO = {"X-Spaider-Studio": "1"}
WHO, SESSION, CODE = "/api/v1/auth/whoami", "/api/v1/auth/session", "/api/v1/auth/login-code"


async def _sign_in(world, **body):
    return await world.client.post(SESSION, json=body)


async def test_a_key_is_exchanged_for_a_cookie_that_scripts_cannot_read(auth_world):
    answer = await _sign_in(auth_world, api_key=auth_world.owner_key)

    assert answer.status_code == 201
    assert answer.json()["name"] == "Owner" and "api_key" not in answer.text
    cookie = answer.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api" in cookie and "Max-Age=604800" in cookie
    assert auth_world.owner_key not in cookie and "Secure" not in cookie
    assert (await auth_world.client.get(WHO, headers=STUDIO)).json()["name"] == "Owner"


async def test_behind_https_the_cookie_is_never_sent_in_the_clear(auth_world):
    answer = await auth_world.client.post(
        SESSION, json={"api_key": auth_world.owner_key}, headers={"X-Forwarded-Proto": "https"}
    )
    assert "Secure" in answer.headers["set-cookie"]


async def test_another_website_cannot_use_the_cookie(auth_world):
    """The browser would send it along. Only a page of the Studio can set the header."""
    await _sign_in(auth_world, api_key=auth_world.owner_key)

    assert (await auth_world.client.get(WHO)).status_code == 401
    assert (await auth_world.client.post("/api/v1/agents", json={"name": "x"})).status_code == 401
    assert (await auth_world.client.delete(SESSION)).status_code == 204
    assert (await auth_world.client.get(WHO, headers=STUDIO)).status_code == 401  # the browser dropped its cookie


async def test_cors_refuses_that_header_for_other_origins():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        for origin, allowed in (("http://localhost:3000", True), ("http://localhost:9999", False)):
            answer = await client.options(WHO, headers={
                "Origin": origin, "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "x-spaider-studio",
            })
            assert (answer.headers.get("access-control-allow-origin") == origin) is allowed


@pytest.mark.parametrize("how", ["sign out", "rotate", "disable", "expire"])
async def test_a_session_ends(auth_world, how):
    kb = await auth_world.create_kb()
    user = await auth_world.member(kb["id"], "reader")
    await _sign_in(auth_world, api_key=user["api_key"])
    assert (await auth_world.client.get(WHO, headers=STUDIO)).status_code == 200
    cookie = {"spaider_session": auth_world.client.cookies["spaider_session"]}

    if how == "sign out":
        assert (await auth_world.client.delete(SESSION, headers=STUDIO)).status_code == 204
    elif how == "rotate":
        await auth_world.identity.rotate_key(user["id"])
    elif how == "disable":
        await auth_world.identity.disable_principal(auth_world.org_id, user["id"])
    else:
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        async with auth_world.driver.session() as session:
            await session.run("MATCH (k:ApiKey {session: true}) SET k.expires_at = $past", past=past)

    auth_world.client.cookies.clear()
    headers = {**STUDIO, "Cookie": f"spaider_session={cookie['spaider_session']}"}
    assert (await auth_world.client.get(WHO, headers=headers)).status_code == 401
    # Signing out of the Studio leaves the key alone.
    key_works = (await auth_world.client.get(WHO, headers=auth_world.headers(user["api_key"]))).status_code == 200
    assert key_works is (how in ("sign out", "expire"))


async def test_expired_sessions_are_cleaned_up(auth_world):
    await _sign_in(auth_world, api_key=auth_world.owner_key)
    async with auth_world.driver.session() as session:
        await session.run("MATCH (k:ApiKey {session: true}) SET k.expires_at = '2020-01-01T00:00:00+00:00'")
    await _sign_in(auth_world, api_key=auth_world.owner_key)
    async with auth_world.driver.session() as session:
        left = await (await session.run("MATCH (k:ApiKey {session: true}) RETURN count(k) AS n")).single()
    assert left["n"] == 1


async def test_the_reason_for_a_refusal_is_the_real_one(auth_world):
    kb = await auth_world.create_kb()
    gone = await auth_world.member(kb["id"], "reader")
    await auth_world.identity.disable_principal(auth_world.org_id, gone["id"])
    moved = await auth_world.member(kb["id"], "editor")
    await auth_world.identity.rotate_key(moved["id"])

    refusals = {name: await _sign_in(auth_world, api_key=key) for name, key in
                (("unknown", "sk-nothing"), ("empty", ""), ("disabled", gone["api_key"]), ("replaced", moved["api_key"]))}

    assert {name: answer.status_code for name, answer in refusals.items()} == {
        "unknown": 401, "empty": 401, "disabled": 403, "replaced": 401,
    }
    assert "does not know" in refusals["unknown"].json()["detail"]
    assert "disabled" in refusals["disabled"].json()["detail"]
    assert "replaced" in refusals["replaced"].json()["detail"]
    assert "set-cookie" not in refusals["disabled"].headers


async def test_a_login_code_opens_one_session_and_nothing_else(auth_world):
    code = (await auth_world.client.post(CODE, headers=auth_world.headers(auth_world.owner_key))).json()["code"]

    # It is not a key, and not a ticket for a connection.
    assert (await auth_world.client.get(WHO, headers=auth_world.headers(code))).status_code == 401
    assert (await auth_world.client.get(WHO, headers={"X-Spaider-Ticket": code})).status_code == 401
    assert (await _sign_in(auth_world, code=code)).json()["name"] == "Owner"
    again = await _sign_in(auth_world, code=code)
    assert again.status_code == 401 and "spaider studio" in again.json()["detail"]


async def test_a_login_code_needs_a_key(auth_world):
    assert (await auth_world.client.post(CODE)).status_code == 401


async def test_a_ticket_stands_for_the_session_where_the_cookie_does_not_go(auth_world):
    """Large uploads go to the API's own address, which has no cookie of the Studio."""
    await _sign_in(auth_world, api_key=auth_world.owner_key)
    ticket = (await auth_world.client.post("/api/v1/auth/ticket", headers=STUDIO)).json()["ticket"]
    auth_world.client.cookies.clear()

    assert (await auth_world.client.get(WHO, headers={"X-Spaider-Ticket": ticket})).json()["name"] == "Owner"
    assert (await auth_world.client.get(WHO, headers={"X-Spaider-Ticket": ticket})).status_code == 401
