"""
What the wording of a statement says about replacing an older one.

A small model decides which older fact a new one replaces, and it is wrong now
and then. These rules read the sentences themselves. ``states`` tells which
attribute of which thing a sentence is about, such as the owner of the billing
service. ``leaves_no_doubt`` decides whether a replacement may happen without
asking a person.

The rules know English and German, and only sentences built in the usual ways.
What they cannot read is left to a person, never guessed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.services.replacing import differ_in_one_value, names_what_it_replaces, replaces

# What a thing has one of at a time, in the words that name it. Everything else
# may be a list, so a person decides.
_ONE_AT_A_TIME = {
    "ceo": r"ceo|chief executive(?: officer)?|vorstandsvorsitzende[rn]?",
    "cto": r"cto",
    "cfo": r"cfo",
    "coo": r"coo",
    "seat": r"headquarter(?:s|ed)?|hq|hauptsitz|firmensitz",
    "owner": r"owner|owned by|eigentümer(?:in)?|inhaber(?:in)?",
    "status": r"status",
    "version": r"version",
    "deadline": r"deadline|due date|frist|stichtag",
}
_ANY = "|".join(_ONE_AT_A_TIME.values())

_SAYS_IT_CHANGED = re.compile(
    r"\b(?:now|no longer|not any ?more|anymore|replace[sd]|succeed(?:s|ed)|t(?:ook|akes) over|"
    r"(?:moved|switched|changed|migrated) (?:[\w-]+ ){0,4}(?:to|from)|became|instead of|from now on|as of|used to|"
    r"formerly|jetzt|nun|nicht mehr|ab sofort|umgezogen|verlegt|ersetzt|abgelöst|gewechselt|statt|früher)\b",
    re.IGNORECASE,
)
_ADDS_TO_A_LIST = re.compile(
    r"\b(?:also|too|as well|additionally|another|supports|supported|speaks|offers|an? (?:\w+ )?office|offices|"
    r"uses|members?|customers?|clients?|partners?|"
    r"auch|zudem|außerdem|zusätzlich|weitere[rns]?|unterstützt|spricht|bietet|ein(?:e|en)? (?:\w+ )?büro|büros|"
    r"niederlassung(?:en)?|"
    r"mitglied(?:er)?|kund(?:en?|in(?:nen)?)|partner(?:in(?:nen)?)?)\b",
    re.IGNORECASE,
)
# Not said as a fact. "May" and "Will" are also names, so only in lower case.
_UNSURE = re.compile(
    r"\b(?:[Ii]f|[Uu]nless|[Ww]hether|may|might|could|would|should|will|shall|going to|(?:plan(?:s|ned|ning)?|"
    r"wants?|wanted|propose[sd]?|hope[sd]?|expect(?:s|ed)?|decided|agreed|tried) to|consider(?:s|ed|ing)?|[Mm]aybe|"
    r"[Pp]erhaps|[Pp]robably|[Pp]ossibly|likely|[Rr]eportedly|[Aa]llegedly|[Ss]upposedly|rumou?red|almost|nearly|"
    r"never|(?:not|not yet|has ?n[o'’]t|have ?n[o'’]t|did ?n[o'’]t|was ?n[o'’]t) (?:been )?"
    r"(?:move|switch|change|migrate|replace|succeed)d?(?:ed)?|"
    r"[Ff]alls|[Ww]enn|ob|[Vv]ielleicht|[Ww]ahrscheinlich|[Vv]ermutlich|[Aa]ngeblich|könnte|würde|soll(?:te)?|wird|"
    r"möchte|plant|fast|beinahe|nie|niemals|noch nicht)\b|\?\s*$"
)
# "moved to Rome in 2010" may be older than what is known. "is now" may not.
_TOLD = r"(?:moved|switched|changed|migrated|relocated|transferred|became|took over|replaced|succeeded)"
_TOLD_GERMAN = r"(?:umgezogen|verlegte?|ersetzt|abgelöst|gewechselt|wechselte|geändert|verschoben)"
_BACK_THEN = r"\b(?:in|im) (?:\w+ )?(?:19|20)\d\d\b|\bago\b|\bearlier\b|\blast year\b|\bvor \w+ (?:jahr|monat)en"
_LONG_AGO = re.compile(
    rf"^(?!.*\b(?:now|jetzt|nun|no longer|nicht mehr)\b)(?=.*(?:\b{_TOLD}\b|\b{_TOLD_GERMAN}\b)).*(?:{_BACK_THEN})",
    re.IGNORECASE | re.DOTALL,
)

# ── Reading a statement ───────────────────────────────────────────────────

_ARTICLE = r"(?:the|der|die|das|den|dem|des)"
_WORD = r"[^\s,;:!?()\"“”„]+"
_THING = rf"(?:{_ARTICLE} )?(?P<thing>{_WORD}(?: {_WORD}){{0,5}}?)"
_VALUE = r"(?P<value>[^;:?]+)"
# "The European headquarters", "the former CEO": not the same as the one without that word.
_WHAT = (
    rf"(?:(?:{_ARTICLE}|an?|eine?n?|its|their|his|her|seinen?|ihren?) )?"
    rf"(?P<which>(?:[\w-]+ ){{0,3}}?)(?P<what>{_ANY})"
)
_OF = r"(?P<of>of|for|von|vom|der|des|für)"
_IS = r"(?:is|are|ist|sind|lautet|liegt)"
_CHANGED = r"(?:moved|switched|changed|migrated|relocated|transferred)"
_PEOPLE = {"ceo", "cto", "cfo", "coo", "owner"}
_DONE_BY_PEOPLE = {"moved", "switched", "migrated", "relocated"}
_BE = r"(?:(?:has|have|had|was|were|is|hat|been) ){0,2}"
_FROM = r"(?:(?:from|von|vom) [^,;:]+? )?"
_TO_GERMAN = r"(?:nach|auf|zu|zum|in)"
_DONE_GERMAN = r"(?:verlegt|verschoben|geändert|gewechselt)"
_ADVERBS = r"(?P<adverb>(?:now|currently|no longer|not|jetzt|nun|aktuell|derzeit|nicht mehr|nicht) )"
_BECOMES = (
    rf"(?:{_IS} {_VALUE}|{_BE}(?P<verb>{_CHANGED}) {_FROM}to (?P<to>[^;:?]+)"
    rf"|(?:wurde|hat) {_FROM}{_TO_GERMAN} (?P<nach>[^;:?]+?) {_DONE_GERMAN})"
)
_WHO = rf"(?P<value>{_WORD}(?: {_WORD}){{0,4}}?)"
_REPLACED = rf"(?P<replaced>{_WORD}(?: {_WORD}){{0,4}}?)"
_LATELY = (
    r"(?: (?:now|today|yesterday|this week|this month|last week|last month|"
    r"jetzt|heute|gestern|diese woche|diesen monat|letzte woche|letzten monat))?"
)
_AS = rf"as {_WHAT} {_OF} {_THING}{_LATELY}"
_SHAPES = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # The owner of the billing service is Team Heron. The deadline of Orla moved to Friday.
        rf"{_WHAT} {_OF} {_THING} {_BECOMES}",
        # Vexa's headquarters are in Oslo.
        rf"{_THING}(?:['’]s|(?<=s)['’]) {_WHAT} {_BECOMES}",
        # Team Heron is the owner of the billing service.
        rf"(?P<value>{_WORD}(?: {_WORD}){{0,7}}?) (?:{_IS}|became|wurde) {_ADVERBS}?{_WHAT} {_OF} {_THING}"
        rf"(?: (?:now|today|jetzt|heute))?",
        # Tom Beck replaced Ana Roth as CEO of Zephyr. Tom Beck took over as CEO of Zephyr.
        rf"{_REPLACED} (?:was|has been|is) (?:replaced|succeeded) by {_WHO} {_AS}",
        rf"{_WHO} (?:has )?(?:replaced|replaces|succeeded|succeeds) {_REPLACED} {_AS}",
        rf"{_WHO} (?:has )?(?:took|taken|takes) over (?:from {_REPLACED} )?{_AS}",
        # Tom Beck löst Ana Roth als CEO von Zephyr ab.
        rf"{_WHO} (?:löste?|ersetzte?|folgte? auf) {_REPLACED}{_LATELY} als {_WHAT} {_OF} {_THING}{_LATELY}(?: ab)?",
        rf"{_WHO} hat {_REPLACED}{_LATELY} als {_WHAT} {_OF} {_THING}{_LATELY} (?:abgelöst|ersetzt)",
        # Vexa moved its headquarters to Oslo.
        rf"{_THING} (?:(?:has|have) )?{_CHANGED} {_WHAT} {_FROM}to {_VALUE}",
        rf"{_THING} hat {_WHAT} {_FROM}{_TO_GERMAN} (?P<value>[^;:?]+?) {_DONE_GERMAN}",
        rf"{_THING} (?:verlegte?|verschiebt|verschob|änderte?|wechselte?) {_WHAT} {_FROM}{_TO_GERMAN} {_VALUE}",
        # Dana changed the status of Project Umbra to cancelled.
        rf"{_WORD}(?: {_WORD}){{0,3}} (?:(?:has|have) )?{_CHANGED} {_WHAT} {_OF} {_THING} {_FROM}to {_VALUE}",
        # The billing service is owned by Team Heron. Vexa is headquartered in Oslo.
        rf"{_THING} (?:is|ist) {_ADVERBS}?"
        rf"(?P<which>)(?P<what>owned by|headquartered|at version|on version) (?:in |at )?{_VALUE}",
        # Vexa has its headquarters in Oslo.
        rf"{_THING} (?:has|hat) {_WHAT} (?:in |at |of |am )?{_VALUE}",
    )
]
_LEAD = re.compile(r"(?P<lead>[^,:]{1,40})[,:] (?P<rest>.+)", re.DOTALL)
_LEAD_SAYS_NOTHING = re.compile(
    r"(?:update|fyi|note|info|hinweis|heads up|today|now|currently|heute|jetzt|aktuell|from now on|ab sofort|"
    r"(?:as of|starting|since|effective|ab|seit) .+)",
    re.IGNORECASE,
)
# A "thing" with one of these in it is a clause or two things. One that starts
# with a pronoun can be anything.
_NOT_ONE_THING = re.compile(
    r"\b(?:and|or|that|which|who|whose|where|when|what|is|are|was|were|be|has|have|had|does|"
    r"und|oder|dass|ist|sind|war|hat|haben)\b"
    r"|^(?:this|these|those|it|its|his|her|their|them|my|your|our|us|an?|each|every|all|any|some|most|no|both|one|"
    r"dies\w*|jede\w*|alle\w*|sein\w{0,2}|ihr\w{0,2}|mein\w{0,2}|unser\w{0,2}|euer|eure\w?|eine?[rmns]?|kein\w{0,2})\b",
    re.IGNORECASE,
)
_CONDITION = re.compile(
    r"(?<=\S )(?:in|on|for|at|under|during|until|except|within|only|since|"
    r"für|im|auf|bei|während|bis|außer|nur|seit)\b.*",
    re.IGNORECASE | re.DOTALL,
)
_SAME_AS_WITHOUT = re.compile(
    r"\b(?:current|new|official|actual|aktuelle[rn]?|neue[rn]?|offizielle[rn]?)\b", re.IGNORECASE
)
_ADVERB = re.compile(r"^(?:now|currently|presently|still|jetzt|nun|aktuell|derzeit|momentan|weiterhin) ", re.IGNORECASE)
_NO = re.compile(r"^(?:no longer|not|nicht mehr|nicht|kein\w{0,2}) ", re.IGNORECASE)
_DENIED = re.compile(r"\b(?:not|never|nicht|nie)\b", re.IGNORECASE)
_PRONOUN = re.compile(
    r"^(?:i|we|he|she|they|it|this|that|you|who|there|ich|wir|er|sie|es|dies\w*|ihr|wer)\b", re.IGNORECASE
)
_LOWER_CASE_KIND = re.compile(
    r"^(?:ticket|issue|task|bug|story|epic|incident|case|order|project|product|service|team|company|customer|client|"
    r"server|repo|repository) (?=\S*[A-Z0-9])"
)
_AFTER_THE_NAME = re.compile(
    r" (?:in|on|at|since|from|to|by|with|under|during|until|im|am|bei|seit|aus|mit|ab|bis) .*", re.IGNORECASE
)


# "Team Falcon's sister team" and "Ana Roth's brother" are someone else.
_NOT_THEIRS = r"(?!.*(?:['’]s\b|s['’](?:\s|$)))"
_SOMEONE = re.compile(rf"^{_NOT_THEIRS}(?:{_ARTICLE} (?!.*\b(?:of|for|who|that|von|für)\b)\S|[A-ZÄÖÜ@])")
# One word may be "Danish" or "Swedish", so the name has to be a full one.
_FULL_NAME = re.compile(
    rf"^{_NOT_THEIRS}[A-ZÄÖÜ]\S*(?: (?:van|de|den|der|del|della|di|da|dos|la|le|el|al|bin|ten|ter))* [A-ZÄÖÜ]"
)
_DATE_OR_NUMBER = re.compile(r"[A-ZÄÖÜ0-9]")
# "Updated weekly" and "unknown to Piet" are no status.
_STATUS = re.compile(
    r"^(?:(?!unknown|unclear|unbekannt|unklar)[\w-]+|on (?:hold|track|ice)|off track|at risk|"
    r"in (?:progress|review|development|testing|planning|arbeit|prüfung|bearbeitung|planung|entwicklung)|"
    r"under (?:review|development)|to do|auf eis|im verzug)$",
    re.IGNORECASE,
)
_VALUES = {
    **dict.fromkeys(("ceo", "cto", "cfo", "coo"), _FULL_NAME),
    "owner": _SOMEONE,
    "status": _STATUS,
    "seat": re.compile(rf"^(?:(?:in|at|im|am) )?(?:{_ARTICLE} )?[A-ZÄÖÜ0-9]"),
    "deadline": _DATE_OR_NUMBER,
    "version": _DATE_OR_NUMBER,
}


@dataclass(frozen=True)
class Stated:
    """One attribute of one thing, as a sentence states it."""

    attribute: str
    thing: str  # in lower case, for comparing
    name: str  # as an entity would be called
    value: str
    which: str = ""  # "european" of "the European headquarters"
    condition: str = ""  # "in staging"
    negated: bool = False
    replaced: str = ""  # "Ana Roth" of "Tom Beck replaced Ana Roth as CEO"
    about_them: bool = False  # "The CEO of Zephyr moved to Oslo" does not say who it is

    @property
    def plain(self) -> bool:
        return not self.which and not self.condition

    @property
    def answers(self) -> bool:
        """Whether the value can be one. "The owner is on vacation" says something else."""
        return (
            not self.about_them
            and bool(_VALUES[self.attribute].search(self.value))
            and not _PRONOUN.match(self.value)
        )

    def about_the_same(self, other: "Stated") -> bool:
        """Whether both may be about one thing. "Umbra" may be "Project Umbra"."""
        return self.attribute == other.attribute and (
            self.thing == other.thing
            or self.thing.endswith(f" {other.thing}") or other.thing.endswith(f" {self.thing}")
        )

    def rules_out(self, other: "Stated") -> bool:
        """Whether only one of the two can be true, going by their wording."""
        if (self.attribute, self.which, self.condition) != (other.attribute, other.which, other.condition):
            return False
        if self.replaced and _bare(self.replaced) != _bare(other.value):
            # Nothing is known about how the one before the last came to go.
            return False
        if other.replaced and _bare(other.replaced) == _bare(self.value):
            # The older one says that they were replaced, so this may just be out of date.
            return False
        if self.negated or other.negated:
            # "No longer Team Falcon" says nothing against Team Heron.
            return self.negated != other.negated and self.value.lower() == other.value.lower()
        return self.answers and other.answers


def _bare(name: str) -> str:
    return re.sub(rf"^{_ARTICLE} ", "", name.lower())


def _base(thing: str, of: Optional[str]) -> str:
    """"des Lagersystems" is about the same as "vom Lagersystem"."""
    if (of or "").lower() != "des":
        return thing.lower()
    first, _, rest = thing.lower().partition(" ")
    return " ".join(filter(None, [re.sub(r"(?<=\w{3})(?<!s)s$", "", first), rest]))


def states(text: str) -> Optional[Stated]:
    """What a sentence states about something that has only one of it at a time, if it can be read."""
    text = re.sub(r"\s+", " ", text or "").strip().rstrip(".! ")
    if not text or len(text) > 300:
        return None
    lead = ""
    if match := _LEAD.fullmatch(text):
        lead, text = match["lead"], match["rest"]
        if _LEAD_SAYS_NOTHING.fullmatch(lead):
            lead = ""
    for shape in _SHAPES:
        match = shape.fullmatch(text)
        if not match:
            continue
        found = match.groupdict()
        if "replaced" in found and (_UNSURE.search(text) or _DENIED.search(found["value"])):
            continue
        thing = found["thing"]
        if _NOT_ONE_THING.search(thing):
            continue
        what = found["what"].lower()
        attribute = "version" if what.endswith("version") else next(
            name for name, words in _ONE_AT_A_TIME.items() if re.fullmatch(words, what)
        )
        value = found.get("value") or found.get("to") or found.get("nach")
        value = _ADVERB.sub("", (found.get("adverb") or "") + value)
        negated = bool(_NO.match(value))
        value = _NO.sub("", value)
        condition = _CONDITION.search(value)
        if condition and attribute == "deadline" and not condition[0].lower().startswith(("for ", "für ")):
            condition = None  # "Friday at noon"
        name = _AFTER_THE_NAME.sub("", _LOWER_CASE_KIND.sub("", thing))
        return Stated(
            attribute=attribute,
            thing=_base(thing, found.get("of")),
            name=name,
            value=value,
            which=" ".join(_SAME_AS_WITHOUT.sub("", found["which"]).lower().split()),
            condition=" ".join(filter(None, [lead, condition and condition[0]])).lower(),
            negated=negated,
            replaced=found.get("replaced") or "",
            about_them=attribute in _PEOPLE and (found.get("verb") or "").lower() in _DONE_BY_PEOPLE,
        )
    return None


def named_thing(text: str) -> Optional[str]:
    """The thing a sentence is about, such as "billing service", if it can be read for certain."""
    stated = states(text)
    return stated.name if stated and not _UNSURE.search(text) else None


# ── Deciding ──────────────────────────────────────────────────────────────

# "The owner of the billing service now works from home", "Zephyr's CEO moved to Oslo"
_SAYS_MORE_ABOUT = re.compile(
    rf"^(?:{_ARTICLE} )?(?:[\w-]+ ){{0,3}}?(?:{_ANY}) {_OF} "
    rf"|^(?:{_WORD} ){{0,6}}?{_WORD}['’]s? (?:[\w-]+ ){{0,3}}?(?:{_ANY})\b",
    re.IGNORECASE,
)
# "wird jetzt von Mira Koch geleitet" is how it is. "wird jetzt nach Berlin ziehen" is a plan.
_IS_BEING_DONE = re.compile(
    r"\bwird(?= (?:(?:jetzt|nun|ab sofort|inzwischen|mittlerweile) )?(?:[^,;]+ )?"
    r"(?:\w*ge\w+t|\w+iert|(?:be|ver|er|ent|über|unter)\w+t|betrieben|übernommen|gehalten|geschrieben|getragen)"
    r"[.!]?\s*$)"
)
# Longer than any sentence worth reading, and matching takes ever longer.
_LONGEST_SENTENCE = 500


def leaves_no_doubt(new: str, old: str) -> bool:
    """Whether the wording alone shows that ``new`` replaces ``old``, given that a model thinks so.

    Either both state the same attribute of the same thing, and it is one that
    has a single value, or the new sentence says that something changed, and both
    are otherwise the same (see ``replacing``).
    """
    if max(len(new), len(old)) > _LONGEST_SENTENCE:
        return False
    now, before = states(new), states(old)
    if _UNSURE.search(_IS_BEING_DONE.sub("", new)) or _LONG_AGO.search(new):
        return False
    # The customer portal is no list of customers.
    rest = re.sub(re.escape(now.name), "", new, flags=re.IGNORECASE) if now else new
    adds = _ADDS_TO_A_LIST.search(rest)
    if now and before:
        return not adds and now.rules_out(before) and (
            now.thing == before.thing or bool(_SAYS_IT_CHANGED.search(new)) and now.about_the_same(before)
        )
    if adds and not names_what_it_replaces(new) or now is None and _SAYS_MORE_ABOUT.search(new.strip()):
        return False
    # Only one of the two can be read, so what it adds cannot be compared.
    if not all(
        one is None or one.plain and one.answers and (not one.negated or one.value.lower() in other.lower())
        and (one is before or _bare(one.replaced) in other.lower())
        for one, other in ((now, old), (before, new))
    ):
        return False
    attribute = " ".join(re.findall(rf"\b(?:{_ANY})\b", f"{new} {old}", re.IGNORECASE)) if now or before else ""
    return replaces(new, old, ignore=attribute)


def conflicts(new: str, old: str) -> bool:
    """Whether both can hardly be true, going by the wording alone. A hint for a person, never a reason to replace."""
    now, before = states(new), states(old)
    if now and before:
        return now.thing == before.thing and now.rules_out(before)
    return leaves_no_doubt(new, old) or not _ADDS_TO_A_LIST.search(new) and differ_in_one_value(new, old)
