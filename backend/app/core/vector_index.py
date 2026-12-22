"""Help for vector indexes that hold every KB and cannot be filtered by KB."""
from __future__ import annotations


async def window_was_full(session, index: str, k: int, embedding: list[float]) -> bool:
    """Did the index have at least ``k`` entries to offer?

    If not, a search that asked for ``k`` has already seen everything the index
    holds, and an exact scan of the KB cannot find more.
    """
    result = await session.run(
        "CALL db.index.vector.queryNodes($index, $k, $embedding) YIELD node RETURN count(node) AS found",
        index=index, k=k, embedding=embedding,
    )
    record = await result.single()
    return record is not None and record["found"] >= k
