"""Something that SpAIder needs is away: the model, or the database. Said in words that help the reader."""
from __future__ import annotations

from typing import Iterator, Optional

import litellm
from fastapi import HTTPException
from neo4j.exceptions import AuthError, Neo4jError, ServiceUnavailable, SessionExpired

from app.config import settings

DATABASE_AWAY = "The database can't be reached. `spaider doctor` shows what runs, and `spaider up` starts it."
_DATABASE_BROKE = (
    "The database stopped after an error, most often because the disk is full. Make space, then run `spaider down` "
    "and `spaider up`."
)
KEPT = "The text is kept as a note, and becomes facts when the knowledge base is tidied up."


class Outage(RuntimeError):
    """The message is for the person, not for a log."""


def _chain(exc: Optional[BaseException]) -> Iterator[BaseException]:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)


def no_credit(exc: BaseException) -> bool:
    """Most providers send this as "too many requests", but waiting does not help."""
    if not isinstance(exc, (litellm.RateLimitError, litellm.BadRequestError)):
        return False
    said = str(exc).lower()
    # Gemini uses OpenAI's sentence for a limit per minute, and says when to try again.
    return "insufficient_quota" in said or "credit balance" in said or (
        "exceeded your current quota" in said and "retry in" not in said
    )


def _model(exc: BaseException) -> Optional[str]:
    name = str(getattr(exc, "model", None) or "").rpartition("/")[2]
    model = f"the model {name}" if name else "the model"
    if isinstance(exc, (litellm.AuthenticationError, litellm.PermissionDeniedError)):
        return f"The provider of {model} does not accept the API key. Set a working one, then restart SpAIder."
    if isinstance(exc, litellm.NotFoundError) and name and name == settings.embedding_model.rpartition("/")[2]:
        return f"The provider does not have {model}, or not for this key. Check EMBEDDING_API_KEY and EMBEDDING_MODEL."
    if isinstance(exc, litellm.NotFoundError):
        return (
            f"The provider does not have {model}, or not for this API key. `spaider model` shows the one in use "
            "and changes it."
        )
    if no_credit(exc):
        return f"The account at the provider of {model} has no credit left."
    if isinstance(exc, litellm.RateLimitError):
        return f"The provider of {model} gets too many requests from this account. Try again in a minute."
    if isinstance(
        exc,
        (litellm.APIConnectionError, litellm.Timeout, litellm.InternalServerError, litellm.ServiceUnavailableError,
         litellm.BadGatewayError),
    ):
        return f"The provider of {model} can't be reached or has a problem. Try again later."
    return None


def _database(exc: BaseException) -> Optional[str]:
    if isinstance(exc, AuthError):
        return "The database does not accept the password. NEO4J_PASSWORD has to be the one it was set up with."
    if isinstance(exc, (ServiceUnavailable, SessionExpired)):
        return DATABASE_AWAY
    said = str(exc).lower()
    # Neo4j writes nothing more after its log could not be written, and says so until somebody restarts it.
    if isinstance(exc, Neo4jError) and ("needs to be restarted" in said or "could not append transaction" in said):
        return _DATABASE_BROKE
    if isinstance(exc, Neo4jError) and (exc.code or "").endswith("DatabaseUnavailable"):
        return DATABASE_AWAY
    return _DATABASE_BROKE if "no space left on device" in said else None


def outage(exc: BaseException) -> Optional[Outage]:
    """What is away, or None if the failure has another reason."""
    for one in _chain(exc):
        if isinstance(one, Outage):
            return one
        said = _database(one) or _model(one)
        if said:
            return Outage(said)
    return None


def failure(exc: BaseException, said: str = "{}") -> HTTPException:
    """The answer to a request that failed for a reason nobody planned for."""
    away = outage(exc)
    return HTTPException(503, detail=str(away)) if away else HTTPException(500, detail=said.format(exc))
