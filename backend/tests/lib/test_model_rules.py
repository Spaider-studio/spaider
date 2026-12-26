"""Models refuse settings, and providers switch models off."""
from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, patch

import litellm
import pytest

from app.config import Settings
from app.lib import model_rules
from app.lib.litellm_retry import acompletion_with_retry

ASKED = {"messages": [], "temperature": 0.0, "max_tokens": 40}


@pytest.fixture(autouse=True)
def nothing_learned(monkeypatch):
    monkeypatch.setattr(model_rules, "_refuses", {})


def _refusal(text: str) -> litellm.BadRequestError:
    return litellm.BadRequestError(message=text, model="m", llm_provider="anthropic")


def test_a_model_that_would_think_first_is_told_not_to():
    assert model_rules.fit({"model": "gpt-6-luna", **ASKED}) == {"model": "gpt-6-luna", **ASKED, "reasoning_effort": "none"}


def test_a_model_without_temperature_is_asked_without_it():
    fitted = model_rules.fit({"model": "anthropic/claude-haiku-5-5", **ASKED, "top_p": 1})
    assert fitted == {
        "model": "anthropic/claude-haiku-5-5", "messages": [], "max_tokens": 40, "reasoning_effort": "none",
    }


@pytest.mark.parametrize("model", ["gpt-4o-mini", "ollama/llama3.1", "ollama/gpt-6-luna", "together_ai/x/claude-haiku-5-5"])
def test_every_other_model_is_asked_as_before(model):
    assert model_rules.fit({"model": model, **ASKED}) == {"model": model, **ASKED}


def test_what_the_caller_wants_is_kept():
    assert model_rules.fit({"model": "gpt-6-luna", "reasoning_effort": "high"})["reasoning_effort"] == "high"


async def test_what_a_new_model_refuses_is_left_out_from_then_on():
    answers = AsyncMock(side_effect=[_refusal("`temperature` is not supported for this model"), "one", "two"])
    with patch("litellm.acompletion", new=answers):
        assert await acompletion_with_retry(model="claude-new", **ASKED) == "one"
        assert await acompletion_with_retry(model="claude-new", **ASKED) == "two"
    assert ["temperature" in call.kwargs for call in answers.await_args_list] == [True, False, False]


async def test_a_model_that_cannot_stop_thinking_gets_room_for_it():
    answers = AsyncMock(side_effect=[_refusal('"thinking.type.disabled" is not supported for this model.'), "one"])
    with patch("litellm.acompletion", new=answers):
        assert await acompletion_with_retry(model="claude-haiku-5-5", **ASKED) == "one"
    last = answers.await_args.kwargs
    assert "reasoning_effort" not in last and last["max_tokens"] == model_rules.ROOM_TO_THINK


async def test_a_text_that_is_too_long_teaches_nothing():
    error = litellm.ContextWindowExceededError(message="too long: the temperature is", model="m", llm_provider="openai")
    with patch("litellm.acompletion", new=AsyncMock(side_effect=error)), pytest.raises(litellm.BadRequestError):
        await acompletion_with_retry(model="gpt-new", **ASKED)
    assert model_rules._refuses == {}


async def test_any_other_refusal_is_not_asked_again():
    answers = AsyncMock(side_effect=_refusal("the prompt is too long"))
    with patch("litellm.acompletion", new=answers), pytest.raises(litellm.BadRequestError):
        await acompletion_with_retry(model="gpt-6-luna", **ASKED)
    assert answers.await_count == 1


@pytest.mark.parametrize(
    ("model", "day", "instead"),
    [
        ("gpt-4o-mini", "2027-01-14", "gpt-6-luna"),
        ("openai/gpt-4o-2024-11-20", "2027-01-14", "gpt-6-luna"),
        ("ft:gpt-4o-mini-2024-07-18:acme::abc", "2027-01-14", "gpt-6-luna"),
        ("anthropic/claude-sonnet-4-5-20250929", "2026-11-30", "claude-haiku-5-5"),
    ],
)
def test_the_end_of_a_model_is_known(model, day, instead):
    ends = model_rules.ends(model)
    assert (ends["on"], ends["use"]) == (day, instead)


@pytest.mark.parametrize("model", ["gpt-6-luna", "claude-haiku-5-5", "ollama/gpt-4o", "", "gpt-4o-of-my-own"])
def test_a_model_that_stays_has_no_end(model):
    assert model_rules.ends(model) is None


def test_a_model_at_your_own_address_has_no_end():
    assert model_rules.ends("gpt-4o", "http://localhost:1234/v1") is None


@pytest.mark.parametrize("provider", ["openrouter", "vertex_ai", "azure"])
def test_the_same_model_from_somebody_else_does_not_end(provider):
    assert model_rules.first_to_end(Settings(llm_provider=provider, llm_model="claude-sonnet-4-5", llm_base_url="")) is None


def test_the_other_models_are_looked_at_too():
    settings = Settings(
        llm_provider="openai", llm_base_url="", llm_model="gpt-6-luna", llm_fast_model="gpt-5.1",
        supersession_judge_model="gpt-4o",
    )
    assert model_rules.first_to_end(settings) == {
        "model": "gpt-4o", "on": "2027-01-14", "use": "gpt-6-luna", "setting": "SUPERSESSION_JUDGE_MODEL",
    }


def test_a_trained_answer_model_ends_with_the_model_it_was_made_from():
    trained = ["ft:gpt-6-luna:acme::a", "ft:gpt-4o-mini-2024-07-18:acme::b", "ft:gpt-3.5-turbo:acme::c"]
    assert model_rules.first_trained_to_end(trained[:2]) == {"from": "gpt-4o-mini-2024-07-18", "on": "2027-01-14"}
    assert model_rules.first_trained_to_end(trained)["from"] == "gpt-3.5-turbo"
    assert model_rules.first_trained_to_end(trained[:1]) is None
    assert model_rules.first_trained_to_end([]) is None


def test_an_answer_is_read_even_if_what_comes_before_it_is_broken():
    from app.services.supersession import _parse_superseded_ids

    broken = '{"compared": [{"id": "a", "question": "who "leads"?"}], "superseded_ids": ["a", "x"]}'
    assert _parse_superseded_ids(broken, {"a", "b"}) == {"a"}
    assert _parse_superseded_ids('{"superseded_ids": []}', {"a"}) == _parse_superseded_ids("no idea", {"a"}) == set()


def test_no_default_ends():
    """When this fails, the defaults need a successor, also in the CLI and the example settings."""
    assert Settings.model_fields["llm_model"].default == model_rules.DEFAULT_MODELS["openai"]
    for model in model_rules.DEFAULT_MODELS.values():
        assert model_rules.ends(model) is None
        assert model in litellm.model_cost


def test_dates_are_dates():
    assert all(isinstance(day, date) for day in model_rules._ENDS.values())
