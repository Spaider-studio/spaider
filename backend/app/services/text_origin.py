"""
Which episode the texts on an entity came from.

A model describes an entity in its own words, so a deleted or outdated sentence
cannot be found again by comparing wording. Each text is stored with the id of
the episode it was extracted from instead: ``description_from`` and
``source_text_from`` for the two columns, and ``properties_from``, a JSON object
with an id for each entry of ``properties``.

A text that was sent along with an entity, by a person or a connector, has no
episode. Its origin is ``GIVEN``.

Without an origin nobody knows. That is so for entities written before 0.6,
sent before 0.7, or copied from another knowledge base.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional

GIVEN = "given"
FIELDS = ("description_from", "source_text_from", "properties_from")


def load(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    try:
        found = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


@dataclass(frozen=True)
class TextOrigin:
    """What an entity read from the graph brings along when it is written again.

    ``added`` are the properties that the current text contributes.
    """

    description: Optional[str] = None
    properties: dict[str, str] = field(default_factory=dict)
    added: frozenset[str] = frozenset()

    @classmethod
    def read(cls, row: dict) -> "TextOrigin":
        return cls(row.get("description_from"), load(row.get("properties_from")))

    def adding(self, names) -> "TextOrigin":
        return replace(self, added=frozenset(names))


def origin_params(node, episode_id: Optional[str]) -> dict:
    """The origin fields for a node about to be written on behalf of ``episode_id``, or given as it is."""
    episode_id = episode_id or GIVEN
    earlier: Optional[TextOrigin] = node._text_origin

    def origin(name: str) -> Optional[str]:
        if earlier is None or name in earlier.added:
            return episode_id
        return earlier.properties.get(name)

    known = {name: origin(name) for name in node.properties or {}}
    known = {name: episode for name, episode in known.items() if episode}
    if not node.description:
        description = origin("description")
    else:
        description = earlier.description if earlier else episode_id
    return {
        "description_from": description,
        "source_text_from": origin("source_text"),
        "properties_from": json.dumps(known) if known else None,
    }


def renamed(fields: dict, new_id: Callable[[str], str]) -> dict:
    """The origin fields among ``fields``, for a copy whose episodes have other ids."""
    def moved(origin: str) -> str:
        return origin if origin == GIVEN else new_id(origin)

    changed = {name: moved(fields[name]) for name in FIELDS[:2] if isinstance(fields.get(name), str)}
    if fields.get("properties_from"):
        known = {name: moved(item) for name, item in load(fields["properties_from"]).items() if isinstance(item, str)}
        changed["properties_from"] = json.dumps(known)
    return changed
