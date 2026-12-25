"""What people read when the model or the database is away. The errors are those of the real libraries."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import litellm
import pytest
from neo4j.exceptions import AuthError, Neo4jError, ServiceUnavailable

from app.lib.outage import failure, outage
from app.services.compressor import ExtractionError, SemanticCompressor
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


@pytest.mark.parametrize(
    "exc, said",
    [
        # Gemini uses the sentence of OpenAI for a limit per minute.
        (_error(litellm.RateLimitError, "You exceeded your current quota. Please retry in 22s."), "in a minute"),
        (_error(litellm.RateLimitError, "Limit 500. Visit platform.openai.com/account/billing"), "in a minute"),
        # Anthropic calls an empty account a bad request.
        (_error(litellm.BadRequestError, "Your credit balance is too low to access the API"), "no credit left"),
        (AuthError("The client is unauthorized due to authentication failure."), "NEO4J_PASSWORD"),
    ],
)
def test_providers_say_it_in_different_ways(exc, said):
    assert said in str(outage(exc))


def test_an_error_that_was_cut_off_on_purpose_is_not_dug_up():
    try:
        try:
            raise ServiceUnavailable("gone")
        except ServiceUnavailable:
            raise ValueError("a mistake in the request") from None
    except ValueError as exc:
        assert outage(exc) is None


@pytest.mark.parametrize("length, broken", [(40, 1), (3000, 1), (3000, 99)])
async def test_a_long_text_is_as_safe_as_a_short_one(monkeypatch, length, broken):
    """In parts, one missing part would be lost for good. As a whole, it waits."""
    calls = 0

    async def provider(**_):
        nonlocal calls
        calls += 1
        if calls <= broken:
            raise NO_CREDIT
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content='{"nodes": []}'))])

    monkeypatch.setattr("app.services.compressor.acompletion_with_retry", provider)
    monkeypatch.setattr(SemanticCompressor, "_get_cached_payload", AsyncMock(return_value=None))
    with pytest.raises(ExtractionError) as failed:
        await SemanticCompressor().extract("Ada leads Orion. " * (length // 17))
    assert is_outage(failed.value)
    assert "no credit left" in str(outage(failed.value))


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
