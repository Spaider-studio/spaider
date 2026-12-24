"""
Keep credentials out of the memory.

Agents write down what they see, and that may be a key. Everyone who shares the
memory could then read it, and so could the language model it is sent to. So a
text that contains one is refused before it is stored, held for review or sent
anywhere. The answer names the kind of credential and where it is, never the
value, and nothing about it is logged.

Only shapes that are hardly ever anything else are recognised. "The password
rule asks for 12 characters" is knowledge.
"""
from __future__ import annotations

import math
import re
from typing import Iterable, Optional

from fastapi import HTTPException, status

from app.config import settings

_KINDS: tuple[tuple[str, str], ...] = (
    ("a private key", r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"),
    ("an AWS access key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("a GitHub token", r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b"),
    ("a GitLab token", r"\bglpat-[A-Za-z0-9_-]{20,}"),
    ("a Slack token", r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}"),
    ("a Google API key", r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ("a Stripe key", r"\b[rs]k_(?:live|test)_[0-9A-Za-z]{16,}\b"),
    ("an npm token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    ("a PyPI token", r"\bpypi-[A-Za-z0-9_-]{50,}"),
    ("a JSON web token", r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ("a password in an address", r"\b[a-z][a-z0-9+.-]{1,20}://[^\s:/@]+:[^\s:/@]{6,}@[^\s/]+"),
)
_KNOWN = [(kind, re.compile(pattern)) for kind, pattern in _KINDS]
# OpenAI, Anthropic and others, and SpAIder itself.
_SK = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")
# token = 9f86d081884c7d65...: named as one, and it looks random.
_NAMED = re.compile(
    r"(?i)(?<![A-Za-z])(?:api[ _-]?key|secret(?:[ _-]?key)?|access[ _-]?key|"
    r"(?:access|auth|bearer|refresh)?[ _-]?token|password|"
    r"passwort|passwd|pwd|kennwort|schlüssel|bearer)\b[\"']?\s*(?::|=|is|ist|lautet|\s)\s*[\"'`]?"
    r"(?P<value>[A-Za-z0-9+/_.~!@#$%^&*=-]{12,})"
)


def _random(value: str) -> bool:
    """Whether it can hardly be a word, a path or a version."""
    value = value.rstrip(".,;")
    kinds = sum(bool(re.search(kind, value)) for kind in ("[a-z]", "[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    if len(value) < 12 or not re.search(r"\d", value) or kinds < 2:
        return False
    counts = [value.count(char) / len(value) for char in set(value)]
    return -sum(share * math.log2(share) for share in counts) >= 3.0


def find_secret(text: str) -> Optional[tuple[str, int]]:
    """What kind of credential ``text`` contains, and at which character it begins."""
    for kind, pattern in _KNOWN:
        if match := pattern.search(text):
            return kind, match.start()
    for match in _SK.finditer(text):
        # sk-your-key-here-replace-me is an example.
        if _random(match[0][3:]):
            return "an API key", match.start()
    for match in _NAMED.finditer(text):
        if _random(match["value"]):
            return "a password or token", match.start("value")
    return None


def refuse_secrets(*texts: Optional[str]) -> None:
    """Raise 422 if one of ``texts`` contains a credential. Off with ``REFUSE_SECRETS=false``."""
    if not settings.refuse_secrets:
        return
    for number, text in enumerate(texts, 1):
        if text and (found := find_secret(text)):
            kind, at = found
            where = f"at character {at + 1}" + (f" of text {number}" if len(texts) > 1 else "")
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"This contains what looks like {kind}, {where}. Nothing was stored. Everyone who shares this "
                "memory could read it. Say where it is kept instead, for example in which password manager.",
            )


def texts_of(payload) -> Iterable[str]:
    """Every text in a graph that somebody sent."""
    for item in (*payload.nodes, *payload.edges):
        yield " ".join(
            str(value) for value in (getattr(item, "label", ""), getattr(item, "description", None), item.properties)
            if value
        )
