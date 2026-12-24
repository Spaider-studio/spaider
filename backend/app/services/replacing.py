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
_SWAPPED = re.compile(
    r"\b(?:replace[sd]?|swapped|dropped|abandoned|abgeschafft|ersetz(?:t|te|ten|en)|abgelöst|ausgetauscht)\b",
    re.IGNORECASE,
)
# What follows only says that it is worth asking. None of it settles anything by itself.
_REDONE = re.compile(
    r"\b(?:rewritten|rewrote|rebuilt|redesigned|reworked|refactored|reorgani[sz]ed|restructured|reassigned|"
    r"(?:neu|um)(?: |-)?(?:geschrieben|gebaut|gestaltet|aufgesetzt|entwickelt|organisiert|vergeben|besetzt)|"
    r"überarbeitet)\b",
    re.IGNORECASE,
)
_UNITS = "week|month|year|quarter|sprint|spring|summer|autumn|fall|winter"
_EINHEITEN = "woche|monat|jahr|quartal|sprint|frühjahr|frühling|sommer|herbst|winter"
_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|december|"
    "januar|februar|märz|mai|juni|juli|oktober|dezember"
)
_DAYS = (
    "monday|tuesday|wednesday|thursday|friday|saturday|sunday|montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag"
)
# "since May", "seit letzter Woche", and not "since the launch"
_SINCE = re.compile(
    rf",? ?\b(?:since|seit) (?:(?:early|mid|late|anfang|mitte|ende|letzte[nmr]|diese[nmr]|dem|der|last|this|the|"
    rf"start of|beginning of) )*(?:{_MONTHS}|{_DAYS}|{_UNITS}|{_EINHEITEN}|q[1-4]|\d{{4}}|yesterday|today|recently|"
    r"gestern|heute|kurzem|neuestem)\b(?: \d{4})?,?",
    re.IGNORECASE,
)
# "Dogs are allowed in the office again"
_AGAIN = re.compile(r"\b(?:again|wieder)\b", re.IGNORECASE)
# "The hotline has a new number: 555-0143"
_NEW_VALUE = re.compile(
    r"^(?P<thing>[^,:;]{2,60}?) (?:has|have|got|gets|hat|haben|bekommt|bekommen|bekam)(?: now| jetzt| nun)? "
    r"(?:an? |eine?[nrms]? )?(?:new|neue[nrms]?) (?P<what>[^.:,]{2,40}?)(?::|,| [-\u2013]) (?P<value>\S.*)$",
    re.IGNORECASE,
)
# "We left Jira for Linear", "The Zebra tool is gone": what is over is named, and the older sentence is about it.
_THING = r"(?P<thing>[^,:;]{2,60}?)"
_GONE = [re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bwe(?:'ve| have| just| finally)* (?:left|got rid of|gave up|given up|stopped using|moved away from|moved off) "
    rf"{_THING}(?: (?:for|in favou?r of|last|this|in|since|because|and)\b.*)?$",
    rf"^{_THING} (?:is|are|was|were|has been|have been|got) (?:gone|retired|decommissioned|discontinued|shut down|"
    r"switched off|phased out|removed)\b",
    rf"\bwir haben {_THING} (?:\w+ )?(?:verlassen|aufgegeben|abgelöst)\b",
    rf"^{_THING} (?:ist|sind|wurde|wurden) (?:\w+ )?(?:weg|abgeschaltet|ausgemustert|entfernt|stillgelegt)\b",
    rf"\b(?:nutzen|verwenden|benutzen|haben|brauchen|gibt es)(?: wir)? kein\w* {_THING} mehr\b",
)]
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
_BASE_FORM = {
    "kept": "keep", "sent": "send", "held": "hold", "paid": "pay", "built": "build", "written": "write",
    "made": "make", "sold": "sell", "led": "lead", "met": "meet", "given": "give", "taken": "take",
    "chosen": "choose", "bought": "buy", "brought": "bring", "told": "tell", "shown": "show",
    "rewritten": "write", "rewrote": "write", "rebuilt": "build", "redesigned": "design",
}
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


