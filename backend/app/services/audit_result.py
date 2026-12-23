"""What the audit log hands back, and when it cannot answer."""
from __future__ import annotations

import json
from typing import Any, Optional

# The last run of a page: when its last event was, and its id. The next page starts after it.
Before = Optional[tuple[str, str]]

# If several events of a run have the same time, one of these is the last.
FINAL_EVENTS = ("ingest_completed", "ingest_failed", "query_answered", "query_failed")


def source_of(payload: Any) -> Optional[str]:
    """Where a run says its text came from, if it does."""
    try:
        found = json.loads(payload) if isinstance(payload, str) else payload
    except ValueError:
        return None
    source = found.get("source") if isinstance(found, dict) else None
    return source if isinstance(source, str) and source else None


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
