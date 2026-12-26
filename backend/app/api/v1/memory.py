"""Fast memory paths: write episodes and recall without any LLM call."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator

from app.api.v1.reviews import HELD, hold
from app.core.authorship import author_for
from app.core.authz import Action, Principal, authorize, get_principal, resolve_kb
from app.services.embedding_service import EmbeddingService
from app.services.episode_store import EpisodeInput, EpisodeStore, Location
from app.services.graph_service import get_graph_service
from app.services.recall_service import RecallQuery, RecallService
from app.services.review_service import episodes_draft

router = APIRouter()

MAX_BATCH = 1000


class LocationBody(BaseModel):
    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)
    x: Optional[float] = None
    y: Optional[float] = None
    z: Optional[float] = None

    @model_validator(mode="after")
    def _complete(self) -> "LocationBody":
        if (self.latitude is None or self.longitude is None) and (self.x is None or self.y is None):
            raise ValueError("A location needs latitude and longitude, or x and y.")
        return self

    def to_location(self) -> Location:
        return Location(**self.model_dump())


class EpisodeBody(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    kind: str = Field(default="observation", max_length=64)
    idempotency_key: Optional[str] = Field(default=None, max_length=256)
    session_id: Optional[str] = Field(default=None, max_length=256)
    source: Optional[str] = Field(default=None, max_length=256)
    occurred_at: Optional[datetime] = None
    location: Optional[LocationBody] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    clearance_level: int = Field(default=1, ge=1, le=5)

    @model_validator(mode="after")
    def _reserved_kinds(self) -> "EpisodeBody":
        if self.kind in {"query", "answer", "compaction"}:
            raise ValueError(f"kind '{self.kind}' is reserved")
        return self


class EpisodeBatch(BaseModel):
    agent_id: Optional[str] = None
    episodes: list[EpisodeBody] = Field(min_length=1, max_length=MAX_BATCH)


class RecallBody(BaseModel):
    agent_id: Optional[str] = None
    query: str = Field(default="", max_length=10_000)
    limit: int = Field(default=10, ge=1, le=100)
    kinds: Optional[list[str]] = None
    session_id: Optional[str] = None
    since: Optional[datetime] = None
    until: Optional[datetime] = None
    near: Optional[LocationBody] = None
    radius: float = Field(default=100.0, gt=0)
    federated: bool = False
    as_of: Optional[datetime] = None
    min_relevance: Optional[float] = Field(
        default=None, ge=0, le=1,
        description="Leave out what covers less of the query than this. 0 returns the nearest, however far. "
        "Default: `RECALL_MIN_RELEVANCE` (0.3).",
    )
    meaning: Optional[bool] = Field(
        default=None,
        description="Compare by meaning as well, which takes one request to the embedding model. By default only if "
        "the words fit poorly. true: always. false: never.",
    )


def _driver():
    return get_graph_service()._driver


@router.post("/episodes", status_code=201, responses=HELD)
async def write_episodes(body: EpisodeBatch, auth: Principal = Depends(get_principal)):
    """Store observations. No LLM call. Retrying with the same idempotency key is safe."""
    agent_id = resolve_kb(auth, body.agent_id)
    await authorize(auth, agent_id, Action.WRITE)
    if max(item.clearance_level for item in body.episodes) > auth.clearance_level:
        raise HTTPException(status_code=403, detail="Cannot write above your own clearance.")
    author = await author_for(auth, agent_id)
    episodes = [
        EpisodeInput(
            content=item.content,
            kind=item.kind,
            idempotency_key=item.idempotency_key,
            session_id=item.session_id,
            source=item.source,
            occurred_at=item.occurred_at,
            location=item.location.to_location() if item.location else None,
            metadata=item.metadata,
            clearance_level=item.clearance_level,
            author=author,
        )
        for item in body.episodes
    ]
    if author.needs_review:
        return await hold(agent_id, author, [episodes_draft(episodes)])
    return {"agent_id": agent_id, "episodes": await EpisodeStore(_driver()).write_batch(agent_id, episodes)}


@router.get("/episodes")
async def list_episodes(
    agent_id: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=200),
    auth: Principal = Depends(get_principal),
):
    agent_id = resolve_kb(auth, agent_id)
    await authorize(auth, agent_id, Action.READ)
    return {
        "agent_id": agent_id,
        "episodes": await EpisodeStore(_driver()).recent(agent_id, limit=limit, max_clearance=auth.clearance_level),
    }


@router.post("/recall")
async def recall(body: RecallBody, auth: Principal = Depends(get_principal)):
    """Search what was said, for sub-100 ms use, without a language model.

    If the words fit poorly, one request to the embedding model compares the meaning, and what is closest comes
    first. See `meaning`.

    A number, a name in backticks or quotes, or a rare word brings the statements that hold it. The best hits
    come with `next_to`: what was written right before and after them.

    Every hit says when it was written, by whom and from which source, and who approved it. An empty list means that
    nothing stored fits. `score` is the share of the query that a hit covers.
    Questions that were asked are not returned, unless `kinds` names them (`query`, `answer`).
    """
    agent_id = resolve_kb(auth, body.agent_id)
    await authorize(auth, agent_id, Action.READ)
    results = await RecallService(_driver(), None if body.meaning is False else EmbeddingService().embed).recall(
        RecallQuery(
            agent_id=agent_id,
            text=body.query,
            limit=body.limit,
            clearance=auth.clearance_level,
            kinds=body.kinds,
            session_id=body.session_id,
            since=body.since,
            until=body.until,
            near=body.near.to_location() if body.near else None,
            radius=body.radius,
            federated=body.federated,
            as_of=body.as_of,
            min_relevance=body.min_relevance,
            meaning=body.meaning,
            provenance=True,
            exact=True,
            neighbours=True,
        )
    )
    return {"agent_id": agent_id, "results": results}