def _root(word: str) -> str:
    """The same for "shift" and "shifts", which ``stem`` shortens once each, to "shif" and "shift"."""
    root = stem(word)
    while (shorter := stem(root)) != root:
        root = shorter
    return root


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
            plain = _BASE_FORM.get(low) or (_PARTICIPLE.sub("", low) if len(low) > 6 else low)
            found.append(_Token(word, _root(plain.replace("’", "'").removesuffix("'s"))))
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
            word = word if _root(word) == token.key else _PARTICIPLE.sub("", word)
            found.append(word[: len(token.key)])
    return list(dict.fromkeys(found))


# "It is the only one that does this", "They are the point of contact": without the text around it, nobody knows who.
_POINTS_ELSEWHERE = re.compile(
    r"^(?:it|its|they|their|them|he|his|him|she|her|here|both|there(?! (?:is|are)\b)|"
    r"th(?:is|at|ese|ose)(?= (?:is|are|was|were|will|has|have|means|also|can|does|did)\b)|"
    r"er|sie|es|dies(?:e[rsmn]?)?(?= (?:ist|sind|war|hat|wird|kann)\b)|ihr\w{0,2}|seine?\w{0,2}|deren|dessen|dort|"
    r"dabei|damit|dazu)\b",
    re.IGNORECASE,
)
# "Reviewed by Marcus.", "working out of the Porto office", "is led by Greta", "and was approved"
_NO_SUBJECT = re.compile(
    r"^(?i:\w+ed (?:by|in|on|at|to|for|with|from|as|under)\b)|^[a-z]+ing\b|"
    r"^(?i:is|are|was|were|has|have|had|will|ist|sind|war|waren|hat|wird)\b|"
    r"^(?:and|or|but|which|who|whose|with|by|for|from|to|of|und|oder|aber|mit|von|für)\b"
)
# What somebody did stays done, whatever happens later.
_DID = re.compile(
    r"^(?:(?!\b(?:is|are|was|were|be|been|has|have|gets?)\b)[^,;])*?"
    r"\b(?:(?!speed|indeed|exceed|succeed|proceed)\w{3,}ed|found|wrote|gave|spoke|went|met|took|made|sent|said|told|"
    r"held|built|left|came|saw|joined)\b",
    re.IGNORECASE,
)
_DID_GERMAN = re.compile(
    r"\b(?:hat|haben|hatte|hatten)\b.*\b(?:\w*ge\w+(?:t|en)|\w+iert|be\w+en|ver\w+(?:t|en)|er\w+(?:t|en))$",
    re.IGNORECASE,
)


def _plain(text: str) -> str:
    return _HOUR.sub(r"\1\2", _REASON.sub("", re.sub(r"\s+", " ", text).strip().rstrip(".! ")))


_MODAL = frozenset(
    "can can't cannot may must should shall will would darf dürfen kann können muss müssen soll sollen".split()
)
# Not "a", as in "4 euros a month".
_ARTICLE = frozenset("the der die das den dem des ein eine einen einem einer eines".split())


def _values(tokens: list[_Token], others: set[str]) -> int:
    """How many things only one of two sentences names. "leitet Lea das Datenteam" names two."""
    count, inside, pause = 0, False, False
    for token in tokens:
        if token.key is None:
            inside = inside and not token.separates
            pause = pause or token.text.lower() in _ARTICLE
        elif token.key in others:
            inside = pause = False
        else:
            count += not inside or pause
            inside, pause = True, False
    return count


def _subject(tokens: list[_Token]) -> set[str]:
    """What a sentence is about: what comes before "is" or "uses", or else the name or word it begins with."""
    found: list[_Token] = []
    for token in tokens:
        if token.text.lower() in _LINKS or token.text.lower() in _MODAL:
            if found:
                return {token.key for token in found}
        elif token.key:
            found.append(token)
    name = found[:1]
    for token in tokens[tokens.index(name[0]) + 1:] if name else ():
        # "Ingrid Adeyemi leads the team" is about both words, "Send invoices by mail" about the first.
        if not token.key or not (name[0].text[0].isupper() and token.text[0].isupper()):
            break
        name.append(token)
    return {token.key for token in name}


