"""
Exporting a knowledge base to a file, and importing it again.

The file holds every stored field, so what was retired, dated or protected when
it was written is so again when it is read. It is NDJSON: one ``metadata`` line,
then ``node``, ``edge``, ``episode``, ``interaction`` and ``informed_by`` lines.

Importing only adds. An entry the knowledge base already has keeps the state it
has there, so an older file cannot bring back what was retired since. Two kinds
of record stay behind: past questions and answers are in the file but are not
imported, and proposals with the record that lets a decision be undone are not
in the file.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from app.config import settings
from app.core.hashing import hash_embed
from app.models.schemas import Agent, Node
from app.services.entity_resolver import build_embed_text
from app.services.graph_service import node_text_fields
from app.services.text_origin import renamed

logger = logging.getLogger(__name__)

FORMAT = "1.1"
# 0.5 and earlier: no descriptions, no retired flags, no episodes.
_OLD_FORMATS = ("1.0",)
OLD_FORMAT_WARNING = (
    "This file was written by SpAIder 0.5 or earlier. It does not say which facts were retired, "
    "so all of them were imported as current. It also holds no episodes."
)

BATCH = 500
_FETCH = 1000
# Settings that belong to the memory rather than to the installation.
_SETTINGS = ("memory_mode", "supersede", "consolidation_interval_hours", "review_mode")
# Which worker holds a node right now.
_NOT_EXPORTED = ("claimed_by", "lease_expires")
# Fields holding the id of another entry in the same file.
_REFERENCES = ("superseded_by", "disputed_by", "episode_id", "episode_ids")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_VISIBLE = "coalesce({v}.clearance_level, 1) <= $clearance"

_NODES = f"""
MATCH (n:SpaiderNode {{agent_id: $kb}}) WHERE {_VISIBLE.format(v="n")}
RETURN n {{.*, embedding: CASE WHEN $embeddings THEN n.embedding END}} AS data
"""
_EDGES = f"""
MATCH (a:SpaiderNode {{agent_id: $kb}})-[r:RELATION]->(b:SpaiderNode {{agent_id: $kb}})
WHERE {_VISIBLE.format(v="a")} AND {_VISIBLE.format(v="b")}
RETURN r {{.*, source_id: a.id, target_id: b.id}} AS data
"""
_EPISODES = f"""
MATCH (e:Episode {{agent_id: $kb}}) WHERE {_VISIBLE.format(v="e")}
RETURN e {{.*, hash_embedding: null, location: CASE
    WHEN e.location IS NULL THEN null
    WHEN e.location.srid = 4326 THEN {{latitude: e.location.latitude, longitude: e.location.longitude}}
    ELSE {{x: e.location.x, y: e.location.y, z: e.location.z}} END}} AS data
"""
_INTERACTIONS = """
MATCH (i:InteractionNode {agent_id: $kb})
RETURN i {.id, .session_id, .question, .answer_summary, .timestamp, .agent_id} AS data
"""
_INFORMED_BY = """
MATCH (i:InteractionNode {agent_id: $kb})-[:INFORMED_BY]->(n:SpaiderNode)
RETURN {interaction_node_id: i.id, spaider_node_id: n.id} AS data
"""

_ADD_NODES = """
UNWIND $rows AS row
MERGE (n:SpaiderNode {agent_id: $kb, id: row.id})
ON CREATE SET n += row.props, n.created_at = coalesce(row.props.created_at, $now),
              n.updated_at = coalesce(row.props.updated_at, $now)
"""
_ADD_EDGES = """
UNWIND $rows AS row
MATCH (a:SpaiderNode {agent_id: $kb, id: row.source}), (b:SpaiderNode {agent_id: $kb, id: row.target})
MERGE (a)-[r:RELATION {id: row.id}]->(b)
ON CREATE SET r += row.props, r.created_at = coalesce(row.props.created_at, $now),
              r.recorded_at = coalesce(row.props.recorded_at, row.props.created_at, $now),
              r.valid_from = coalesce(row.props.valid_from, row.props.created_at, $now)
RETURN count(r) AS found
"""
_ADD_EPISODES = """
UNWIND $rows AS row
MERGE (e:Episode {agent_id: $kb, idempotency_key: row.key})
ON CREATE SET e += row.props, e.id = row.id, e.hash_embedding = row.embedding,
              e.recorded_at = coalesce(row.props.recorded_at, $now),
              e.occurred_at = coalesce(row.props.occurred_at, row.props.recorded_at, $now),
              e.status = coalesce(row.props.status, 'new'),
              e.location = CASE WHEN row.location IS NULL THEN null ELSE point(row.location) END
