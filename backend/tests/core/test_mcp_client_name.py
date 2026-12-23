"""What an MCP client writes says which client wrote it."""
from __future__ import annotations

from contextlib import asynccontextmanager

import httpx
import pytest
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from app.api.v1 import mcp_server

VERSION = "2026-07-28"


@asynccontextmanager
async def _client(auth_world, monkeypatch):
    kb = await auth_world.create_kb()
    manager = StreamableHTTPSessionManager(app=mcp_server.mcp_server, stateless=True)
    monkeypatch.setattr(mcp_server, "mcp_session_manager", manager)
    transport = httpx.ASGITransport(app=mcp_server.mcp_app)

    async def remember(headers: dict, meta: dict | None = None) -> str:
        """Remember something and return the source it was stored with."""
        params = {"name": "spaider.remember", "arguments": {"content": f"note {headers} {meta}"}}
        response = await client.post(
            "/",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params | ({"_meta": meta} if meta else {})},
            headers={"Authorization": f"Bearer {kb['api_key']}", "Accept": "application/json, text/event-stream"} | headers,
        )
        assert response.status_code == 200 and '"isError":false' in response.text, response.text
        owner = auth_world.headers(auth_world.owner_key)
        listed = await auth_world.client.get("/api/v1/episodes", params={"agent_id": kb["id"]}, headers=owner)
        return listed.json()["episodes"][0]["source"]

    async with manager.run(), httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield remember


@pytest.mark.parametrize(
    "headers,source",
    [
        ({"X-Spaider-Client": "cursor", "User-Agent": "node"}, "cursor"),
        ({"User-Agent": "claude-code/2.1.0 (cli)"}, "claude-code"),
        ({"User-Agent": "python-httpx/0.28"}, "mcp"),
        ({"X-Spaider-Client": "<b>My Editor</b>\t1"}, "b-my-editor-b-1"),
    ],
)
async def test_a_client_that_says_its_name_in_a_header(auth_world, monkeypatch, headers, source):
    async with _client(auth_world, monkeypatch) as remember:
        assert await remember(headers) == source


async def test_a_client_that_names_itself_with_each_call(auth_world, monkeypatch):
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "Visual Studio Code", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers = {
        "MCP-Protocol-Version": VERSION, "Mcp-Method": "tools/call", "Mcp-Name": "spaider.remember",
        "X-Spaider-Client": "vscode",
    }
    async with _client(auth_world, monkeypatch) as remember:
        assert await remember(headers, meta) == "visual-studio-code"
