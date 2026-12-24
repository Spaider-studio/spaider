"""What the audit log hands back, and when it cannot answer."""
from __future__ import annotations

import json
from typing import Any, Optional

# The last run of a page: when its last event was, and its id. The next page starts after it.
Before = Optional[tuple[str, str]]

# If several events of a run have the same time, one of these is the last.
FINAL_EVENTS = ("ingest_completed", "ingest_failed", "query_answered", "query_failed")


# What counts as use, by the event that begins it.
USE = {
    "ingest_received": "written", "ingest_queued": "written", "note_stored": "written",
    "query_received": "asked", "memory_searched": "asked",
}


def _field(payload: Any, name: str) -> Optional[str]:
    try:
        found = json.loads(payload) if isinstance(payload, str) else payload
    except ValueError:
        return None
    value = found.get(name) if isinstance(found, dict) else None
    return value if isinstance(value, str) and value else None


def about(first_payload: Any, last_payload: Any) -> dict:
    """Where a run says its text came from, and who did it: whoever decided last, else whoever began."""
    return {
        "source": _field(first_payload, "source"),
        "by": _field(last_payload, "actor_id") or _field(first_payload, "actor_id"),
    }


def quotes(payload: Any, text: str) -> bool:
    """Whether the answer in an audit entry contains ``text``."""
    try:
        answer = json.loads(payload).get("answer")
    except (TypeError, ValueError, AttributeError):
        return False
    return isinstance(answer, str) and text.strip().lower() in answer.lower()


class AuditStoreUnavailable(RuntimeError):
    """ClickHouse failed and the Kafka fallback found nothing either.

    An empty list would then be a guess that looks like an answer, so callers
    report the store as unavailable instead.
    """


class AuditResult(list):
    """Audit records and where they came from.

    ``complete`` is False for the Kafka fallback, which only holds what Kafka
    still retains (seven days), so the caller can say the list may be partial.
    """

    def __init__(self, items=(), *, source: str = "clickhouse", complete: bool = True) -> None:
        super().__init__(items)
        self.source = source
        self.complete = complete
