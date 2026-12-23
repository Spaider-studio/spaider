"""The clients and the API agree on every call.

``contract/openapi.json`` is a snapshot of what the server really offers, written by
``scripts/gen_api_docs.py`` and checked in CI. Each client method is called here against
a stand-in that only knows this file: a route, a parameter or a field that the server
does not have fails, and the client must understand an answer made from the schema.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
from functools import partial
from pathlib import Path
from typing import Any, Optional

import httpx
import pytest

from spaider import AsyncSpaider, Spaider, models

SPEC = json.loads((Path(__file__).resolve().parents[1] / "contract" / "openapi.json").read_text(encoding="utf-8"))

# Every public method, with arguments that use all of its parameters.
CALLS: dict[str, tuple[tuple, dict]] = {
    "ingest": (("text",), {"source": "s", "wait": True}),
    "query": (("question",), {"top_k": 3}),
    "traverse": (("n1",), {"depth": 3}),
    "get_graph": ((), {}),
    "get_node": (("n1",), {}),
    "delete_node": (("n1",), {}),
    "synthesize": ((), {"strategy": "all", "max_samples": 5, "output_format": "alpaca", "min_confidence": 0.5}),
    "swarm_query": (("question",), {"target_agents": ["kb2"]}),
    "remember": (("content",), {"kind": "note", "session_id": "s", "idempotency_key": "k", "source": "s"}),
    "remember_many": (([{"content": "a"}, {"content": "b"}],), {}),
    "recall": (("query",), {"limit": 3, "federated": True, "kinds": ["note"], "session_id": "s"}),
    "feedback": (("q1", True), {"node_ids": ["n1"]}),
    "sleep": ((), {}),
    "sleep_report": ((), {}),
    "snapshot": ((), {}),
    "request_grant": (
        ("kb2",),
        {"target_kb": "kb1", "node_types": ["A"], "relation_types": ["R"], "expires_at": "2030-01-01T00:00:00Z"},
    ),
    "list_grants": ((), {}),
    "approve_grant": (("g1",), {"max_clearance": 1}),
    "deny_grant": (("g1",), {}),
    "revoke_grant": (("g1",), {}),
    "create_kpr": (("kb2", ["n1"], "title"), {"target_kb": "kb1"}),
    "list_kprs": ((), {"target_kb": "kb1"}),
    "get_kpr": (("k1",), {}),
    "approve_kpr": (("k1",), {}),
    "reject_kpr": (("k1",), {}),
    "revert_kpr": (("k1",), {}),
    "create_finetune": (("openai", "m"), {"data_clearance": 1, "max_examples": 10}),
    "list_finetunes": ((), {}),
    "finetune_status": (("v1",), {}),
    "evaluate_finetune": (("v1", [{"question": "q", "expected": "a"}]), {"min_items": 30}),
    "cancel_finetune": (("v1",), {}),
    "promote_finetune": (("v1",), {}),
    "rollback_finetune": ((), {}),
}
EXPECTED = {
    "ingest": models.IngestResult,
    "query": models.QueryResult,
    "traverse": models.GraphPayload,
    "get_graph": models.GraphPayload,
    "get_node": models.Node,
    "synthesize": models.SynthesisDataset,
    "swarm_query": models.SwarmQueryResult,
}


def _resolve(schema: dict) -> dict:
    while "$ref" in schema:
        schema = SPEC["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    return schema


def _example(schema: dict) -> Any:
    """A value that the schema allows, with every field that it names."""
    schema = _resolve(schema)
    for union in ("anyOf", "oneOf"):
        if union in schema:
            return _example(next(option for option in schema[union] if option.get("type") != "null"))
    kind = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if kind == "object" or "properties" in schema:
        return {name: _example(field) for name, field in schema.get("properties", {}).items()}
    if kind == "array":
        return [_example(schema.get("items", {}))]
    if schema.get("format") == "date-time":
        return "2026-01-01T00:00:00Z"
    return {"integer": 1, "number": 0.5, "boolean": True}.get(kind, "text")


def _check(value: Any, schema: dict, where: str) -> None:
    """Every field exists on the server, and none that it needs is missing."""
    schema = _resolve(schema)
    options = [_resolve(option) for option in schema.get("anyOf", [])]
    if options:
        schema = next((option for option in options if "properties" in option or option.get("type") == "array"), {})
    if isinstance(value, dict) and "properties" in schema:
        unknown = set(value) - set(schema["properties"])
        assert not unknown, f"{where}: the server does not know {sorted(unknown)}"
        missing = set(schema.get("required", [])) - set(value)
        assert not missing, f"{where}: the server needs {sorted(missing)}"
        for name, item in value.items():
            _check(item, schema["properties"][name], f"{where}.{name}")
    if isinstance(value, list):
        for item in value:
            _check(item, schema.get("items", {}), f"{where}[]")


def _operation(method: str, path: str) -> Optional[dict]:
    # A literal path wins over one with a parameter, as on the server.
    for template in sorted(SPEC["paths"], key=lambda template: template.count("{")):
        if re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", template), path):
            if method.lower() in SPEC["paths"][template]:
                return SPEC["paths"][template][method.lower()]
    return None


def _server(request: httpx.Request) -> httpx.Response:
    where = f"{request.method} {request.url.path}"
    operation = _operation(request.method, request.url.path)
    assert operation is not None, f"{where}: the server has no such route"
    known = {parameter["name"] for parameter in operation.get("parameters", []) if parameter["in"] == "query"}
    unknown = set(request.url.params) - known
    assert not unknown, f"{where}: the server does not know the parameters {sorted(unknown)}"
    if request.content:
        _check(json.loads(request.content), operation["requestBody"]["content"]["application/json"]["schema"], where)
    if "/download/" in request.url.path:
        return httpx.Response(200, text='{"messages": []}\n{"messages": ["a\u2028b"]}')
    status, answer = next((code, answer) for code, answer in operation["responses"].items() if code.startswith("2"))
    schema = answer.get("content", {}).get("application/json", {}).get("schema", {})
    # Grants and recall have no schema.
    return httpx.Response(int(status), json=_example(schema) if schema else {"id": "g1", "results": [{"text": "a"}]})


def _public(client: type) -> set[str]:
    return {
        name for name, _ in inspect.getmembers(client, inspect.isfunction) if not name.startswith("_")
    } - {"close", "aclose"}


@pytest.mark.parametrize("client", [Spaider, AsyncSpaider])
def test_every_method_is_checked(client):
    assert _public(client) == set(CALLS)


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.parametrize("client", [Spaider, AsyncSpaider])
def test_a_call_is_one_the_server_understands_and_its_answer_is_understood(client, name):
    args, kwargs = CALLS[name]
    http = httpx.AsyncClient if client is AsyncSpaider else httpx.Client
    connection = http(base_url="http://spaider", transport=httpx.MockTransport(_server))
    result = getattr(client(api_key="ss-k", agent_id="kb1", http_client=connection), name)(*args, **kwargs)
    if client is AsyncSpaider:
        result = asyncio.run(_wait(result))

    if name in EXPECTED:
        assert isinstance(result, EXPECTED[name])


ROOT = Path(__file__).resolve().parents[1]
README = re.findall(r"```python\n(.*?)```", (ROOT / "README.md").read_text(encoding="utf-8"), re.S)


@pytest.mark.parametrize(
    "code",
    [path.read_text(encoding="utf-8") for path in sorted((ROOT / "examples").glob("*.py"))]
    + [block for block in README if "integrations" not in block],
    ids=lambda code: re.sub(r"\W+", "-", code[:40]).strip("-"),
)
def test_the_examples_run(code, monkeypatch, tmp_path):
    for client in ("Client", "AsyncClient"):
        connect = partial(getattr(httpx, client), transport=httpx.MockTransport(_server))
        monkeypatch.setattr(httpx, client, connect)
    for name in ("SPAIDER_API_KEY", "SPAIDER_AGENT_ID", "SPAIDER_OTHER_AGENT_ID"):
        monkeypatch.setenv(name, "x")
    monkeypatch.chdir(tmp_path)

    # The blocks of the README build on each other.
    exec(  # noqa: S102
        compile(code, "example", "exec"),
        {"__name__": "__main__", "Spaider": Spaider, "sp": Spaider(api_key="k", agent_id="kb1")},
    )


async def _wait(result):
    return await result


@pytest.mark.parametrize(
    "model,schema",
    [
        (models.QueryResult, "QueryResult"),
        (models.Edge, "SlimEdge"),
        (models.Node, "NodeResponse"),
        (models.GraphPayload, "GraphResponse"),
        (models.IngestResult, "IngestQueuedResponse"),
        (models.SwarmQueryResult, "SwarmQueryResponse"),
        (models.SynthesisDataset, "SynthesizeResult"),
    ],
)
def test_no_promised_field_is_left_out(model, schema):
    # The path is the server's own, and its status is always "completed".
    left_out = set(SPEC["components"]["schemas"][schema]["required"]) - set(model.model_fields) - {"dataset_path"}
    assert not left_out, f"{model.__name__} lacks {sorted(left_out)}"
