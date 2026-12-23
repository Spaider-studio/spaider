# ruff: noqa: E501
"""What the wording of a sentence says about replacing an older one. No model and no database is involved."""
from __future__ import annotations

import time

import pytest

from app.services import supersession
from app.services.wording import leaves_no_doubt, named_thing, states
from tests.core.test_retired_facts import NEW, OLD

# (what stood there, what arrives, what both are about)
_LISTS = [
    ("Tarnok supports English.", "Tarnok supports Polish.", "Tarnok"),
    ("Tarnok supports English.", "Tarnok now supports Polish.", "Tarnok"),
    ("Brelanda has an office in Rome.", "Brelanda has an office in Oslo.", "Brelanda"),
    ("Dario speaks Italian.", "Dario speaks Danish.", "Dario"),
    ("Tarnok unterstützt Englisch.", "Tarnok unterstützt jetzt auch Polnisch.", "Tarnok"),
    ("Payments run on Postgres.", "Payments run on Redis.", "Payments"),
    # One person can lead two companies, and one team can own two services.
    ("Priya Nair is the CEO of Zephyr.", "Priya Nair is the CEO of Borealis.", "Priya Nair"),
    ("The owner of the billing service is Team Falcon.", "The owner of the search service is Team Falcon.", "Team Falcon"),
    ("Zephyr is headquartered in Lisbon.", "Borealis is headquartered in Lisbon.", "Lisbon"),
    ("Priya Nair is the CEO of Zephyr.", "Lena Ortiz is also a CEO of Zephyr.", "Zephyr"),
    ("Jon Pell is a member of the Vex team.", "Mira Holt is now a member of the Vex team.", "Vex team"),
    ("Orlo is a customer of Vexa.", "Brint is now a customer of Vexa.", "Vexa"),
    ("Orlo ist Kunde von Vexa.", "Brint ist jetzt Kunde von Vexa.", "Vexa"),
    ("Vexa uses Postgres.", "Vexa now uses Redis.", "Vexa"),
    # Both can be true: another post, place, thing, time or condition.
    ("Mira Holt is the CTO of Zephyr.", "Priya Nair is the CEO of Zephyr.", "Zephyr"),
    ("The CEO of Zephyr is Priya Nair.", "The former CEO of Zephyr is Idris Kane.", "Zephyr"),
    ("The headquarters of Vexa is in Oslo.", "The US headquarters of Vexa is in Boston.", "Vexa"),
    ("Vexa sitzt in Rom.", "The US headquarters of Vexa moved to Boston.", "Vexa"),
    ("The version of the billing service is 2.0 in production.", "The version of the billing service is 2.1 in staging.", "billing service"),
    ("In production, the version of the billing service is 2.0.", "In staging, the version of the billing service is now 2.1.", "billing service"),
    ("The version of the billing service in production is 2.0.", "The version of the billing service in staging is now 2.1.", "billing service"),
    ("The owner of the search index is Team Heron.", "The owner of the search index 2 is Team Marten.", "search index"),
    ("The status of ticket Orla-12 is open.", "The status of ticket Orla-13 is now closed.", "Orla-12"),
    ("The status of Project Umbra is active.", "The owner of Project Umbra is now Dana Reyes.", "Project Umbra"),
    ("The owner of the billing service is Team Heron.", "The owner of the billing service is no longer Team Falcon.", "billing service"),
    ("The owner of the billing service is no longer Team Falcon.", "The owner of the billing service is Team Heron.", "billing service"),
    ("The owner of the billing service is Team Heron.", "The owner of the billing service is on vacation.", "billing service"),
    ("Der Eigentümer des Lagersystems ist Team Falke.", "Der Eigentümer des Lagersystems ist im Urlaub.", "Lagersystem"),
    ("The CEO of Zephyr is Priya Nair.", "The CEO of Zephyr is 45 years old.", "Zephyr"),
    ("The CEO of Zephyr is Priya Nair.", "The CEO of Zephyr is the founder of Borealis.", "Zephyr"),
    ("Vexa is headquartered in Oslo.", "Vexa's headquarters are under renovation.", "Vexa"),
    ("The deadline of the audit is 3 May.", "The deadline of the audit is strict.", "audit"),
    ("The deadline of the audit is Friday for Oslo.", "The deadline of the audit is Monday for Rome.", "audit"),
    ("The version of the API is 2.3.", "The version of the API is outdated.", "API"),
    # Not said as a fact, or told about long ago.
    ("Vexa is headquartered in Oslo.", "Vexa moved its headquarters to Rome in 2010.", "Vexa"),
    ("Vexa is headquartered in Oslo.", "Vexa moved its headquarters to Rome ten years ago.", "Vexa"),
    ("Vexa is headquartered in Oslo.", "Vexa almost moved its headquarters to Rome.", "Vexa"),
    ("Vexa is headquartered in Oslo.", "Vexa has not moved its headquarters to Rome.", "Vexa"),
    ("Vexa is headquartered in Oslo.", "If Vexa moved its headquarters to Rome, rents would drop.", "Vexa"),
    ("The status of Project Umbra is active.", "Is the status of Project Umbra cancelled?", "Project Umbra"),
    ("Der Hauptsitz von Vexa ist Oslo.", "Vexa hat seinen Hauptsitz vielleicht nach Rom verlegt.", "Vexa"),
]
_UPDATES = [
    (OLD, NEW, "Zephyr"),
    ("Zephyr's CEO is Idris Kane.", "The CEO of Zephyr is Priya Nair.", "Zephyr"),
    ("The owner of the billing service is Team Falcon.", "The owner of the billing service is Team Heron.", "billing service"),
    ("The status of Project Umbra is active.", "The status of Project Umbra is cancelled.", "Project Umbra"),
    ("Zephyr is headquartered in Lisbon.", "Zephyr is headquartered in Berlin.", "Zephyr"),
    ("Payments run on Postgres.", "Payments now run on MySQL.", "Payments"),
    ("Dana works at Zephyr.", "Dana moved to Borealis.", "Dana"),
    ("Vexa is headquartered in Rome.", "Vexa moved its headquarters to Oslo.", "Vexa"),
    ("Vexa sitzt in Rom.", "Vexa hat seinen Hauptsitz nach Oslo verlegt.", "Vexa"),
    ("Der Status von Projekt Umbra ist aktiv.", "Der Status von Projekt Umbra ist beendet.", "Projekt Umbra"),
    ("Das Team nutzt Jenkins.", "Das Team nutzt Jenkins nicht mehr.", "Team"),
    ("The owner of the customer portal is Team Falcon.", "The owner of the customer portal is Team Heron.", "customer portal"),
    ("The billing service is owned by the payments team.", "The owner of the billing service is @dana.", "billing service"),
    ("The version of the API is 2.3.", "The version of the API is 2.4.", "API"),
    ("Umbra's status is active.", "The status of Project Umbra is now cancelled.", "Umbra"),
    ("The owner of the billing service is Team Falcon.", "Team Falcon is no longer the owner of the billing service.", "billing service"),
    ("Will Smith is the CEO of Zephyr.", "The new CEO of Zephyr is Priya Nair.", "Zephyr"),
    ("Der Eigentümer des Lagersystems ist Team Falke.", "Der Eigentümer vom Lagersystem ist Team Reiher.", "Lagersystem"),
    ("The deadline of Orla is Friday at noon.", "The deadline of Orla moved to Monday at noon.", "Orla"),
    ("The status of Project Umbra is active.", "Dana changed the status of Project Umbra to cancelled.", "Project Umbra"),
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


@pytest.mark.parametrize(("old", "new", "about"), _LISTS)
def test_what_may_be_a_list_needs_a_person(old, new, about):
    assert not leaves_no_doubt(new, old, [about])


@pytest.mark.parametrize(("old", "new", "about"), _UPDATES)
def test_a_clear_update_does_not(old, new, about):
    assert leaves_no_doubt(new, old, [about])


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
    for text in ("a " * 149, "the owner of " * 23, "is the status of x " * 15, "x moved its status to " * 13, "a" * 300, "'s " * 100):
        states(text)
        leaves_no_doubt(text * 50, text, ["a"])
    assert time.perf_counter() - started < 2


async def test_a_plainly_stated_attribute_needs_no_model_to_be_recognised(monkeypatch):
    async def refuse(prompt):
        raise AssertionError("asked the model")

    monkeypatch.setattr(supersession, "_llm_json", refuse)
    for _, new, _ in _UPDATES[:5]:
        assert await supersession._is_state_update(new), new


@pytest.mark.parametrize(("text", "asks"), [
    ("Vexa moved its headquarters to Oslo.", False),
    ("Vexa hat seinen Hauptsitz nach Oslo verlegt.", False),
    ("Dana changed the status of Project Umbra to cancelled.", False),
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
