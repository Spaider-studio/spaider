# ruff: noqa: E501
"""What the wording of a sentence says about replacing an older one. No model and no database is involved."""
from __future__ import annotations

import time

import pytest

from app.services import supersession
from app.services.wording import leaves_no_doubt, named_thing, states, states_the_present
from tests.core.test_retired_facts import NEW, OLD

# (what stood there, what arrives)
_LISTS = [
    ("Tarnok supports English.", "Tarnok supports Polish."),
    ("Tarnok supports English.", "Tarnok now supports Polish."),
    ("Brelanda has an office in Rome.", "Brelanda has an office in Oslo."),
    ("Dario speaks Italian.", "Dario speaks Danish."),
    ("Tarnok unterstützt Englisch.", "Tarnok unterstützt jetzt auch Polnisch."),
    ("Payments run on Postgres.", "Payments run on Redis."),
    # One person can lead two companies, and one team can own two services.
    ("Priya Nair is the CEO of Zephyr.", "Priya Nair is the CEO of Borealis."),
    ("The owner of the billing service is Team Falcon.", "The owner of the search service is Team Falcon."),
    ("Zephyr is headquartered in Lisbon.", "Borealis is headquartered in Lisbon."),
    ("Priya Nair is the CEO of Zephyr.", "Lena Ortiz is also a CEO of Zephyr."),
    ("Jon Pell is a member of the Vex team.", "Mira Holt is now a member of the Vex team."),
    ("Orlo is a customer of Vexa.", "Brint is now a customer of Vexa."),
    ("Orlo ist Kunde von Vexa.", "Brint ist jetzt Kunde von Vexa."),
    ("Vexa uses Postgres.", "Vexa now uses Redis."),
    # Both can be true: another post, place, thing, time or condition.
    ("Mira Holt is the CTO of Zephyr.", "Priya Nair is the CEO of Zephyr."),
    ("The CEO of Zephyr is Priya Nair.", "The former CEO of Zephyr is Idris Kane."),
    ("The headquarters of Vexa is in Oslo.", "The US headquarters of Vexa is in Boston."),
    ("Vexa sitzt in Rom.", "The US headquarters of Vexa moved to Boston."),
    ("The version of the billing service is 2.0 in production.", "The version of the billing service is 2.1 in staging."),
    ("In production, the version of the billing service is 2.0.", "In staging, the version of the billing service is now 2.1."),
    ("The version of the billing service in production is 2.0.", "The version of the billing service in staging is now 2.1."),
    ("The owner of the search index is Team Heron.", "The owner of the search index 2 is Team Marten."),
    ("The status of ticket Orla-12 is open.", "The status of ticket Orla-13 is now closed."),
    ("The status of Project Umbra is active.", "The owner of Project Umbra is now Dana Reyes."),
    ("The owner of the billing service is Team Heron.", "The owner of the billing service is no longer Team Falcon."),
    ("The owner of the billing service is no longer Team Falcon.", "The owner of the billing service is Team Heron."),
    ("The owner of the billing service is Team Heron.", "The owner of the billing service is on vacation."),
    ("Der Eigentümer des Lagersystems ist Team Falke.", "Der Eigentümer des Lagersystems ist im Urlaub."),
    ("The CEO of Zephyr is Priya Nair.", "The CEO of Zephyr is 45 years old."),
    ("The CEO of Zephyr is Priya Nair.", "The CEO of Zephyr is the founder of Borealis."),
    ("Vexa is headquartered in Oslo.", "Vexa's headquarters are under renovation."),
    ("The deadline of the audit is 3 May.", "The deadline of the audit is strict."),
    ("The deadline of the audit is Friday for Oslo.", "The deadline of the audit is Monday for Rome."),
    ("The version of the API is 2.3.", "The version of the API is outdated."),
    ("The CEO of Zephyr is Ana Roth.", "The interim CEO of Zephyr was Tom Beck."),
    ("The CEO of Zephyr is Ana Roth.", "The CEO of Zephyr is Danish."),
    ("The CEO of Zephyr is Tom Beck.", "The CEO of Zephyr is Ana Roth's brother."),
    ("The CEO of Zephyr is Ana Roth.", "The CEO of Zephyr moved to New York."),
    ("The CEO of Zephyr is Ana Roth.", "Zephyr's CEO moved to Oslo."),
    ("The status of Project Umbra is active.", "The status of Project Umbra is unknown to Piet."),
    ("The status of Project Umbra is active.", "The status of Project Umbra is unknown."),
    ("The status of Project Umbra is active.", "The status of Project Umbra is updated weekly."),
    ("Der Status von Projekt Umbra ist aktiv.", "Der Status von Projekt Umbra ist jeden Montag Thema."),
    ("The owner of the billing service is Team Falcon.", "The owner of the billing service now works from home."),
    ("The owner of the billing service is Team Heron.", "The owner of the billing service is Team Falcon's sister team."),
    ("The owner of the billing service is Team Heron.", "The owner of the billing service was Team Falcon."),
    # Someone else was replaced, elsewhere or as something else.
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck replaced Mira Holt as CEO of Zephyr."),
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck replaced Ana Roth as CTO of Zephyr."),
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck replaced Ana Roth as CEO of Zephyr Germany."),
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck replaced Ana Roth as interim CEO of Zephyr."),
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck replaced Ana Roth as CEO of Zephyr in 2019."),
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck has not replaced Ana Roth as CEO of Zephyr."),
    ("The CEO of Zephyr is Tom Beck.", "Ana Roth was replaced by Tom Beck as CEO of Zephyr."),
    ("Der CEO von Zephyr ist Ana Roth.", "Tom Beck hat Ana Roth als CEO von Zephyr kritisiert."),
    ("Tom Beck replaced Ana Roth as CEO of Zephyr.", "The CEO of Zephyr is Ana Roth."),
    ("Tom Beck has not replaced Ana Roth as CEO of Zephyr.", "The CEO of Zephyr is Mira Holt."),
    ("Mira Holt leads Zephyr.", "Tom Beck replaced Ana Roth as CEO of Zephyr."),
    # Not said as a fact, or told about long ago.
    ("Vexa is headquartered in Oslo.", "Vexa moved its headquarters to Rome in 2010."),
    ("Vexa is headquartered in Oslo.", "Vexa moved its headquarters to Rome ten years ago."),
    ("Vexa is headquartered in Oslo.", "Vexa almost moved its headquarters to Rome."),
    ("Vexa is headquartered in Oslo.", "Vexa has not moved its headquarters to Rome."),
    ("Vexa is headquartered in Oslo.", "If Vexa moved its headquarters to Rome, rents would drop."),
    ("The status of Project Umbra is active.", "Is the status of Project Umbra cancelled?"),
    ("Der Hauptsitz von Vexa ist Oslo.", "Vexa hat seinen Hauptsitz vielleicht nach Rom verlegt."),
]
_UPDATES = [
    (OLD, NEW),
    ("Zephyr's CEO is Idris Kane.", "The CEO of Zephyr is Priya Nair."),
    ("The owner of the billing service is Team Falcon.", "The owner of the billing service is Team Heron."),
    ("The status of Project Umbra is active.", "The status of Project Umbra is cancelled."),
    ("Zephyr is headquartered in Lisbon.", "Zephyr is headquartered in Berlin."),
    ("Payments run on Postgres.", "Payments now run on MySQL."),
    ("Dana works at Zephyr.", "Dana moved to Borealis."),
    ("Vexa is headquartered in Rome.", "Vexa moved its headquarters to Oslo."),
    ("Vexa sitzt in Rom.", "Vexa hat seinen Hauptsitz nach Oslo verlegt."),
    ("Der Status von Projekt Umbra ist aktiv.", "Der Status von Projekt Umbra ist beendet."),
    ("Das Team nutzt Jenkins.", "Das Team nutzt Jenkins nicht mehr."),
    ("The owner of the customer portal is Team Falcon.", "The owner of the customer portal is Team Heron."),
    ("The billing service is owned by the payments team.", "The owner of the billing service is @dana."),
    ("The version of the API is 2.3.", "The version of the API is 2.4."),
    ("The CEO of Zephyr is Ana Roth.", "Ludwig van Beek is the CEO of Zephyr."),
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck replaced Ana Roth as CEO of Zephyr."),
    ("The CEO of Zephyr is Ana Roth.", "Ana Roth was replaced by Tom Beck as the CEO of Zephyr last week."),
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck took over from Ana Roth as CEO of Zephyr."),
    ("The CEO of Zephyr is Ana Roth.", "Tom Beck took over as CEO of Zephyr."),
    ("The billing service is owned by the payments team.", "Team Heron replaced the payments team as owner of the billing service."),
    ("Der CEO von Zephyr ist Ana Roth.", "Tom Beck löst Ana Roth als CEO von Zephyr ab."),
    ("Der CEO von Zephyr ist Ana Roth.", "Tom Beck hat Ana Roth gestern als CEO von Zephyr abgelöst."),
    ("Tom Beck replaced Ana Roth as CEO of Zephyr.", "Mira Holt is the CEO of Zephyr."),
    ("The status of Project Umbra is active.", "The status of Project Umbra is on hold."),
    ("Der Status von Projekt Umbra ist aktiv.", "Der Status von Projekt Umbra ist in Prüfung."),
    ("The owner of the billing service is Team Falcon.", "The owner of the billing service changed to Team Heron."),
    ("Umbra's status is active.", "The status of Project Umbra is now cancelled."),
    ("The owner of the billing service is Team Falcon.", "Team Falcon is no longer the owner of the billing service."),
    ("Will Smith is the CEO of Zephyr.", "The new CEO of Zephyr is Priya Nair."),
    ("Der Eigentümer des Lagersystems ist Team Falke.", "Der Eigentümer vom Lagersystem ist Team Reiher."),
    ("The deadline of Orla is Friday at noon.", "The deadline of Orla moved to Monday at noon."),
    ("The status of Project Umbra is active.", "Dana changed the status of Project Umbra to cancelled."),
]
_STATED = [
    ("The owner of the billing service is Team Falcon.", "owner", "billing service", "Team Falcon"),
    ("The billing service is owned by Team Falcon.", "owner", "billing service", "Team Falcon"),
    ("Team Falcon is the owner of the billing service.", "owner", "billing service", "Team Falcon"),
    ("As of today, the billing service's owner is now Team Falcon!", "owner", "billing service", "Team Falcon"),
    ("Der Eigentümer des Lagersystems ist Team Falke.", "owner", "Lagersystems", "Team Falke"),
    ("The status of ticket Orla-12 is closed.", "status", "Orla-12", "closed"),
    ("The owner of Project Umbra is Dana Reyes.", "owner", "Project Umbra", "Dana Reyes"),
    ("The version of the billing service in staging is 2.1.", "version", "billing service", "2.1"),
    ("Vexa moved its headquarters from Rome to Oslo.", "seat", "Vexa", "Oslo"),
    ("Vexa hat seinen Hauptsitz von Rom nach Oslo verlegt.", "seat", "Vexa", "Oslo"),
    ("The deadline for the audit was moved to 2026-05-01.", "deadline", "audit", "2026-05-01"),
]
_NOT_STATED = [
    "The owner of the billing service and the search index is Team Falcon.",
    "The owner of the API that Vexa uses is Dana.",
    "The owner of our website is Dana.",
    "The owner of a service is responsible for uptime.",
    "The status of this is unclear.",
    "Vexa changed its status page to a new vendor.",
    "Dana moved to Borealis.",
    "Priya Nair met the owner of Zephyr.",
    "",
]


