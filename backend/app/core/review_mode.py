"""
Whether new statements need a person's approval before the memory uses them.

Set per knowledge base:

* ``off``           everyone who may write, writes (the default)
* ``contributors``  writers without edit rights propose instead
* ``everyone``      nothing is written without a second look
"""
from __future__ import annotations

from enum import Enum


class ReviewMode(str, Enum):
    OFF = "off"
    CONTRIBUTORS = "contributors"
    EVERYONE = "everyone"

    def holds(self, can_edit: bool) -> bool:
        return self is ReviewMode.EVERYONE or (self is ReviewMode.CONTRIBUTORS and not can_edit)


class ReviewRequired(RuntimeError):
    """A write that must be proposed reached the store. Seeing this is a bug in the caller."""


async def get_review_mode(driver, agent_id: str) -> ReviewMode:
    async with driver.session() as session:
        record = await (
            await session.run("MATCH (a:SystemAgent {agent_id: $kb}) RETURN a.review_mode AS mode", kb=agent_id)
        ).single()
    return ReviewMode(record["mode"]) if record and record["mode"] else ReviewMode.OFF
