"""Reviews: approve, reject and undo what others want the memory to believe."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core.authorship import Author, author_for
from app.core.authz import Action, Principal, authorize, can, get_principal, resolve_kb
from app.core.review_mode import ReviewMode, get_review_mode
from app.models.responses import PendingReviewResponse
from app.services import still_true
from app.services.graph_service import get_graph_service
from app.services.review_service import (
    APPLYING,
    GROUPS,
    STATUSES,
    Draft,
    ReviewService,
    propose,
    propose_each,
    set_review_mode,
    text_draft,
)

router = APIRouter()

# For the OpenAPI schema of every route that may hold a write.
HELD = {202: {"model": PendingReviewResponse, "description": "Held: this knowledge base reviews new statements."}}


async def hold(agent_id: str, author: Author, drafts: list[Draft]) -> JSONResponse:
    """The answer to a write that has to be approved first."""
    held = await propose(get_graph_service()._driver, agent_id, author, drafts)
    body = PendingReviewResponse(agent_id=agent_id, proposal_id=held[0]["id"], proposals=held)
    return JSONResponse(status_code=202, content=body.model_dump())


def _service() -> ReviewService:
    from app.api.v1 import ingest

    return ReviewService(get_graph_service()._driver, ingest._pipeline())


class AcceptBody(BaseModel):
    replaces: list[str] = Field(
        default_factory=list, max_length=20,
        description="Statements that are no longer true with this one: a `ref` from `related`, or the sentence itself.",
    )
    via: Optional[str] = Field(default=None, max_length=300, description="Where the decision was made, e.g. a comment.")
    wait: bool = Field(
        default=True,
        description="False to get an answer before the language model is done: 202, with the status `applying`.",
    )


class RejectBody(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=1000, description="Shown to whoever proposed it.")
    via: Optional[str] = Field(default=None, max_length=300)


class DecisionBody(BaseModel):
    via: Optional[str] = Field(default=None, max_length=300)


class ReviewModeBody(BaseModel):
    mode: ReviewMode


def _kb(auth: Principal, agent_id: Optional[str]) -> str:
    agent_id = resolve_kb(auth, agent_id)
    if agent_id is None:
        raise HTTPException(status_code=422, detail="Name the knowledge base with agent_id.")
    return agent_id


@router.get("")
async def list_reviews(
    agent_id: Optional[str] = Query(default=None),
    status: str = Query(default="open", description=f"One of {', '.join(STATUSES)}, or 'decided' or 'all'."),
    limit: int = Query(default=100, ge=1, le=500),
    before: Optional[str] = Query(default=None, max_length=64, description="The id of the last entry you have."),
    auth: Principal = Depends(get_principal),
):
    """
    Proposals waiting for a decision, newest first. Without edit rights, only your own.

    `actions` says what you may do with each: accept, reject, keep-both, revert, erase.
    `more` is true if there are older ones, which `before` asks for.
    """
    if status not in (*STATUSES, *GROUPS):
        raise HTTPException(
            status_code=422, detail=f"status must be one of {', '.join(STATUSES)}, or 'decided' or 'all'."
        )
    agent_id = _kb(auth, agent_id)
    page = await _service().list_for(auth, agent_id, wanted=status, limit=limit, before=before)
    return {"agent_id": agent_id, **page}


class Statement(BaseModel):
    text: str = Field(min_length=1, description="At most 20,000 characters.")
    source: Optional[str] = Field(default=None, max_length=300, description="Where it is from, e.g. a file and a date.")


class ProposeBody(BaseModel):
    agent_id: Optional[str] = None
    statements: list[Statement] = Field(min_length=1, max_length=100)


@router.post("")
async def propose_statements(body: ProposeBody, auth: Principal = Depends(get_principal)):
    """
    Propose statements for approval, also in a knowledge base that does not review what is written.

    For what somebody brings along, such as old notes. No language model reads them before a person approves them.
    The answer has one entry per statement, in the same order. `status` is `waiting`, `known` if you proposed the
    same text before, whatever was decided, or `refused` with a `reason`, for example because it contains a key.
    """
    agent_id = _kb(auth, body.agent_id)
    await authorize(auth, agent_id, Action.WRITE)
    author = await author_for(auth, agent_id)
    drafts = [text_draft(item.text, item.source) for item in body.statements]
    answers = await propose_each(get_graph_service()._driver, agent_id, author, drafts)
    return {"agent_id": agent_id, "statements": answers}


@router.get("/count")
async def count_reviews(auth: Principal = Depends(get_principal)):
    """How many proposals wait for your decision, in all your knowledge bases."""
    waiting = await _service().count_waiting(auth)
    return {"waiting": sum(row["waiting"] for row in waiting), "knowledge_bases": waiting}


@router.get("/mode")
async def read_review_mode(agent_id: Optional[str] = Query(default=None), auth: Principal = Depends(get_principal)):
    agent_id = _kb(auth, agent_id)
    await authorize(auth, agent_id, Action.READ)
    mode = await get_review_mode(get_graph_service()._driver, agent_id)
    return {"agent_id": agent_id, "mode": mode.value, "may_change": await can(auth, agent_id, Action.MANAGE)}


@router.put("/mode")
async def write_review_mode(
    body: ReviewModeBody, agent_id: Optional[str] = Query(default=None), auth: Principal = Depends(get_principal)
):
    """
    Whose new statements wait for approval: nobody's (`off`), those of writers
    without edit rights (`contributors`), or `everyone`'s. Stewards only.

    In a knowledge base made with 0.7 or later, "Supersede updates" is on while reviews are, until somebody sets it.
    `supersede` says whether it is on now.
    """
    agent_id = _kb(auth, agent_id)
    await authorize(auth, agent_id, Action.MANAGE)
    supersede = await set_review_mode(get_graph_service()._driver, agent_id, body.mode, auth.id)
    return {"agent_id": agent_id, "mode": body.mode.value, "supersede": supersede}


class StillTrueSettings(BaseModel):
    after_days: int = Field(ge=0, le=3650, description="After how many days without use to ask. 0 switches it off.")


class StillTrueAnswer(BaseModel):
    still_true: bool = Field(description="false retires the fact: it is withheld like one that was replaced.")
    via: Optional[str] = Field(default=None, max_length=300)


@router.get("/still-true")
async def list_still_true(
    agent_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    auth: Principal = Depends(get_principal),
):
    """
    Facts that nobody wrote, confirmed or used for a long time, oldest first. `total` counts all of them.

    Nothing happens to them by itself. Someone with edit rights keeps or retires each.
    """
    agent_id = _kb(auth, agent_id)
    await authorize(auth, agent_id, Action.READ)
    found = await still_true.questions(get_graph_service()._driver, auth, agent_id, limit)
    return {
        "agent_id": agent_id, **found,
        "may_decide": await _service().may_decide(auth, agent_id),
        "may_change": await can(auth, agent_id, Action.MANAGE),
    }


@router.put("/still-true")
async def change_still_true(
    body: StillTrueSettings, agent_id: Optional[str] = Query(default=None), auth: Principal = Depends(get_principal)
):
    """After how many days without use this knowledge base asks. Stewards only."""
    agent_id = _kb(auth, agent_id)
    await authorize(auth, agent_id, Action.MANAGE)
    await still_true.set_after_days(get_graph_service()._driver, agent_id, body.after_days)
    return {"agent_id": agent_id, "after_days": body.after_days}


@router.post("/still-true/{fact_id}")
async def answer_still_true(
    fact_id: str, body: StillTrueAnswer, agent_id: Optional[str] = Query(default=None),
    auth: Principal = Depends(get_principal),
):
    """Keep a fact as it is, or retire it. Returns the decision, which `POST /reviews/{id}/revert` takes back."""
    agent_id = _kb(auth, agent_id)
    await authorize(auth, agent_id, Action.READ)
    if not await _service().may_decide(auth, agent_id):
        raise HTTPException(status_code=403, detail="Only a person with edit rights can decide this.")
    driver = get_graph_service()._driver
    decision = await still_true.answer(
        driver, auth, agent_id, fact_id, still_true=body.still_true, via=body.via
    )
    return await _service().get(auth, decision)


@router.get("/{proposal_id}")
async def get_review(proposal_id: str, auth: Principal = Depends(get_principal)):
    """One proposal in full, with similar statements the memory holds now."""
    return await _service().get(auth, proposal_id)


@router.post("/{proposal_id}/accept", responses={202: {"description": "Being written, if you asked not to wait."}})
async def accept_review(proposal_id: str, body: AcceptBody, auth: Principal = Depends(get_principal)):
    """
    Write it. For a dispute, the new statement wins.

    Needs a person with edit rights, or a steward, other than whoever proposed it.
    Org admins may decide their own.
    """
    view = await _service().accept(auth, proposal_id, replaces=body.replaces, via=body.via, wait=body.wait)
    return JSONResponse(status_code=202, content=view) if view["status"] == APPLYING else view


@router.post("/{proposal_id}/reject")
async def reject_review(proposal_id: str, body: RejectBody, auth: Principal = Depends(get_principal)):
    """Leave the memory as it is. For a dispute, the new statement is retired and the old one stays."""
    return await _service().reject(auth, proposal_id, reason=body.reason, via=body.via)


@router.post("/{proposal_id}/keep-both")
async def keep_both(proposal_id: str, body: DecisionBody, auth: Principal = Depends(get_principal)):
    """Close a dispute because both statements hold."""
    return await _service().keep_both(auth, proposal_id, via=body.via)


@router.post("/{proposal_id}/revert")
async def revert_review(proposal_id: str, body: DecisionBody, auth: Principal = Depends(get_principal)):
    """Undo a decision: remove what it added and bring back what it retired."""
    return await _service().revert(auth, proposal_id, via=body.via)


@router.delete("/{proposal_id}/text", status_code=204)
async def erase_review_text(proposal_id: str, auth: Principal = Depends(get_principal)):
    """Delete the text of a decided proposal. The decision itself stays on record."""
    await _service().erase(auth, proposal_id)
    return Response(status_code=204)