@pytest.mark.parametrize(("old", "new"), _LISTS)
def test_what_may_be_a_list_needs_a_person(old, new):
    assert not leaves_no_doubt(new, old)


@pytest.mark.parametrize(("old", "new"), _UPDATES)
def test_a_clear_update_does_not(old, new):
    assert leaves_no_doubt(new, old)


@pytest.mark.parametrize(("text", "attribute", "thing", "value"), _STATED)
def test_reading_what_a_sentence_is_about(text, attribute, thing, value):
    stated = states(text)
    assert (stated.attribute, stated.name, stated.value, stated.negated) == (attribute, thing, value, False)
    assert named_thing(text) == thing


@pytest.mark.parametrize("text", _NOT_STATED)
def test_what_cannot_be_read_is_not_guessed(text):
    assert states(text) is None


def test_reading_takes_no_time():
    """Every candidate is read, and a sentence can be anything."""
    started = time.perf_counter()
    for text in ("a " * 149, "the owner of " * 23, "is the status of x " * 15, "x moved its status to " * 13, "a" * 300, "'s " * 100, "is " * 100, "x replaced y as " * 18):
        states(text)
        leaves_no_doubt(text * 50, text)
        states_the_present(text * 50)
    assert time.perf_counter() - started < 2


async def test_a_plainly_stated_attribute_needs_no_model_to_be_recognised(monkeypatch):
    async def refuse(prompt):
        raise AssertionError("asked the model")

    monkeypatch.setattr(supersession, "_llm_json", refuse)
    for _, new in _UPDATES[:5]:
        assert await supersession._is_state_update(new), new


@pytest.mark.parametrize(("text", "asks"), [
    ("Vexa moved its headquarters to Oslo.", False),
    ("Vexa hat seinen Hauptsitz nach Oslo verlegt.", False),
    ("Dana changed the status of Project Umbra to cancelled.", False),
    ("Tom Beck replaced Ana Roth as CEO of Zephyr.", False),
    ("Tom Beck hat Ana Roth als CEO von Zephyr abgelöst.", False),
    ("Tom Beck replaced Ana Roth as CEO of Zephyr in 2010.", True),
    ("Tom Beck replaced the old printer.", True),
    # Told about long ago, not certain, or not about one of the attributes.
    ("Vexa moved its headquarters to Oslo in 2010.", True),
    ("Vexa almost moved its headquarters to Oslo.", True),
    ("Vexa moved its spring party to Oslo.", True),
])
async def test_a_change_of_an_attribute_is_not_taken_for_an_event(monkeypatch, text, asks):
    asked = []

    async def an_event(prompt):
        asked.append(prompt)
        return '{"is_state": false}'

    monkeypatch.setattr(supersession, "_llm_json", an_event)
    assert await supersession._is_state_update(text) is not asks
    assert bool(asked) is asks