"""
_BIND = """
MATCH (agent:SystemAgent {agent_id: $kb}), (n:SpaiderNode {agent_id: $kb})
WHERE NOT (n)-[:BELONGS_TO_AGENT]->(agent)
MERGE (n)-[:BELONGS_TO_AGENT]->(agent)
"""


def _line(kind: str, data: dict) -> str:
    kept = {key: value for key, value in data.items() if value is not None and key not in _NOT_EXPORTED}
    # Neo4j date types become ISO text.
    return json.dumps({"type": kind, "data": kept}, ensure_ascii=False, default=str) + "\n"


async def export_lines(driver, agent: Agent, *, embeddings: bool, clearance: int) -> AsyncIterator[str]:
    """Everything ``clearance`` may see, one record in memory at a time."""
    async with driver.session() as session:
        record = await (
            await session.run("MATCH (a:SystemAgent {agent_id: $kb}) RETURN properties(a) AS p", kb=agent.id)
        ).single()
    stored = record["p"] if record else {}
    yield _line("metadata", {
        "format_version": FORMAT,
        "agent_id": agent.id,
        "agent_name": agent.name,
        "agent_description": agent.description,
        "tenant_id": agent.tenant_id,
        "clearance_level": agent.clearance_level,
        "interaction_memory": agent.interaction_memory,
        "created_at": agent.created_at,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "include_embeddings": embeddings,
        "settings": {name: stored[name] for name in _SETTINGS if stored.get(name) is not None},
    })
    parts = [("node", _NODES), ("edge", _EDGES), ("episode", _EPISODES)]
    # Past answers do not carry a level of their own. They may draw on
    # everything the knowledge base holds.
    if clearance >= agent.clearance_level:
        parts += [("interaction", _INTERACTIONS), ("informed_by", _INFORMED_BY)]
    for kind, cypher in parts:
        async with driver.session(fetch_size=_FETCH) as session:
            async for record in await session.run(cypher, kb=agent.id, clearance=clearance, embeddings=embeddings):
                yield _line(kind, record["data"])


async def restore_settings(driver, agent_id: str, metadata: dict) -> None:
    """Give a knowledge base created from a file the settings it had."""
    from app.core.review_mode import ReviewMode

    found = metadata.get("settings")
    found = found if isinstance(found, dict) else {}
    interval = found.get("consolidation_interval_hours")
    values = {
        "memory_mode": found.get("memory_mode") if found.get("memory_mode") in ("on", "off")
        else settings.default_memory_mode,
        "supersede": found["supersede"] if isinstance(found.get("supersede"), bool)
        else bool(settings.default_supersession),
        "consolidation_interval_hours": interval if isinstance(interval, int) and interval >= 0
        else settings.default_consolidation_interval_hours,
        "review_mode": found.get("review_mode") if found.get("review_mode") in {m.value for m in ReviewMode} else None,
    }
    async with driver.session() as session:
        await session.run("MATCH (a:SystemAgent {agent_id: $kb}) SET a += $values", kb=agent_id, values=values)


def _storable(value: Any) -> bool:
    if isinstance(value, bool) or isinstance(value, (str, float)):
        return True
    if isinstance(value, int):
        return -(2**63) <= value < 2**63
    if isinstance(value, list):
        return len({type(item) for item in value}) <= 1 and all(
            not isinstance(item, list) and _storable(item) for item in value
        )
    return False


def _level(value: Any) -> int:
    """A clearance level. One that cannot be read becomes the highest."""
    if value is None:
        return 1
    return value if type(value) is int and 1 <= value <= 5 else 5


class Importer:
    """Adds the lines of one file to one knowledge base.

    With ``copy`` every entry gets a new id, derived from the target and the old
    one: a file can be imported next to its original, and twice without doubling.
    """

    def __init__(
        self,
        driver,
        agent_id: str,
        *,
        format_version: str,
        copy: bool,
        embed: Callable[[list[str]], Awaitable[list[list[float]]]],
    ) -> None:
        self._driver = driver
        self._kb = agent_id
        self._old = format_version in _OLD_FORMATS
        self._copy = copy
        self._embed = embed
        self._now = datetime.now(timezone.utc).isoformat()
        self._rows: dict[str, list[dict]] = {"node": [], "edge": [], "episode": []}
        self._not_embedded = 0
        self.added = {"node": 0, "edge": 0, "episode": 0}
        self.unchanged = 0
        self.skipped = 0

    async def add(self, kind: str, data: Any) -> None:
        row = self._row(kind, data) if kind in self._rows and isinstance(data, dict) else None
        if row is None:
            self.skipped += 1
            return
        self._rows[kind].append(row)
        if len(self._rows[kind]) >= BATCH:
            await self._flush(kind)

    async def finish(self) -> list[str]:
        """Write what is left. Returns what the person importing should know."""
        for kind in self._rows:
            await self._flush(kind)
        async with self._driver.session() as session:
            await session.run(_BIND, kb=self._kb)
        warnings = [OLD_FORMAT_WARNING] if self._old else []
        if self._not_embedded:
            warnings.append(
                f"{self._not_embedded} entries could not be embedded, so search by meaning does not find them. "
                f"Repair with: python -m app.scripts.reembed_agent --agent-id {self._kb}"
            )
        return warnings

    def _id(self, old: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"spaider:{self._kb}:{old}")) if self._copy else old

    def _props(self, data: dict) -> dict:
        props = {key: value for key, value in data.items() if _NAME.fullmatch(key) and _storable(value)}
        for key in (*_NOT_EXPORTED, "id", "embedding", "hash_embedding", "location"):
            props.pop(key, None)
        for key in _REFERENCES:
            value = props.get(key)
            if isinstance(value, str):
                props[key] = self._id(value)
            elif isinstance(value, list):
                props[key] = [self._id(item) for item in value if isinstance(item, str)]
        if isinstance(data.get("properties"), dict):
            props["properties"] = json.dumps(data["properties"])
        props.update(renamed(props, self._id))
        props["agent_id"] = self._kb
        return props

    def _row(self, kind: str, data: dict) -> Optional[dict]:
        identifier = data.get("id")
        if not isinstance(identifier, str) or not identifier:
            return None
        row: dict[str, Any] = {"id": self._id(identifier), "props": self._props(data)}
        props = row["props"]
        if kind == "edge":
            source, target = data.get("source_id"), data.get("target_id")
            if not isinstance(source, str) or not isinstance(target, str) or not isinstance(data.get("relation"), str):
                return None
            props.pop("source_id", None)
            props.pop("target_id", None)
            return {**row, "source": self._id(source), "target": self._id(target)}
        props["clearance_level"] = _level(data.get("clearance_level"))
        if kind == "episode":
            if not isinstance(data.get("content"), str):
                return None
            key = data.get("idempotency_key")
            key = key if isinstance(key, str) and key != identifier else row["id"]
            props.pop("idempotency_key", None)
            place = data.get("location")
            place = {k: v for k, v in place.items() if isinstance(v, (int, float))} if isinstance(place, dict) else None
            return {**row, "key": key, "location": place or None, "embedding": hash_embed(data["content"])}
        if not isinstance(data.get("label"), str):
            return None
        props.setdefault("type", "OTHER")
        if self._old:
            description, source_text = node_text_fields(self._as_node(props))
            props.update({k: v for k, v in (("description", description), ("source_text", source_text)) if v})
        embedding = data.get("embedding")
        if (
            isinstance(embedding, list)
            and len(embedding) == settings.embedding_dimensions
            and all(isinstance(number, (int, float)) for number in embedding)
        ):
            props["embedding"] = [float(number) for number in embedding]
        return row

    @staticmethod
    def _as_node(props: dict) -> Node:
        try:
            properties = json.loads(props.get("properties") or "{}")
        except ValueError:
            properties = {}
        if not isinstance(properties, dict):
            properties = {}
        if props.get("source_text"):
            properties = {**properties, "source_text": props["source_text"]}
        return Node(
            label=props["label"], type=str(props["type"]), description=props.get("description"), properties=properties
        )

    async def _embed_missing(self, rows: list[dict]) -> None:
        missing = [row["props"] for row in rows if "embedding" not in row["props"]]
        if not missing:
            return
        try:
            vectors = await self._embed([build_embed_text(self._as_node(props)) for props in missing])
        except Exception as exc:  # noqa: BLE001 — the text is worth having without its vector
            logger.warning("Import could not embed %d nodes: %s", len(missing), type(exc).__name__)
            self._not_embedded += len(missing)
            return
        for props, vector in zip(missing, vectors):
            props["embedding"] = vector

    async def _flush(self, kind: str) -> None:
        # Edges need both of their nodes.
        if kind == "edge":
            await self._flush("node")
        rows, self._rows[kind] = self._rows[kind], []
        if not rows:
            return
        if kind == "node":
            await self._embed_missing(rows)
        cypher = {"node": _ADD_NODES, "edge": _ADD_EDGES, "episode": _ADD_EPISODES}[kind]
        async with self._driver.session() as session:
            result = await session.run(cypher, rows=rows, kb=self._kb, now=self._now)
            record = await result.single() if kind == "edge" else None
            counters = (await result.consume()).counters
        added = counters.relationships_created if kind == "edge" else counters.nodes_created
        found = record["found"] if record else len(rows)
        self.added[kind] += added
        self.unchanged += found - added
        self.skipped += len(rows) - found
