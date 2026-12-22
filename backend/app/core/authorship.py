"""
Who wrote something, and what they may do to what is already there.

Adding a statement needs WRITE. Taking one away needs EDIT, and that stays true
when the removal is a side effect: a new fact that contradicts an old one may
only retire it if its author could have edited it.

The author travels with the work, because extraction and contradiction checks
run later, in a queue or in the sleep cycle, where there is no caller to ask.
``None`` stands for the system itself, and for data written before authors were
recorded.

``needs_review`` marks an author whose writes must be approved first. Routes turn
those into proposals, and the stores refuse them, so a route that forgets to ask
fails instead of writing.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.core.authz import Action, Principal, can
from app.core.review_mode import ReviewRequired, get_review_mode

# Above every clearance level, for work the system does on its own behalf.
_UNRESTRICTED = 99


@dataclass(frozen=True)
class Author:
    id: str
    clearance: int = 1
    can_edit: bool = False
    needs_review: bool = False

    def as_dict(self) -> dict:
        return {
            "id": self.id, "clearance": self.clearance, "can_edit": self.can_edit, "needs_review": self.needs_review
        }

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> Optional["Author"]:
        if not data or not data.get("id"):
            return None
        return cls(
            str(data["id"]), int(data.get("clearance") or 1), bool(data.get("can_edit")), bool(data.get("needs_review"))
        )


@dataclass(frozen=True)
class Origin:
    """Where a payload came from. Stamped on the nodes and edges it creates."""

    author: Optional[Author] = None
    episode_id: Optional[str] = None

    def as_params(self) -> dict:
        author = self.author
        return {
            "author_id": author.id if author else None,
            "author_clearance": author.clearance if author else None,
            "author_can_edit": author.can_edit if author else None,
            "episode_id": self.episode_id,
        }


async def author_for(principal: Principal, agent_id: str) -> Author:
    from app.services.graph_service import get_graph_service

    can_edit = await can(principal, agent_id, Action.EDIT)
    mode = await get_review_mode(get_graph_service()._driver, agent_id)
    return Author(principal.id, principal.clearance_level, can_edit, mode.holds(can_edit))


def refuse_unreviewed(author: Optional[Author]) -> None:
    if author is not None and author.needs_review:
        raise ReviewRequired("This knowledge base reviews new statements; propose this one instead of writing it.")


def clearance_of(author: Optional[Author]) -> int:
    return author.clearance if author else _UNRESTRICTED


def may_change(author: Optional[Author], written_by: Optional[str]) -> bool:
    """Whether ``author`` may retire or replace something ``written_by`` someone."""
    return author is None or author.can_edit or (written_by is not None and written_by == author.id)
