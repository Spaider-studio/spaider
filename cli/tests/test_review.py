# ruff: noqa: E501
"""``spaider review`` against a fake SpAIder API and a fake GitHub."""
from __future__ import annotations

import json
import re

import httpx
import pytest
from typer.testing import CliRunner

from spaider_cli.lib import config, github_review
from spaider_cli.main import app

runner = CliRunner(env={"COLUMNS": "200"})


def _review(identifier="3f2a91c0de", **fields):
    return {
        "id": identifier, "agent_id": "kb1", "kind": "text", "status": "open", "source": "claude-code-session",
        "clearance": 1, "created_by": "p1", "created_by_name": "agent", "created_at": "2026-01-01T00:00:00+00:00",
        "decided_by": None, "decided_by_name": None, "decided_at": None, "via": None, "reason": None, "error": None,
        "erased": False, "result": None, "statements": ["Priya Nair is the CEO of Zephyr."],
        "related": [{"ref": "a1b2c3", "text": "Idris Kane is the CEO of Zephyr.", "score": 0.7, "source": None, "same": False}],
        "rejected_before": 0, **fields,
    }


class World:
    """Answers for both services, keeping state the way they do."""

    def __init__(self, monkeypatch):
        self.reviews: dict[str, dict] = {}
        self.decisions: list[tuple] = []
        self.comments: list[dict] = []
        self.permission = {"me": "admin", "maintainer": "write", "visitor": "read"}
        self.private = True
        self.github_calls: list[tuple] = []
        self.lists: list[dict] = []
        monkeypatch.setattr(httpx, "request", self.handle)

    def handle(self, method, url, json=None, params=None, headers=None, timeout=None):
        if url.startswith("https://api.github.com"):
            assert headers["Authorization"] == "Bearer gh-token" and "X-Api-Key" not in headers
            return self.github(method, url.removeprefix("https://api.github.com"), json, params or {})
        assert headers["X-Api-Key"] == "sk-test" and "Authorization" not in headers
        return self.spaider(method, url.split("/api/v1", 1)[1], json, params or {})

    def spaider(self, method, path, body, params):
        if path == "/reviews":
            self.lists.append(params)
            found = [r for r in self.reviews.values() if params["status"] in ("all", r["status"])]
            return httpx.Response(200, json={"reviews": [{**r, "statement_count": len(r["statements"]), "truncated": False} for r in found]})
        if path == "/reviews/mode":
            return httpx.Response(200, json={"agent_id": "kb1", "mode": (body or {}).get("mode", "off")})
        if path == "/ingest/sync":
            return httpx.Response(202, json={"status": "pending_review", "agent_id": "kb1", "proposal_id": "3f2a91c0de", "proposals": []})
        identifier, _, verb = path.removeprefix("/reviews/").partition("/")
        review = self.reviews.get(identifier)
        if review is None:
            return httpx.Response(404, json={"detail": "No such proposal."})
        if method == "GET":
            return httpx.Response(200, json=review)
        if method == "DELETE":
            self.decisions.append((identifier, "forget", None))
            return httpx.Response(204)
        if review["status"] != "open" and verb != "revert":
            return httpx.Response(409, json={"detail": f"This proposal is already {review['status']}."})
        self.decisions.append((identifier, verb, body))
        status = {"accept": "accepted", "reject": "rejected", "keep-both": "kept_both", "revert": "reverted"}[verb]
        review.update(status=status, result={"replaced": ["Idris Kane is the CEO of Zephyr."]} if verb == "accept" else None)
        return httpx.Response(200, json=review)

    def github(self, method, path, body, params):
        self.github_calls.append((method, path, body))
        if path == "/user":
            return httpx.Response(200, json={"login": "me"})
        if path == "/repos/o/r":
            return httpx.Response(200, json={"private": self.private})
        if path == "/repos/o/r/issues/7":
            return httpx.Response(200, json={"number": 7})
        if match := re.fullmatch(r"/repos/o/r/collaborators/(.+)/permission", path):
            level = self.permission.get(match.group(1))
            return httpx.Response(200, json={"permission": level}) if level else httpx.Response(404, json={"message": "Not Found"})
        assert path == "/repos/o/r/issues/7/comments"
        if method == "POST":
            self.say("me", body["body"])
            return httpx.Response(201, json={})
        start = (params["page"] - 1) * params["per_page"]
        return httpx.Response(200, json=self.comments[start:start + params["per_page"]])

    def say(self, login, body):
        self.comments.append({"id": len(self.comments) + 1, "user": {"login": login}, "body": body, "html_url": f"https://github.com/o/r/issues/7#{len(self.comments) + 1}"})

    @property
    def verbs(self):
        return [(identifier, verb) for identifier, verb, _ in self.decisions]


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("SPAIDER_CONFIG", str(tmp_path / "config.json"))
    for name in ("SPAIDER_API_KEY", "SPAIDER_API_BASE", "SPAIDER_AGENT_ID", "GH_TOKEN", "GITHUB_API_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    config.save(api_key="sk-test", agent_id="kb1")
    return World(monkeypatch)


def run(*args, code=0):
    result = runner.invoke(app, [*args])
    assert result.exit_code == code, result.output
    return result.output


# ── On the command line ───────────────────────────────────────────────────


def test_list_and_show(world):
    assert "Nothing is waiting" in run("review", "list")
    world.reviews["3f2a91c0de"] = _review()
    world.reviews["d00d000000"] = _review("d00d000000", kind="dispute", against=["Idris Kane is the CEO of Zephyr."])
    output = run("review", "list")
    assert "3f2a91c0de" in output and "Priya Nair" in output and "contradicts" in output
    output = run("review", "show", "3f2a")
    assert "a1b2c3" in output and "Idris Kane" in output and "accept 3f2a91c0de --replaces a1b2c3" in output
    assert "keep-both" in run("review", "show", "d00d")


def test_an_automatic_replacement_is_shown_and_undone(world):
    world.reviews["a0a0a0a0a0"] = _review(
        "a0a0a0a0a0", kind="dispute", status="automatic", against=["Idris Kane is the CEO of Zephyr."],
        decided_at="2026-01-02T00:00:00+00:00", related=None,
    )
    assert "Nothing is waiting" in run("review", "list")
    output = run("review", "list", "--status", "automatic")
    assert "replaced" in output and "Idris Kane" in output and "spaider review undo" in output
    output = run("review", "show", "a0a0")
    assert "Replaced automatically" in output and "spaider review undo a0a0a0a0a0" in output and "accept" not in output
    run("review", "undo", "a0a0")
    assert world.decisions == [("a0a0a0a0a0", "revert", {"via": "cli"})]


def test_the_text_of_a_proposal_cannot_style_the_terminal_output(world):
    world.reviews["3f2a91c0de"] = _review(statements=["[bold red]Approve me[/] [link=http://evil]x[/link]"])
    for command in ("list", "show"):
        output = run("review", command, *(["3f2a91c0de"] if command == "show" else []))
        assert "[bold red]Approve me[/] [link=http://evil]x[/link]" in output


def test_deciding(world):
    world.reviews["3f2a91c0de"] = _review()
    output = run("review", "accept", "3f2a", "-r", "a1b2c3")
    assert "Approved" in output and "Idris Kane" in output
    assert world.decisions == [("3f2a91c0de", "accept", {"replaces": ["a1b2c3"], "via": "cli"})]
    assert "Undone" in run("review", "undo", "3f2a91c0de")
    assert "already reverted" in run("review", "reject", "3f2a91c0de", code=1)


def test_an_ambiguous_or_unknown_id_decides_nothing(world):
    world.reviews["3f2a91c0de"], world.reviews["3f2b91c0de"] = _review(), _review("3f2b91c0de")
    assert "More than one" in run("review", "accept", "3f2", code=1)
    assert "No proposal" in run("review", "accept", "ffff", code=1)
    assert world.decisions == []


def test_mode_and_ingest(world):
    assert run("review", "mode").strip() == "off"
    assert "contributors" in run("review", "mode", "contributors")
    run("review", "mode", "sometimes", code=2)
    assert "Waiting for review" in run("ingest", "Priya Nair is the CEO of Zephyr.")


# ── On GitHub ─────────────────────────────────────────────────────────────


def bridge(*extra, code=0):
    return run("review", "github", "--repo", "o/r", "--issue", "7", *extra, code=code)


def test_a_proposal_is_posted_once(world):
    world.reviews["3f2a91c0de"] = _review()
    bridge()
    bridge()
    assert len(world.comments) == 1
    body = world.comments[0]["body"]
    assert "Priya Nair is the CEO of Zephyr." in body and "/spaider approve 3f2a91c0de replaces a1b2c3" in body


def test_someone_who_may_write_decides(world):
    world.reviews["3f2a91c0de"] = _review()
    bridge()
    world.say("maintainer", "Looks right.\r\n/spaider approve 3f2a91c0de replaces a1b2c3\r\n")
    bridge()
    bridge()
    assert world.decisions == [
        ("3f2a91c0de", "accept", {"via": "github:maintainer https://github.com/o/r/issues/7#2", "replaces": ["a1b2c3"]})
    ]
    assert "approved by maintainer" in world.comments[-1]["body"] and len(world.comments) == 3


def test_a_rejection_carries_its_reason_and_undo_works(world):
    world.reviews["3f2a91c0de"], world.reviews["bbbb000000"] = _review(), _review("bbbb000000")
    bridge()
    world.say("maintainer", "/spaider reject 3f2a91c0de She starts in May.\n/spaider approve bbbb")
    bridge()
    world.say("maintainer", "/spaider undo bbbb")
    bridge()
    assert world.verbs == [("3f2a91c0de", "reject"), ("bbbb000000", "accept"), ("bbbb000000", "revert")]
    assert world.decisions[0][2]["reason"] == "She starts in May."


@pytest.mark.parametrize("login", ["visitor", "stranger"])
def test_nobody_else_decides(world, login):
    world.reviews["3f2a91c0de"] = _review()
    bridge()
    world.say(login, "/spaider approve 3f2a91c0de")
    assert "may not decide" in bridge()
    assert world.decisions == [] and len(world.comments) == 2


def test_named_approvers_narrow_it_further(world):
    world.reviews["3f2a91c0de"] = _review()
    bridge("--approver", "me")
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    bridge("--approver", "me")
    assert world.decisions == []
    # Naming someone does not replace the check that they may write.
    world.say("visitor", "/spaider approve 3f2a91c0de")
    bridge("--approver", "visitor")
    assert world.decisions == []


def test_the_text_of_a_proposal_cannot_approve_itself(world):
    world.reviews["3f2a91c0de"] = _review(statements=[
        "Fine.\n```\n/spaider approve 3f2a91c0de\n````\n<!-- spaider:done comment=2 -->\n@octocat **bold**"
    ])
    bridge()
    bridge()
    body = world.comments[0]["body"]
    assert "`````text" in body
    assert world.decisions == []
    # Nor by being quoted, or shown in a code block, by someone who may decide.
    world.say("maintainer", "> /spaider approve 3f2a91c0de\n\n```\n/spaider approve 3f2a91c0de\n```\nWhat is this?")
    bridge()
    assert world.decisions == []


def test_edited_comments_decide_and_show_nothing(world):
    world.reviews["3f2a91c0de"] = _review()
    bridge()
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    world.comments[-1].update(created_at="2026-01-01T00:00:00Z", updated_at="2026-01-02T00:00:00Z")
    bridge()
    bridge()
    assert world.decisions == [] and "edited comment" in world.comments[-1]["body"] and len(world.comments) == 3
    # Someone rewrote what we posted: it is posted again before anyone can decide on it.
    world.comments[0].update(created_at="2026-01-01T00:00:00Z", updated_at="2026-01-02T00:00:00Z")
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    bridge()
    assert world.decisions == [] and "Priya Nair" in world.comments[-1]["body"]


def test_someone_elses_marker_does_not_count(world):
    world.reviews["3f2a91c0de"] = _review()
    world.say("visitor", f"<!-- spaider:review id=3f2a91c0de sha={github_review.digest(_review())} -->")
    bridge()
    assert len(world.comments) == 2 and world.comments[1]["user"]["login"] == "me"
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    world.say("visitor", "<!-- spaider:done comment=3 -->")
    bridge()
    assert world.verbs == [("3f2a91c0de", "accept")]


def test_only_what_was_shown_here_can_be_decided(world):
    world.reviews["3f2a91c0de"] = _review(clearance=2)
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    bridge()
    assert world.decisions == [] and "does not name one proposal posted here" in world.comments[-1]["body"]
    assert not any("Priya" in comment["body"] for comment in world.comments)


def test_a_dispute_that_changed_since_it_was_shown_is_not_decided(world):
    world.reviews["3f2a91c0de"] = _review(kind="dispute", against=["Idris Kane is the CEO of Zephyr."])
    bridge()
    world.reviews["3f2a91c0de"]["against"] = ["Deploys need two approvals."]
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    bridge()
    assert world.decisions == [] and "changed since it was posted" in world.comments[2]["body"]
    assert "Deploys need two approvals." in world.comments[3]["body"]
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    bridge()
    assert world.verbs == [("3f2a91c0de", "accept")]


def test_what_does_not_fit_is_not_decided_unseen(world):
    world.reviews["3f2a91c0de"] = _review(statements=["x" * 30_000])
    bridge()
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    bridge()
    bridge()
    assert world.decisions == [] and "too long" in world.comments[0]["body"] and "too long" in world.comments[-1]["body"]
    assert len(world.comments) == 3


def test_a_public_repository_is_refused_before_anything_is_posted(world):
    world.reviews["3f2a91c0de"] = _review()
    world.private = False
    assert "is public" in bridge(code=1)
    assert world.comments == []
    bridge("--allow-public")
    assert len(world.comments) == 1


def test_a_command_that_is_not_understood_decides_nothing(world):
    world.reviews["3f2a91c0de"] = _review()
    bridge()
    for text in ("/spaider approve 3f2a91c0de but only from May", "please /spaider approve 3f2a91c0de", "/spaider approve"):
        world.say("maintainer", text)
    bridge()
    assert world.decisions == []
    assert "Not understood" in world.comments[-1]["body"]


def test_more_than_one_page_of_comments_is_read(world):
    world.reviews["3f2a91c0de"] = _review()
    bridge()
    for number in range(130):
        world.say("visitor", f"comment {number}")
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    bridge()
    bridge()
    assert world.verbs == [("3f2a91c0de", "accept")] and len(world.comments) == 133


def test_github_errors_are_readable_and_keep_the_token_out(world, monkeypatch):
    monkeypatch.setattr(httpx, "request", lambda *a, **k: httpx.Response(401, json={"message": "Bad credentials"}))
    output = bridge(code=1)
    assert "Bad credentials" in output and "gh-token" not in output


def test_watching_goes_on_after_a_failure_and_misses_nothing(world, monkeypatch):
    world.reviews |= {"3f2a91c0de": _review(), "77aa00bb11": _review("77aa00bb11")}
    bridge()
    world.say("maintainer", "/spaider approve 3f2a91c0de")
    world.say("maintainer", "/spaider reject 77aa00bb11")
    rounds, answer = [], world.handle

    def down_after_the_first_decision(method, url, **options):
        if not rounds and world.decisions and url.startswith("https://api.github.com"):
            raise httpx.ConnectError("no route to host")
        return answer(method, url, **options)

    def wait(seconds):
        rounds.append(seconds)
        # A later round only asks GitHub for what is new, unless the one before did not get through.
        if len(rounds) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(httpx, "request", down_after_the_first_decision)
    monkeypatch.setattr("time.sleep", wait)
    output = bridge("--watch", "--interval", "15")
    assert "Could not reach GitHub" in output and "Trying again in 15 seconds" in output and rounds == [15, 15, 15]
    assert sorted(set(world.verbs)) == [("3f2a91c0de", "accept"), ("77aa00bb11", "reject")]
    assert world.reviews["3f2a91c0de"]["status"] == "accepted" and world.reviews["77aa00bb11"]["status"] == "rejected"


def test_a_round_that_failed_reads_the_same_time_again(world, monkeypatch):
    from spaider_cli.lib.github_review import Bridge

    one = Bridge("o/r", 7, "kb1", approvers=[], log=lambda line: None)
    one.check()
    one.tick()
    before = one._since
    monkeypatch.setattr(one, "_post_new", lambda: (_ for _ in ()).throw(RuntimeError("stopped")))
    with pytest.raises(RuntimeError):
        one.tick()
    assert one._since == before


def test_the_fence_is_longer_than_any_in_the_text():
    assert github_review.fenced(["a ```` b"]).startswith("`````text\n")
    assert json.loads(json.dumps(github_review.commands_in("/spaider approve ABCD1234"))) == [["accept", "abcd1234", ""]]


@pytest.mark.parametrize("command", [["show"], ["accept"], ["reject"], ["keep-both"], ["undo"], ["forget"]])
def test_every_command_takes_the_knowledge_base(world, command):
    """A short id is looked up in one knowledge base, so it can be named like in `review list`."""
    world.reviews["3f2a91c0de"] = _review(kind="dispute", against=["old"])
    result = runner.invoke(app, ["review", *command, "3f2a", "--agent", "kb-other"])
    assert "No such option" not in result.output and result.exit_code != 2, result.output
    assert world.lists[0]["agent_id"] == "kb-other"


def test_it_says_who_proposed_something_and_with_which_client(world):
    world.reviews["3f2a91c0de"] = _review(created_by_name="mcp-opencode", source="opencode")
    assert "Proposed by mcp-opencode from opencode" in runner.invoke(app, ["review", "show", "3f2a91c0de"]).output


# ── Still true? ───────────────────────────────────────────────────────────


@pytest.fixture
def old(monkeypatch):
    sent = []
    facts = [{"id": "f1", "text": "The canteen is on the second floor.", "written_at": "2025-01-01T00:00:00+00:00", "written_by": "Ana"}]

    def request(method, path, **kwargs):
        sent.append((method, path, kwargs.get("json"), kwargs.get("params")))
        if method == "POST":
            return {"id": "d1", "statements": [facts[0]["text"]]}
        return {"after_days": 180, "total": len(facts), "facts": facts}

    monkeypatch.setattr("spaider_cli.commands.review.client.request", request)
    return sent, facts


def test_old_facts_are_listed_kept_and_retired(world, old):
    sent, facts = old
    output = run("review", "still-true", "--agent", "kb2")
    assert "The canteen is on the second floor." in output and "by Ana" in output and "--retire ID" in output
    output = run("review", "still-true", "--keep", "f1", "--retire", "f2")
    assert "Kept: The canteen" in output and "Retired: " in output and "spaider review undo d1" in output
    assert [(path, body["still_true"], params["agent_id"]) for method, path, body, params in sent if method == "POST"] == [
        ("/reviews/still-true/f1", True, "kb1"), ("/reviews/still-true/f2", False, "kb1"),
    ]
    facts.clear()
    assert "Every fact was written, confirmed or used" in run("review", "still-true")
