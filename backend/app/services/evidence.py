"""
What counts as evidence: what somebody said, never what a model wrote about it.

From "Wayne Enterprises signed the contract" a small model describes the company
as "a fictional company in the DC Comics universe". Nobody told SpAIder that. So
a text that a model extracted is kept only if the words and numbers in it are in
the text it was made from, and even then it is not evidence for an answer. The
sentence itself is.

A description that a person, a connector or an import gives along with an entity
is a statement like any other. It carries the origin ``GIVEN``.
"""
from __future__ import annotations

import json
import re
from typing import AsyncIterator, Iterable, Optional

from app.core.relevance import words
from app.services.retirement import repeats
from app.services.text_origin import GIVEN, load

_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
# Not said by anyone: how sure the model is, and who may read it.
_NOT_TEXT = frozenset({"confidence", "clearance_level", "source"})


def _numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(text))


def says(text: str, claim: str) -> bool:
    """Whether every word and number of ``claim`` that means something is in ``text``."""
    return _numbers(claim) <= _numbers(text) and set(words(claim)) <= set(words(text))


def _closest_sentence(text: str, claim: str) -> Optional[str]:
    said = set(words(claim))
    best = max(_SENTENCE.split(text), key=lambda sentence: len(said & set(words(sentence))), default="")
    return best.strip() if said & set(words(best)) else None


def keep_what_was_said(payload, text: str) -> None:
    """Drop from an extraction what the text does not say: descriptions, other names, dates, values."""
    for item in (*payload.nodes, *payload.edges):
        kept = {}
        for name, value in (item.properties or {}).items():
            if name in _NOT_TEXT or value is None or isinstance(value, bool):
                kept[name] = value
            elif name == "aliases" and isinstance(value, list):
                kept[name] = [alias for alias in value if isinstance(alias, str) and says(text, alias)]
            elif name == "source_text" and isinstance(value, str) and not (repeats(text, value) or says(text, value)):
                # A quote in the model's own words. The sentence it means is in the text.
                if quote := _closest_sentence(text, value):
                    kept[name] = quote
            elif isinstance(value, (list, dict)) or says(text, str(value)):
                kept[name] = value
        item.properties = kept
    for node in payload.nodes:
        if node.description and not says(text, node.description):
            node.description = None


# Whether the description of entity ``{n}`` is a model's account of something that was said. Up to 0.6
# the origin of a given one was not recorded. If a stored statement names such an entity, a model has
# most likely described it.
WRITTEN_BY_A_MODEL = f"""(
    NOT coalesce({{n}}.type, '') IN ['FACT', 'SKILL', 'LESSON'] AND coalesce({{n}}.description_from, '') <> '{GIVEN}'
    AND ({{n}}.description_from IS NOT NULL
         OR EXISTS {{{{ (:SpaiderNode {{{{type: 'FACT'}}}})-[:RELATION {{{{relation: 'MENTIONS'}}}}]->({{n}}) }}}}))"""


async def written_by_a_model(driver, node_ids: Iterable[str]) -> set[str]:
    """Those of these entities whose description is not evidence."""
    async with driver.session() as session:
        rows = await (await session.run(
            f"MATCH (n:SpaiderNode) WHERE n.id IN $ids AND {WRITTEN_BY_A_MODEL.format(n='n')} RETURN n.id AS id",
            ids=list(node_ids),
        )).data()
    return {row["id"] for row in rows}


