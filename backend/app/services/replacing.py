"""
Whether one sentence takes the place of another, for sentences about anything.

``wording.states`` reads the usual attributes: owner, status, headquarters. Most
of what people write is about something else: "We deploy the shop with Fly.io
instead of Heroku." This module compares two such sentences word by word. The new
one has to say that something changed, and apart from that change both have to
say the same: the same thing, one value less, one value more.

A word too many is a doubt. "The audit logs moved from S3 to GCS" does not
replace "Logs are kept in S3", because the audit logs may be a special case. In
doubt a person is asked, so these rules may be narrow, but not wrong.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.core.relevance import stem

_MOVED = "moved|relocated|migrated|transferred|umgezogen|verlegt|verlegte|migriert"
_SET_TO = (
    "switched|changed|raised|lowered|increased|decreased|reduced|bumped|upgraded|updated|downgraded|renamed|"
    "rebranded|postponed|extended|shortened|delayed|rescheduled|pushed|adjusted|"
    "gewechselt|wechselte|geändert|änderte|umgestellt|umbenannt|erhöht|erhöhte|angehoben|gesenkt|senkte|"
    "verschoben|verschob|verlängert|verlängerte|verkürzt|aktualisiert"
)
_CHANGE_VERB = re.compile(rf"(?:{_MOVED}|{_SET_TO})", re.IGNORECASE)
_MOVE_VERB = re.compile(rf"(?:{_MOVED})", re.IGNORECASE)

# What was there before is named: "from MySQL to PostgreSQL", "instead of Heroku".
_INSTEAD = re.compile(r"\b(?:instead of|rather than|in place of|anstelle von|anstelle|anstatt|statt)\b", re.IGNORECASE)
_FROM_TO = re.compile(
    r"\bfrom (?P<before>[^,;]+?) to (?P<after>[^,;]+)"
    r"|\bvo[nm] (?P<vor>[^,;]+?) (?:zu[mr]?|auf|nach|in) (?P<nach>[^,;]+)",
    re.IGNORECASE,
)
# The old statement is over, and nothing has to have taken its place.
_ENDED = re.compile(
    r"\b(?:no longer|not any ?more|anymore|any more|used to|formerly|nicht mehr|früher|ehemals)\b", re.IGNORECASE
)
_NOW = re.compile(r"\b(?:now|from now on|jetzt|nun|inzwischen|mittlerweile)\b", re.IGNORECASE)
_FROM_TODAY = re.compile(
    r"^\s*(?:as of (?:today|now)|from (?:today|now) on|starting (?:today|now)|effective immediately|"
    r"ab (?:sofort|heute|jetzt)|von (?:jetzt|heute) an)\b[ ,:]*|\b(?:from now on|ab sofort)\b",
    re.IGNORECASE,
)
_ALSO = re.compile(
    r"\b(?:also|too|as well|additionally|in addition|another|both|besides|partly|partially|some|most|"
    r"auch|zudem|außerdem|zusätzlich|ebenfalls|weitere[rns]?|sowohl|teilweise|einige|manche)\b",
    re.IGNORECASE,
)
# True for a while, for once, or not yet.
_NOT_FOR_GOOD = re.compile(
    r"\b(?:today|tonight|tomorrow|soon|this (?:week|month|year|time|once|sprint|quarter)|next (?:week|month|year|"
    r"sprint|quarter|\w+day)|temporar\w+|for now|once|exceptionally|until|till|except|unless|only|"
    r"for (?:an?|one|two|three|a few|\d+) (?:hours?|days?|weeks?|months?|years?)|as of|starting|"
    r"heute|morgen|bald|künftig|demnächst|diese[nrsm]? (?:woche|monat|jahr|mal|quartal|sprint)|"
    r"nächste[nrsm]? (?:woche|monat|jahr|mal|quartal|sprint)|vorübergehend|vorerst|zeitweise|einmal\w*|ausnahmsweise|"
    r"testweise|bis|außer|nur|ab (?:dem|der|\d|januar|februar|märz|april|mai|juni|juli|august|september|oktober|"
    r"november|dezember)|für (?:eine[nr]?|zwei|drei|\d+) (?:stunden?|tage?|wochen?|monate?|jahre?))\b",
    re.IGNORECASE,
)
_REASON = re.compile(r",? (?:because|since we|due to|so that|weil|wegen|da wir|damit) .*$", re.IGNORECASE)
# More than one thing is said, or it is said about part of something.
_COMPOUND = re.compile(
    r"[;()]|:(?!\d)|, |\b(?:and|or|while|whereas|which|who|whose|that|when|if|where|because|although|"
    r"und|oder|während|wobei|der die|dass|wenn|falls|weil|obwohl)\b",
    re.IGNORECASE,
)

_PREPOSITIONS = frozenset(
    "in on at with by from to for of via under during through over into per between within without against about "
    "im an am auf bei beim mit von vom zu zum zur nach für über unter während durch aus gegen pro ohne".split()
)
_BE = frozenset(
    "is are was were be been being has have had does do did gets got "
    "ist sind war waren wird werden wurde wurden worden hat haben hatte hatten".split()
)
# Verbs that only tie a thing to its value.
_LINKS = {
    **dict.fromkeys("use uses used using nutzt nutzen nutzte verwendet verwenden verwendete".split(), "use"),
    **dict.fromkeys("run runs ran running läuft laufen lief".split(), "run"),
    **dict.fromkeys("work works worked arbeitet arbeiten".split(), "work"),
    **dict.fromkeys("live lives lived lebt wohnt".split(), "live"),
    **dict.fromkeys("sit sits located based situated sitzt sitzen liegt liegen".split(), "be"),
    **dict.fromkeys("start starts started begin begins happens beginnt startet findet".split(), "start"),
    **dict.fromkeys("called named heißt heißen".split(), "name"),
    **dict.fromkeys("last lasts lasted takes dauert dauern".split(), "last"),
    **dict.fromkeys(_BE, "be"),
}
_GLUE = frozenset(
    "the a an our their its his her my your this that we i they it he she us you one's "
    "der die das den dem des ein eine einen einem einer eines unser unsere unseren unserem unserer sein seine seinen "
    "seinem ihr ihre ihren ihrem wir ich sie er es man "
    "now currently already again just recently finally then place new "
    "jetzt nun aktuell derzeit bereits wieder gerade kürzlich inzwischen mittlerweile statt uhr".split()
)
_TOKEN = re.compile(r"[\w@+#&/%€$'’.:-]*[\w@+#%€$]", re.UNICODE)
_PARTICIPLE = re.compile(r"^(?:\w{0,4})ge(?=\w{3,}(?:t|en)$)")

_HOUR = re.compile(r"\b(\d{1,2}(?:[:.]\d\d)?) (am|pm|uhr)\b", re.IGNORECASE)
_CLOCK = re.compile(
    r"\b\d{1,2}(?:[:.]\d\d)?(?:am|pm|uhr)\b|\b\d{1,2}:\d\d\b|\b(?:noon|midnight|mittag|mitternacht)\b", re.IGNORECASE
)
_DATE = re.compile(
    r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)days?\b|\b(?:weekends?|weekdays?|wochenenden?|werktags?)\b|"
    r"\b(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|"
    r"sonntag)s?\b|\b(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"januar|februar|märz|mai|juni|juli|oktober|dezember)\b|\b\d{4}-\d\d-\d\d\b|\b\d{1,2}\.\d{1,2}\.(?:\d{2,4})?",
    re.IGNORECASE,
)


def _kind(value: str) -> str:
    """A time does not take the place of a city."""
    if "@" in value or "://" in value:
        return "address"
    if _CLOCK.search(value):
        return "time"
    if _DATE.search(value):
        return "date"
    return "number" if re.match(r"\W*\d", value) else "name"


@dataclass(frozen=True)
class _Token:
    text: str
    key: Optional[str]  # None if it only holds the sentence together
    separates: bool = False


def _tokens(text: str) -> list[_Token]:
    found = []
    for match in _TOKEN.finditer(text):
        word = match[0]
        low = word.lower()
        if low in _GLUE:
            found.append(_Token(word, None))
        elif low in _PREPOSITIONS or low in _LINKS or _CHANGE_VERB.fullmatch(low):
            found.append(_Token(word, None, True))
        else:
            plain = _PARTICIPLE.sub("", low) if len(low) > 6 else low
            found.append(_Token(word, stem(plain.replace("’", "'").removesuffix("'s"))))
    return found


@dataclass(frozen=True)
class _Run:
    """Neighbouring words that only one of the two sentences has."""

    text: str
    before: str  # the preposition in front of it, if any
    size: int


def _runs(tokens: list[_Token], others: set[str]) -> list[_Run]:
    runs: list[_Run] = []
    words: list[str] = []
    lead = ""
    for index, token in enumerate([*tokens, _Token("", None, True)]):
        if token.key is not None and token.key not in others:
            if not words:
                back = index - 1
                while back >= 0 and tokens[back].key is None and not tokens[back].separates:
                    back -= 1
                near = tokens[back].text.lower() if back >= 0 and tokens[back].separates else ""
                lead = near if near in _PREPOSITIONS else ""
            words.append(token.text)
        elif words and (token.key is not None or token.separates):
            runs.append(_Run(" ".join(words), lead, len(words)))
            words = []
    return runs


def _links(tokens: list[_Token]) -> set[str]:
    return {_LINKS[token.text.lower()] for token in tokens if token.text.lower() in _LINKS}


def _replaced_value(text: str) -> Optional[tuple[str, str]]:
    """What the sentence says was there before, and the rest of it."""
    if match := _INSTEAD.search(text):
        after = text[match.end():].strip()
        # "Statt Heroku nutzen wir Fly.io": the value ends where the sentence starts.
        if not text[: match.start()].strip():
            first = _UP_TO_THE_VERB.match(after)
            return (first["value"], after[first.end():]) if first else None
        # "instead of Jenkins for the builds": the builds are not what was replaced.
        value = _VALUE_ENDS.match(after)
        return value["value"], f"{text[: match.start()]} {value['rest']}"
    match = _FROM_TO.search(text)
    if match and _CHANGE_VERB.search(text):
        before = match["before"] or match["vor"]
        return before, text[: match.start()] + " to " + (match["after"] or match["nach"]) + text[match.end():]
    return None


_UP_TO_THE_VERB = re.compile(
    rf"\s*(?P<value>[^,]+?),? (?=(?:{'|'.join(sorted(_LINKS, key=len, reverse=True))}|we)\b)", re.IGNORECASE
)
_PREPOSITION = rf"(?:{'|'.join(sorted(_PREPOSITIONS))})"
_VALUE_ENDS = re.compile(
    rf"(?P<value>(?:{_PREPOSITION} )?.*?)(?P<rest>(?: {_PREPOSITION} .*)?)$", re.IGNORECASE,
)


def names_what_it_replaces(text: str) -> bool:
    """"We use Kestrel instead of Heron" is no longer list, whatever verb it uses."""
    return _replaced_value(text) is not None


def _keys(text: str) -> set[str]:
    return {token.key for token in _tokens(_HOUR.sub(r"\1\2", text)) if token.key}


def telling_words(text: str) -> list[str]:
    """The beginnings of words by which to look for older sentences about the same, "build" for "Builds"."""
    found = []
    for token in _tokens(text):
        if token.key and len(token.text) > 2:
            word = token.text.lower()
            word = word if stem(word) == token.key else _PARTICIPLE.sub("", word)
            found.append(word[: len(token.key)])
    return list(dict.fromkeys(found))


def have_words_in_common(one: str, other: str) -> bool:
    return bool(_keys(one) & _keys(other))


def may_concern(new: str, old: str) -> bool:
    """Whether the two are worded alike: half of what the shorter one says is in the longer one."""
    one, other = _keys(new), _keys(old)
    return bool(one and other) and 2 * len(one & other) >= min(len(one), len(other))


def is_simple(text: str) -> bool:
    """Whether a sentence says one thing, so that it can only go out of date as a whole."""
    plain = _REASON.sub("", text.strip().rstrip(".!"))
    return len(plain.split()) <= 25 and not _COMPOUND.search(plain)


def replaces(new: str, old: str, ignore: str = "") -> bool:
    """Whether ``new`` says that ``old`` changed, and nothing else.

    ``ignore`` are words that name the attribute, such as "headquarters", which one of the two may leave out.
    """
    new, old = (
        _HOUR.sub(r"\1\2", _REASON.sub("", re.sub(r"\s+", " ", text).strip().rstrip(".! "))) for text in (new, old)
    )
    new = _FROM_TODAY.sub("", new)
    if not (is_simple(new) and is_simple(old)):
        return False
    if _ALSO.search(new) or _ALSO.search(old) or _NOT_FOR_GOOD.search(new) or _NOT_FOR_GOOD.search(old):
        return False
    skip = {token.key for token in _tokens(ignore) if token.key}
    before = [token for token in _tokens(old) if token.key not in skip or token.key is None]
    known = {token.key for token in before if token.key}

    if named := _replaced_value(new):
        value, rest = named
        gone = {token.key for token in _tokens(value) if token.key}
        now = [token for token in _tokens(rest) if token.key not in skip or token.key is None]
        said = {token.key for token in now if token.key}
        added = _runs(now, known)
        return (
            bool(gone) and gone <= known
            # The old one says nothing beyond the thing and that value, and the new one adds only the new value.
            and known - gone <= said and bool(known - gone)
            and len(added) == 1 and added[0].size <= 5
        )

    now = [token for token in _tokens(_NOW.sub("", _ENDED.sub("", new))) if token.key not in skip or token.key is None]
    said = {token.key for token in now if token.key}
    if _ENDED.search(new):
        # "The portal used to run on Oracle" says nothing against "The portal runs on MySQL".
        return bool(known) and known == said
    left, added = _runs(before, said), _runs(now, known)
    if not (known & said) or len(left) != 1 or len(added) != 1 or left[0].size > 5 or added[0].size > 5:
        return False
    kinds = _kind(left[0].text), _kind(added[0].text)
    if kinds[0] != kinds[1]:
        return False
    verb = _CHANGE_VERB.search(new)
    if verb is None:
        if not _NOW.search(new):
            return False
        roles, links = (left[0].before, added[0].before), (_links(before), _links(now))
        if roles[0] == "" and roles[1] in ("by", "von", "vom"):
            # "Jana leads Atlas", and now "Atlas is led by Mira".
            return old.lower().startswith(left[0].text.lower()) and links == (set(), {"be"})
        # "Payments now run on MySQL": what ties the value to the thing has to be the same. "The shop now
        # accepts Klarna" may be one more.
        tied = roles[0] != "" or links[0] in ({"be"}, {"be", "name"})
        return tied and roles[0] == roles[1] and links[0] == links[1]
    if kinds[0] != "name":
        return True
    if _MOVE_VERB.fullmatch(verb[0]):
        # An office that moved is somewhere else. A person who moved to Berlin still works at Vexa.
        return left[0].before in ("in", "im") and _links(before) <= {"be"}
    return left[0].before == "" and _links(before) <= {"be", "name", "use"}


def differ_in_one_value(one: str, other: str) -> bool:
    """"Shipping takes 5 days" and "Shipping takes 14 days": the same sentence with another value in it."""
    pair = [_HOUR.sub(r"\1\2", _REASON.sub("", text.strip().rstrip(".! "))) for text in (one, other)]
    if not all(is_simple(text) and not _ALSO.search(text) and not _ENDED.search(text) for text in pair):
        return False
    first, second = (_tokens(_NOW.sub("", text)) for text in pair)
    keys = [{token.key for token in tokens if token.key} for tokens in (first, second)]
    here, there = _runs(first, keys[1]), _runs(second, keys[0])
    return (
        bool(keys[0] & keys[1]) and len(here) == len(there) == 1
        and here[0].before == there[0].before and _kind(here[0].text) == _kind(there[0].text)
        # What people did may have happened twice, with two different things.
        and _links(first) == _links(second) != set()
    )
