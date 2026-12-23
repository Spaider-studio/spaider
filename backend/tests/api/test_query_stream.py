"""An answer that is streamed arrives as it was written."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI

from app.api.v1 import query as query_module
from app.core.authz import INSECURE_PRINCIPAL, get_principal

TOKENS = [
    "First line.", "\n\n", "- item one\n", "- item two", "\r\n\r\nSecond", " paragraph",
    "\n", "data: not a field", " ends.",
]


def _events(body: str) -> list[tuple[str, str]]:
    """Reads a stream as the standard describes it."""
    events = []
    for block in body.split("\n\n"):
        if not block:
            continue
        kind, data = "message", []
        for line in block.split("\n"):
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                kind = value
            elif field == "data":
                data.append(value)
            else:
                raise AssertionError(f"not a field: {line!r}")
        events.append((kind, "\n".join(data)))
    return events


async def _ask(monkeypatch, tokens, error=None) -> list[tuple[str, str]]:
    class Service:
        async def stream_query_nl(self, **_):
            for token in tokens:
                yield token
            if error:
                raise error
            yield {"type": "meta", "query_id": "q1", "citations": []}

    async def allow(*_, **__):
        return None

    monkeypatch.setattr(query_module, "_get_query_service", Service)
    monkeypatch.setattr(query_module, "authorize", allow)
    app = FastAPI()
    app.include_router(query_module.router, prefix="/query")
    app.dependency_overrides[get_principal] = lambda: INSECURE_PRINCIPAL
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/query/stream", json={"question": "q", "agent_id": "kb"})
    assert response.status_code == 200, response.text
    return _events(response.text)


@pytest.mark.asyncio
async def test_line_breaks_survive(monkeypatch):
    events = await _ask(monkeypatch, TOKENS)
    answer = "".join(data for kind, data in events if kind == "message" and data != "[DONE]")
    assert answer == "".join(TOKENS).replace("\r\n", "\n")
    assert events[-1] == ("message", "[DONE]")
    assert json.loads(dict(events)["meta"])["query_id"] == "q1"


@pytest.mark.asyncio
async def test_an_error_with_several_lines_is_one_event(monkeypatch):
    events = await _ask(monkeypatch, ["Hal"], error=RuntimeError("no model\n\ntry again"))
    assert events[1:] == [("message", "[ERROR] no model\n\ntry again"), ("message", "[DONE]")]
