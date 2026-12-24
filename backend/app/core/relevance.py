"""How much of what was asked a text covers, judged by its words.

Recall has to say "nothing" when nothing fits, and a similarity between hashed words never does:
every question shares some words, and some spelling, with every text. So the words that carry a
question are weighed by how rare they are, and a hit has to cover enough of that weight.

No model and no network. English and German endings and compounds are handled roughly, which is
enough to match "hosted" with "hosting" and "Mietvertrag" with "Vertrag", and nothing more.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache
from typing import Iterable

from rapidfuzz.distance import Levenshtein

_WORD = re.compile(r"\w+(?:\.\w+)*", re.UNICODE)
_PLAIN = str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "ss"})

# Words that ask or connect. They say nothing about what is asked.
_EMPTY = frozenset("""
a about after again all also am an and any anyone anything are as at be been being but by can could did do does
doing done during each else ever every for from get gets give given go goes going gone had has have having he her
here him his how i if in into is it its itself just know known let like many may me might mine more most much must
my need needs no nor not now of off often on once one only or other our ours out over own please rather really
remember same say says shall she should so some something still such tell than that the their theirs them then
there these they thing things this those through to too under until up us use used uses using very want wants was
we well were what when where whether which while who whom whose why will with within without would yes yet you your
yours called call name named long

aber alle allem allen aller alles als also am an andere anderen auch auf aus bei beim bin bis bist bitte da dabei
damit dann das dass dein deine dem den denn der des dich die dies diese diesem diesen dieser dieses dir doch dort du
durch ein eine einem einen einer eines er es etwas euch euer fur gegen gibt hab habe haben hat hatte hatten hier ich
ihm ihn ihnen ihr ihre ihrem ihren ihrer im in ins ist ja jede jedem jeden jeder jedes jetzt kann kein keine keinem
keinen keiner konnen konnte kommt lang mal man mehr mein meine meinem meinen meiner mich mir mit muss nach nicht
nichts noch nun nur ob oder ohne sag schon sehr sein seine seinem seinen seiner seit sich sie sind so sollte
soll sowie uber um und uns unser unsere unserem unseren unserer unter viel viele vom von vor wann war waren warum was
weil welche welchem welchen welcher welches wem wen wenn wer werden wie wieder wieso wieviel will wir wird wo woher
wohin wurde wurden zu zum zur zwischen bekommt heisst heissen
""".split())

_ENDINGS = (
    "ungen", "ings", "isch", "ung", "ing", "ies", "ied", "tes", "ten", "tem", "ter", "est", "ed", "es", "en", "er",
    "em", "ly", "te", "s", "e", "n", "t", "y",
)
# Shorter stems match only themselves.
_LONG_ENOUGH = 4


@lru_cache(maxsize=8192)
def _stem(word: str) -> str:
    if word.isdigit() or "." in word or len(word) < 4:
        return word
    if len(word) == 4:
        return word[:-1] if word.endswith("s") and not word.endswith("ss") else word
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= _LONG_ENOUGH:
            stem = word[: -len(ending)]
            # logging, log
            return stem[:-1] if stem[-1] == stem[-2] and stem[-1] not in "aeiousl" else stem
    return word


def stem(word: str) -> str:
    """The part of a word that its forms share: deploy, deployed."""
    return _stem(word.lower().translate(_PLAIN))


def words(text: str) -> list[str]:
    """The stems of the words in ``text`` that carry meaning, each once, in order."""
    found = (word.translate(_PLAIN) for word in _WORD.findall(text.lower()))
    telling = (word for word in found if word not in _EMPTY and (len(word) > 1 or word.isdigit()))
    return list(dict.fromkeys(_stem(word) for word in telling))


def _same(asked: str, said: str) -> bool:
    if asked == said:
        return True
    short, long = sorted((asked, said), key=len)
    if len(short) < _LONG_ENOUGH or asked.isdigit() or said.isdigit():
        return False
    if long.startswith(short) and len(long) - len(short) <= (3 if len(short) > _LONG_ENOUGH else 1):
        return True
    if len(short) >= 5 and (long.endswith(short) or long.startswith(short)):
        return True  # one part of a compound
    return len(short) >= 6 and Levenshtein.normalized_similarity(asked, said) >= 0.84


_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def asked_in(text: str) -> str:
    """The questions in a text, without the rest: "Which provider do we use? Look it up in SpAIder."

    If nothing in it ends with a question mark, all of it.
    """
    return " ".join(part for part in _SENTENCE.split(text) if part.rstrip().endswith("?")) or text


class Question:
    """What is asked, weighed against the texts that could answer it."""

    def __init__(self, text: str, candidates: Iterable[str]) -> None:
        self.words = words(asked_in(text)) or words(text)
        self._texts = {candidate: words(candidate) for candidate in candidates}
        total = len(self._texts)
        self._weights = {}
        for asked in self.words:
            holding = sum(any(_same(asked, said) for said in found) for found in self._texts.values())
            self._weights[asked] = math.log(1 + (total + 1) / (holding + 0.5))
        self._total = sum(self._weights.values())

    def covered_by(self, text: str) -> float:
        """From 0, nothing of it, to 1, every word."""
        if not self._total:
            return 0.0
        found = self._texts.get(text)
        if found is None:
            found = words(text)
        return sum(
            weight for asked, weight in self._weights.items() if any(_same(asked, said) for said in found)
        ) / self._total