async def drop_invented_descriptions(driver, batch: int = 500) -> int:
    """Remove descriptions that say something their text does not. Runs once, after an upgrade from 0.6.

    Only where the text is known. An older one stays, but is no evidence for an answer.
    """
    dropped, last = 0, ""
    async with driver.session() as session:
        while True:
            rows = await (await session.run(
                """
                MATCH (n:SpaiderNode)
                WHERE n.description IS NOT NULL AND n.description_from <> $given AND n.description_checked IS NULL
                  AND coalesce(n.type, '') <> 'FACT' AND elementId(n) > $last
                WITH n ORDER BY elementId(n) LIMIT $batch
                OPTIONAL MATCH (e:Episode {id: n.description_from})
                RETURN elementId(n) AS key, n.description AS description, n.properties AS properties,
                       n.properties_from AS origins, coalesce(e.original_content, e.content) AS text
                """,
                given=GIVEN, batch=batch, last=last,
            )).data()
            changes = []
            for row in rows:
                change: dict = {"description_checked": True}
                if row["text"] is not None and not says(row["text"], row["description"]):
                    properties, origins = load(row["properties"]), load(row["origins"])
                    properties.pop("description", None)
                    origins.pop("description", None)
                    change |= {
                        "description": None, "description_from": None, "properties": json.dumps(properties),
                        "properties_from": json.dumps(origins) if origins else None,
                    }
                    dropped += 1
                changes.append({"key": row["key"], "change": change})
            if not changes:
                return dropped
            # Never the same ones twice, whatever became of the change below.
            last = changes[-1]["key"]
            await (await session.run(
                "UNWIND $changes AS item MATCH (n:SpaiderNode) WHERE elementId(n) = item.key SET n += item.change",
                changes=changes,
            )).consume()


# ── The answer ────────────────────────────────────────────────────────────

_YEAR = r"(?:19|20)\d\d"
_MONTH = (
    r"(?:jan(?:uary|uar)?|feb(?:ruary|ruar)?|mar(?:ch)?|märz|apr(?:il)?|may|mai|june?|juni|july?|juli|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|o[ck]t(?:ober)?|nov(?:ember)?|de[cz](?:ember)?)"
)
_DATED = re.compile(
    rf"\b(?P<y1>{_YEAR})-(?P<iso>\d\d-\d\d)\b"
    # June 28, 2023; 28 June 2023; June 2023; 28. Juni 2023
    rf"|(?P<keep>\b{_MONTH}\.?(?: \d{{1,2}}(?:st|nd|rd|th)?)?)(?P<gap>,? (?:of )?)(?P<y2>{_YEAR})\b"
    rf"|(?P<dots>\b\d{{1,2}}\.\d{{1,2}}\.)(?P<y3>{_YEAR})\b"
    # "It ships in 2023." At the start of a sentence, the rest would not stand without it.
    rf"|(?-i: in )(?P<y4>{_YEAR})(?= ?(?:\[n\d+\] ?)*(?:[.;!?\n]|$))",
    re.IGNORECASE,
)


def without_invented_years(answer: str, evidence: str) -> str:
    """Models complete "June 28" to "June 28, 2023". A year that nobody mentioned is taken out again."""
    known = set(re.findall(rf"\b{_YEAR}\b", evidence))

    def check(match: re.Match) -> str:
        if next(match[name] for name in ("y1", "y2", "y3", "y4") if match[name]) in known:
            return match[0]
        # "am 28.06.2023." has a full stop already.
        dots = match["dots"] and match["dots"].removesuffix("." if answer[match.end():match.end() + 1] == "." else "")
        return match["iso"] or match["keep"] or dots or ""

    return _DATED.sub(check, answer)


# Where a date may begin, and how long the longest one is.
_MAY_BEGIN = re.compile(rf"\s*(?:\b{_MONTH}\b|\bin\b|\d)|\s*\S+$|\s+$", re.IGNORECASE)
_LONGEST_DATE = 40


async def stream_without_invented_years(tokens: AsyncIterator[str], evidence: str) -> AsyncIterator[str]:
    """The same for an answer that is still being written: what may become a date is held back until it is one."""
    held = ""
    async for token in tokens:
        held += token
        begins = _MAY_BEGIN.search(held, max(0, len(held) - _LONGEST_DATE))
        cut = begins.start() if begins else len(held)
        for match in _DATED.finditer(held):
            if match.start() < cut < match.end():
                cut = match.start() if len(held) - match.start() < _LONGEST_DATE else match.end()
        if cut:
            yield without_invented_years(held[:cut], evidence)
            held = held[cut:]
    if held:
        yield without_invented_years(held, evidence)
