# ruff: noqa: E501
"""What the wording of a sentence says about replacing an older one. No model and no database is involved."""
from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml

from app.services.replacing import may_outdate, stands_alone, telling_words
from app.services.wording import leaves_no_doubt, named_thing, states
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
    # People move to a city as well as to a company.
    ("Dana works at Zephyr.", "Dana moved to Borealis."),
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
# About anything else: what changed, and what only sounds like it.
_ANYTHING = yaml.safe_load((Path(__file__).parents[1] / "eval" / "replacing.yaml").read_text())
_CHANGES = [tuple(pair) for pair in _ANYTHING["updates"]]
_UNSETTLED = [tuple(pair) for pair in _ANYTHING["unsettled"]]
_NOT_THE_SAME = [tuple(pair) for pair in _ANYTHING["different"]]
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


@pytest.mark.parametrize(("old", "new"), _LISTS + _NOT_THE_SAME + _UNSETTLED)
def test_what_may_be_a_list_needs_a_person(old, new):
    assert not leaves_no_doubt(new, old)


@pytest.mark.parametrize(("old", "new"), _UPDATES + _CHANGES)
def test_a_clear_update_does_not(old, new):
    assert leaves_no_doubt(new, old)


@pytest.mark.parametrize(("old", "new"), _CHANGES + _UNSETTLED)
def test_the_older_one_is_found_by_its_wording(old, new):
    """Whatever a model recognised in the two. Without this, nobody would even ask."""
    assert any(word in old.lower() for word in telling_words(new)) and may_outdate(new, old)


@pytest.mark.parametrize(("new", "old"), [
    # Two people, two projects, in the same words.
    ("Ingrid Adeyemi is Nexora's lead for cost optimization, working out of the Porto office.", "Leonie Holloway is Nexora's lead for drift monitoring, working out of the Oslo office."),
    ("The demand forecasting project for Sundial is led by Mateo.", "The equipment maintenance project for Cascade is led by Bjorn."),
    ("Mira Koch leads the Atlas project.", "Jana Vogt leads the Umbra project."),
    ("Ingrid Adeyemi is Nexora's lead for data in Porto.", "Ingrid Halloran is Nexora's lead for data in Porto."),
    ("The triage project for Vantage is led by Leonie Holloway.", "Leonie Holloway is the lead for drift monitoring for vision systems."),
    # Nobody knows what "it" is, and a piece says nothing about anyone.
    ("is led by Greta Quinn", "is led by Imani Holloway"),
    ("and was greenlit with a budget of 1,160,000", "and was greenlit with a budget of 1,270,000"),
    ("It is the only engagement for Ironwood.", "It is the only engagement for Sundial."),
    ("They are the point of contact for annotation quality.", "They are the point of contact for drift monitoring."),
    ("working out of the Kigali office under badge 8113", "working out of the Porto office under badge 6201"),
    ("Reviewed by Jin.", "Reviewed by Marcus."),
    # What somebody did stays done.
    ("Sara merged PR 231 into the shop.", "Sara merged PR 216 into the shop."),
    ("Jana hat den Fehler in der Suche behoben.", "Jana hat den Fehler im Export behoben."),
    ("The canteen closes at 2 pm.", "The canteen closes at 2 pm."),
])
def test_two_different_things_in_the_same_words_are_not_compared(new, old):
    assert not may_outdate(new, old) and not may_outdate(old, new)


@pytest.mark.parametrize(("text", "alone"), [
    ("This project uses pnpm.", True), ("This is the only one.", False), ("There is no minimum order.", True),
    ("Shipping takes 5 days.", True), ("We review pull requests.", True), ("Their contact is Dana.", False),
])
def test_whether_a_sentence_says_what_it_is_about(text, alone):
    assert stands_alone(text) is alone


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
        leaves_no_doubt(text[:480], text[:480])
    assert time.perf_counter() - started < 2


@pytest.mark.parametrize(("old", "new"), [
    ("The on-call shift lasts one week.", "On-call shifts were shortened to three days."),
    ("We ship the desktop app with Electron.", "We replaced Electron with Tauri for the desktop app."),
    ("Our error tracker is Sentry.", "We dropped Sentry and use GlitchTip as our error tracker."),
    ("Wir verschicken Rechnungen per Post.", "Wir verschicken Rechnungen per E-Mail."),
    ("Der Newsletter erscheint monatlich.", "Der Newsletter erscheint jetzt wöchentlich."),
    ("The API key is rotated every 90 days.", "The API key is rotated every 30 days."),
])
def test_one_changed_value_is_worth_a_question(old, new):
    assert may_outdate(new, old)


@pytest.mark.parametrize(("old", "new"), _ANYTHING["told"])
def test_other_ways_to_say_that_something_changed_are_noticed(old, new):
    assert may_outdate(new, old)


@pytest.mark.parametrize(("old", "new"), [
    # The same words, and nothing that changed.
    ("Priya has worked at Vexa since 2021.", "Olivia has worked at Vexa since 2019."),
    ("Omar has led the web team since June.", "Lea has led the data team since May."),
    ("Seit Juni leitet Omar das Webteam.", "Seit Mai leitet Lea das Datenteam."),
    ("The build runs on Jenkins.", "The build failed again."),
    ("Mira flew to Rome in March.", "Mira is back in Oslo again."),
    ("Tess likes tea.", "Tess left the company."),
    ("Sprint 13 has 20 tickets.", "Sprint 14 has a new goal: fewer bugs."),
    ("The new server has 64 GB.", "The old Zebra server is gone."),
])
def test_the_same_words_do_not_always_mean_a_change(old, new):
    assert not may_outdate(new, old)
