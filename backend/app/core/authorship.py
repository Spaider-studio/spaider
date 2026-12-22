"""
Who wrote something, and what they may do to what is already there.

Adding a statement needs WRITE. Taking one away needs EDIT, and that stays true
when the removal is a side effect: a new fact that contradicts an old one may
only retire it if its author could have edited it.

The author travels with the work, because extraction and contradiction checks
run later, in a queue or in the sleep cycle, where there is no caller to ask.
``None`` stands for the system itself, and for data written before authors were
recorded.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.core.authz import Action, Principal, can

# Above every clearance level, for work the system does on its own behalf.
_UNRESTRICTED = 99


@dataclass(frozen=True)
class Author:
    id: str
    clearance: int = 1
    can_edit: bool = False

    def as_dict(self) -> dict:
        return {"id": self.id, "clearance": self.clearance, "can_edit": self.can_edit}

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> Optional["Author"]:
        if not data or not data.get("id"):
            return None
        return cls(str(data["id"]), int(data.get("clearance") or 1), bool(data.get("can_edit")))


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
    return Author(principal.id, principal.clearance_level, await can(principal, agent_id, Action.EDIT))


def clearance_of(author: Optional[Author]) -> int:
    return author.clearance if author else _UNRESTRICTED


def may_change(author: Optional[Author], written_by: Optional[str]) -> bool:
    """Whether ``author`` may retire or replace something ``written_by`` someone."""
    return author is None or author.can_edit or (written_by is not None and written_by == author.id)
