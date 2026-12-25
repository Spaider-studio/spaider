"""What people read when the model or the database is away. The errors are those of the real libraries."""
from __future__ import annotations

import litellm
import pytest
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from app.lib.outage import failure, outage
from app.services.sleep_service import is_outage


def _error(kind, message, model="openai/gpt-6-luna"):
    return kind(message=message, model=model, llm_provider="openai")


FULL = Neo4jError._hydrate_neo4j(
    code="Neo.DatabaseError.Transaction.TransactionStartFailed",
    message="The database has encountered a critical error, and needs to be restarted.",
)
NO_CREDIT = _error(litellm.RateLimitError, "You exceeded your current quota, please check your plan")


@pytest.mark.parametrize(
    "exc, said",
    [
        (_error(litellm.AuthenticationError, "Incorrect API key provided: sk-abc"), "does not accept the API key"),
        (_error(litellm.NotFoundError, "The model `gpt-6-luna` does not exist"), "`spaider model`"),
        (_error(litellm.NotFoundError, "no such model", "text-embedding-3-small"), "EMBEDDING_MODEL"),
        (NO_CREDIT, "no credit left"),
        (_error(litellm.RateLimitError, "Rate limit reached for requests"), "in a minute"),
        (_error(litellm.InternalServerError, "The server had an error"), "Try again later"),
        (ServiceUnavailable("Couldn't connect to localhost:7687"), "The database can't be reached"),
        (FULL, "the disk is full"),
    ],
)
def test_it_says_what_is_away_and_what_to_do(exc, said, monkeypatch):
    monkeypatch.setattr("app.lib.outage.settings.embedding_model", "text-embedding-3-small")
    answer = failure(exc)
    assert answer.status_code == 503
    assert said in answer.detail
    assert "litellm" not in answer.detail and "sk-abc" not in answer.detail and "neo4j" not in answer.detail.lower()


def test_it_is_found_behind_another_error():
    try:
        try:
            raise ServiceUnavailable("gone")
        except ServiceUnavailable as exc:
            raise RuntimeError("could not write") from exc
    except RuntimeError as exc:
        assert outage(exc) is not None


def test_a_mistake_of_ours_stays_an_error():
    answer = failure(KeyError("kb"), "Could not read it: {}")
    assert (answer.status_code, answer.detail) == (500, "Could not read it: 'kb'")


def test_a_model_that_is_gone_does_not_use_up_the_attempts_of_a_note():
    assert is_outage(_error(litellm.NotFoundError, "The model `gpt-4o-mini` does not exist"))


def test_the_model_is_named_from_real_messages_only():
    assert outage(ValueError("quota of 3 items")) is None
