"""What differs between models: which settings they refuse, and when a provider switches one off."""
from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any, Optional

import litellm

logger = logging.getLogger(__name__)

# Enough for a model that thinks before it answers and cannot be told not to: its thinking counts as output.
ROOM_TO_THINK = 4096

# Learned while running, for models that the library does not know yet. Emptied by a restart.
_refuses: dict[str, set[str]] = {}

DEFAULT_MODELS = {"openai": "gpt-6-luna", "anthropic": "claude-haiku-5-5"}

# Without the date at the end of a name. From the providers' own pages, read on 2026-12-25:
# https://developers.openai.com/api/docs/deprecations
# https://platform.claude.com/docs/en/about-claude/model-deprecations
_ENDS = {
    **dict.fromkeys(("gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini"), date(2027, 1, 14)),
    **dict.fromkeys(("gpt-5.1", "gpt-5.4-nano"), date(2027, 4, 1)),
    **dict.fromkeys(("gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-5-pro", "o3", "o3-pro"), date(2026, 12, 11)),
    **dict.fromkeys(
        ("gpt-3.5-turbo", "gpt-4", "gpt-4-turbo", "gpt-4.1-nano", "o1", "o1-pro", "o3-mini", "o4-mini"),
        date(2026, 10, 23),
    ),
    "gpt-4o-2024-05-13": date(2026, 10, 23),
    "claude-opus-4-5": date(2027, 1, 22),
    "claude-sonnet-4-5": date(2026, 11, 30),
    "claude-opus-4-1": date(2026, 8, 5),
    **dict.fromkeys(("claude-sonnet-4", "claude-opus-4"), date(2026, 6, 15)),
}


def _provider_and_name(model: str) -> tuple[str, str]:
    """``("", name)`` when the name goes to somebody other than OpenAI or Anthropic."""
    prefix, _, name = model.strip().rpartition("/")
    if prefix in ("", "openai", "anthropic"):
        return prefix or ("anthropic" if name.startswith("claude-") else "openai"), name
    return "", name


def fit(call: dict[str, Any]) -> dict[str, Any]:
    """The same call without what its model refuses.

    We ask for short, repeatable answers: temperature 0 and few tokens. Models that think first refuse the one, and
    use up the other before they say anything. So they are told not to think, where that is possible.
    """
    model = str(call.get("model") or "")
    provider, name = _provider_and_name(model)
    fitted = dict(call)
    known = (litellm.model_cost.get(name) or {}) if provider else {}
    if "reasoning_effort" not in fitted and (
        known.get("supports_none_reasoning_effort")
        or provider == "anthropic" and known.get("supports_adaptive_thinking")
    ):
        fitted["reasoning_effort"] = "none"
    if known.get("supports_sampling_params") is False:
        _drop(fitted, "temperature")
    for setting in _refuses.get(model, ()):
        _drop(fitted, setting)
    return fitted


def _drop(call: dict[str, Any], setting: str) -> None:
    call.pop(setting, None)
    if setting == "temperature":
        call.pop("top_p", None)
    if setting == "reasoning_effort" and call.get("max_tokens"):
        call["max_tokens"] = max(call["max_tokens"], ROOM_TO_THINK)


def learn_from(error: Exception, call: dict[str, Any]) -> bool:
    """Whether the error names a setting that can be left out. From then on it is, for this model."""
    if isinstance(error, (litellm.ContextWindowExceededError, litellm.ContentPolicyViolationError)):
        return False
    text = str(error).lower()
    for setting, words in {
        "reasoning_effort": ("reasoning_effort", "reasoning.effort", "thinking"),
        "temperature": ("temperature", "top_p"),
    }.items():
        if setting in call and any(word in text for word in words):
            _refuses.setdefault(str(call.get("model") or ""), set()).add(setting)
            logger.warning("%s refuses %s, so it is left out from now on", call.get("model"), setting)
            return True
    return False


def ends(model: str, base_url: Optional[str] = None) -> Optional[dict[str, str]]:
    """When the provider switches this model off, and what to use instead. None for models of your own."""
    provider, name = _provider_and_name(model or "")
    if not provider or (base_url or "").strip():
        return None
    # A trained copy goes with the model that it was made from.
    base = name.split(":")[1] if name.startswith("ft:") else name
    day = _ENDS.get(base) or _ENDS.get(re.sub(r"-(\d{8}|\d{4}-\d{2}-\d{2})$", "", base))
    return {"model": name, "on": day.isoformat(), "use": DEFAULT_MODELS[provider]} if day else None


def first_trained_to_end(models: list[str]) -> Optional[dict[str, str]]:
    """Of the trained copies that answer for a knowledge base, the one that ends first.

    Only the model it was made from is named: /health is open to everybody, and the name of a
    trained copy carries the organization's.
    """
    known = [ends(model) for model in models if model.startswith("ft:")]
    first = min((end for end in known if end), key=lambda end: end["on"], default=None)
    return {"from": first["model"].split(":")[1], "on": first["on"]} if first else None


def first_to_end(settings) -> Optional[dict[str, str]]:
    """Of the models that are set, the one that ends first, and the setting that names it."""
    named = {
        "LLM_MODEL": settings.litellm_model,
        "LLM_FAST_MODEL": settings.litellm_fast_model,
        "SUPERSESSION_JUDGE_MODEL": settings.supersession_judge_model,
    }
    known = {setting: ends(model, settings.llm_base_url) for setting, model in named.items()}
    found = [{**end, "setting": setting} for setting, end in known.items() if end]
    return min(found, key=lambda end: end["on"], default=None)
