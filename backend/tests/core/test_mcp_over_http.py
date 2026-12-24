"""A real MCP client talks to a real server over HTTP, as an editor does.

The other tests call the handlers. They stay green if a new version of the MCP library speaks differently on the wire,
which has already broken a release once.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.shared._httpx_utils import create_mcp_http_client

from app import studio_files
from app.api.v1 import ingest as ingest_module
from app.api.v1 import mcp_server
from app.models.schemas import GraphPayload


class _FindsNothing:
    async def extract(self, text, context=None):
        return GraphPayload(nodes=[], edges=[])


@pytest.fixture
def serving(monkeypatch, tmp_path):
    """The MCP server on a port of its own, next to the Studio, as a release has it. Without a slash at the end."""
    manager = StreamableHTTPSessionManager(app=mcp_server.mcp_server, stateless=True)
    monkeypatch.setattr(mcp_server, "mcp_session_manager", manager)
    app = FastAPI()
    mcp_server.mount(app)
    (tmp_path / "index.html").write_text("the Studio")
    monkeypatch.setattr(studio_files, "FILES", tmp_path)
    studio_files.mount(app)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off"))

    @asynccontextmanager
    async def serve():
        async with manager.run():
            running = asyncio.create_task(server.serve())
            while not server.started:
                await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}{mcp_server.PATH}"
            server.should_exit = True
            await running

    return serve


@asynccontextmanager
async def _connected(address: str, key: str, mode: str, **headers: str):
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {key}", **headers}) as http:
        async with Client(streamable_http_client(address, http_client=http), mode=mode) as client:
            yield client


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_everything_an_editor_does(auth_world, openai_stub, monkeypatch, serving, mode):
    """"legacy" is the handshake that most editors use today, "auto" what newer ones try first."""
    monkeypatch.setattr(ingest_module, "_compressor", _FindsNothing())
    openai_stub.reply = lambda messages: (
        '{"is_sufficient": true, "confidence": 0.9}' if "is_sufficient" in str(messages) else "At 2 pm [n1]."
    )
    kb = await auth_world.create_kb()
    steward = await auth_world.client.post(
        f"/api/v1/agents/{kb['id']}/service-accounts", json={"name": "editor", "role": "steward"},
        headers=auth_world.headers(auth_world.owner_key),
    )
    async with serving() as address, _connected(address, steward.json()["api_key"], mode) as client:
        assert client.instructions == mcp_server.SERVER_INSTRUCTIONS
        assert client.server_info.name == "spaider"
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert tools == {tool.name for tool in await mcp_server.list_tools()} and len(tools) == 9

        called = set()

        async def call(name: str, **arguments) -> str:
            called.add(name)
            result = await client.call_tool(name, arguments)
            assert not result.is_error, result.content
            return result.content[0].text

        await call("spaider.ingest_fact", text="The canteen closes at 2 pm.", source="test", metadata={"room": 4})
        await call("spaider.remember", content="The printer is on floor 3.", idempotency_key="once")
        async with auth_world.driver.session() as session:
            await session.run("CALL db.index.fulltext.awaitEventuallyConsistentIndexRefresh()")
        [hit, *_] = json.loads(await call("spaider.recall", query="When does the canteen close?"))
        assert "2 pm" in hit["text"]
        assert "2 pm" in await call("spaider.query", question="When does the canteen close?")
        assert "2 pm" in await call("spaider.list_recent", limit=5)
        await call("spaider.feedback", used_node_ids=[hit["id"]], success=True)
        for name in ("spaider.status", "spaider.sleep_report", "spaider.compact"):
            assert await call(name)
        assert called == tools
        await client.list_resources()

        # An error of a tool is an answer, not a broken connection.
        refused = await client.call_tool("spaider.recall", {"query": ""})
        assert refused.is_error and "required" in refused.content[0].text
        assert not (await client.call_tool("spaider.status", {})).is_error


@pytest.mark.parametrize("key", ["sk-of-nobody", ""])
async def test_a_wrong_key_gets_nothing(auth_world, serving, key):
    asked = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"Accept": "application/json, text/event-stream"} | ({"Authorization": f"Bearer {key}"} if key else {})
    async with serving() as address:
        async with httpx.AsyncClient() as http:
            response = await http.post(address, json=asked, headers=headers)
        assert response.status_code == 401 and "spaider.recall" not in response.text
        with pytest.raises(BaseException) as failed:  # noqa: B017, PT011 — the library wraps it in a group
            async with _connected(address, key or "x", "legacy") as client:
                await client.list_tools()
    assert not isinstance(failed.value, (KeyboardInterrupt, SystemExit))


async def test_it_answers_under_any_name(auth_world, serving):
    """Colleagues reach it by the name of the machine or through a proxy. The key protects it, not the name."""
    kb = await auth_world.create_kb()
    async with serving() as address, _connected(address, kb["api_key"], "legacy", Host="memory.example:8000") as client:
        assert (await client.list_tools()).tools