def _is_an_event(text: str) -> bool:
    return bool(_DID.match(text) or _DID_GERMAN.search(text))


def _says_so(text: str) -> bool:
    return names_what_it_replaces(text) or any(
        sign.search(text) for sign in (_ENDED, _NOW, _CHANGE_VERB, _SWAPPED, _REDONE, *_GONE)
    )


def _hints_at_it(text: str) -> bool:
    """"Since May", "again". That is also said of what never was different: "Olivia has worked here since May"."""
    return bool(_SINCE.search(text) or _AGAIN.search(text) and not _is_an_event(text))


def says_it_changed(text: str) -> bool:
    """Whether the sentence itself tells that something is no longer as it was."""
    return _says_so(text) or _hints_at_it(text) or bool(_NEW_VALUE.search(text))


def _names_the_old_one(new: str, old: str) -> bool:
    """Whether ``new`` says what is over, or has a new value, and ``old`` is about just that."""
    there = _keys(old)
    if any((match := sign.search(new)) and _keys(match["thing"]) and _keys(match["thing"]) <= there for sign in _GONE):
        return True
    if (match := _NEW_VALUE.search(new)) and _keys(match["thing"]) and _keys(match["thing"]) <= there:
        kind = _kind(match["value"])
        same_kind = kind != "name" and any(_kind(word) == kind for word in old.split())
        return same_kind or bool(_keys(match["what"]) & there)
    return False


def stands_alone(text: str) -> bool:
    """Whether the sentence says what it is about, so that it can be compared with others at all."""
    text = _SINCE.sub("", _plain(text)).strip()
    if text.count("(") != text.count(")"):
        return False  # cut in the middle
    return bool(_keys(text)) and not _POINTS_ELSEWHERE.match(text) and not _NO_SUBJECT.match(text)


def may_outdate(new: str, old: str) -> bool:
    """Whether it is worth asking if ``new`` puts ``old`` out of date.

    A model that is shown two sentences about different people in the same words finds that one replaces the
    other: "Ingrid is the lead for cost optimization in Porto" and "Leonie is the lead for monitoring in
    Oslo". So the choice is made here. If the new sentence says that something changed, half of what the
    shorter one says has to be the same. If not, only one value may differ, or little enough in two
    differently worded ones, and never the thing they are about.
    """
    if not (stands_alone(new) and stands_alone(old)):
        return False
    new, old = _plain(new), _plain(old)
    if _names_the_old_one(new, old):
        return True
    says_so, hints = _says_so(new), _hints_at_it(new)
    # When something began is not what it is about.
    first, second = _tokens(_SINCE.sub("", new)), _tokens(_SINCE.sub("", old))
    here, there = ({token.key for token in tokens if token.key} for tokens in (first, second))
    common = len(here & there)
    if not common or here == there:
        return False
    added, gone = _values(first, there), _values(second, here)
    one_value = added <= 1 and gone <= 1
    if says_so:
        begins = [next(token.key for token in tokens if token.key) for tokens in (first, second)]
        about_others = begins[0] not in there and begins[1] not in here
        if (before := _replaced_value(new)) and _keys(before[0]) & there:
            return True  # "instead of Kibana", and the old one says Kibana
        if _SWAPPED.search(new) and 2 * common >= min(len(here), len(there)):
            return True
        return 2 * common >= min(len(here), len(there)) and (one_value or not about_others)
    about_others = bool(_subject(first) - there) and bool(_subject(second) - here)
    if about_others:
        return False
    if hints and 2 * common >= min(len(here), len(there)):
        return True
    if _is_an_event(new) or _is_an_event(old):
        return False
    return one_value or (
        common >= 2 and 2 * common >= max(len(here), len(there)) and added + gone <= 3
    )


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
