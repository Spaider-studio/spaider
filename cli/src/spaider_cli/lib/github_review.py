"""Reviews on GitHub: post proposals to an issue, act on ``/spaider`` comments there.

All state lives in the issue. Every comment written here starts with a marker,
so a restart neither posts twice nor repeats a decision. Markers count only in
comments by our own account, and only at their very start, because a proposal's
text could contain one.

A decision is accepted only from someone who may write to the repository, and
only for a proposal that was shown on this issue with the text it still has.
Whoever may write to a repository may also edit other people's comments there,
so an edited comment decides nothing and shows nothing.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import httpx

from spaider_cli.lib import client

# GitHub refuses comments over 65,536 characters.
MAX_SHOWN = 20_000
# Stands for the digest of a proposal whose text was not posted.
_TOO_LONG = "0"
_SHOWN = re.compile(r"<!-- spaider:review id=([0-9a-f]+) sha=([0-9a-f]+) -->")
_DONE = re.compile(r"<!-- spaider:done comment=(\d+) -->")
_COMMAND = re.compile(
    r"^/spaider[ \t]+(approve|accept|reject|keep-both|undo)[ \t]+([0-9a-f]{4,32})\b[ \t]*(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
_CODE_BLOCK = re.compile(r"^(`{3,}|~{3,}).*?^\1", re.MULTILINE | re.DOTALL)
_VERBS = {"approve": "accept", "accept": "accept", "reject": "reject", "keep-both": "keep-both", "undo": "revert"}
_MAY_DECIDE = ("admin", "maintain", "write")


class BridgeError(Exception):
    pass


def token() -> str:
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    if shutil.which("gh"):
        found = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
        if found.returncode == 0 and found.stdout.strip():
            return found.stdout.strip()
    raise BridgeError("Set GITHUB_TOKEN, or log in with 'gh auth login'.")


def fenced(lines: list[str]) -> str:
    """A code block the text cannot break out of. Nothing in it is rendered, and nobody is notified."""
    text = "\n".join(lines)
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def digest(review: dict) -> str:
    shown = json.dumps([review["statements"], review.get("against") or []])
    return hashlib.sha256(shown.encode()).hexdigest()[:16]


def render(review: dict) -> Optional[str]:
    """The comment for a proposal, or ``None`` if it is too long to judge from a comment."""
    if sum(len(line) for line in review["statements"] + (review.get("against") or [])) > MAX_SHOWN:
        return None
    dispute = review["kind"] == "dispute"
    title = "Contradiction" if dispute else "New statement"
    name = (review.get("created_by_name") or review["created_by"]).replace("`", "")
    parts = [
        f"<!-- spaider:review id={review['id']} sha={digest(review)} -->",
        f"**{title} `{review['id']}`**, proposed by `{name}`",
        fenced(review["statements"]),
    ]
    if dispute:
        parts += ["contradicts", fenced(review["against"])]
    if review.get("rejected_before"):
        parts.append(f"The same text was rejected {review['rejected_before']} time(s) before.")
    if review.get("related"):
        parts += [
            "The memory now says:",
            fenced([f"{item['ref']}  {item['text']}" for item in review["related"]]),
        ]
    commands = [f"/spaider approve {review['id']}"]
    if dispute:
        commands += [f"/spaider reject {review['id']}", f"/spaider keep-both {review['id']}"]
    else:
        if review.get("related"):
            commands.append(f"/spaider approve {review['id']} replaces {review['related'][0]['ref']}")
        commands.append(f"/spaider reject {review['id']} <reason>")
    return "\n\n".join([*parts, "Answer with one of:", fenced(commands)])


def _edited(comment: dict) -> bool:
    return comment.get("updated_at") != comment.get("created_at")


def commands_in(body: str) -> list[tuple[str, str, str]]:
    text = _CODE_BLOCK.sub("", body.replace("\r\n", "\n"))
    return [(_VERBS[verb.lower()], proposal.lower(), rest.strip()) for verb, proposal, rest in _COMMAND.findall(text)]


class Bridge:
    def __init__(
        self,
        repo: str,
        issue: int,
        agent_id: str,
        *,
        approvers: list[str],
        max_clearance: int = 1,
        allow_public: bool = False,
        log: Callable[[str], None] = print,
    ) -> None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise BridgeError("--repo must look like owner/name.")
        self._repo = repo
        self._issue = issue
        self._agent_id = agent_id
        self._approvers = {login.lower().lstrip("@") for login in approvers}
        self._max_clearance = max_clearance
        self._allow_public = allow_public
        self._log = log
        self._base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {token()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        self._me = ""
        self._since: Optional[datetime] = None
        self._shown: dict[str, str] = {}
        self._done: set[int] = set()
        self._ignored: set[int] = set()

    # GitHub

    def _github(self, method: str, path: str, *, missing_ok: bool = False, **options):
        try:
            response = httpx.request(method, f"{self._base}{path}", headers=self._headers, timeout=30, **options)
        except httpx.HTTPError as exc:
            raise BridgeError(f"Could not reach GitHub: {exc}") from exc
        if missing_ok and response.status_code == 404:
            return None
        if response.status_code >= 400:
            try:
                message = response.json().get("message", "")
            except ValueError:
                message = ""
            raise BridgeError(f"GitHub answered {response.status_code} for {method} {path}. {message}".strip())
        return response.json()

    def check(self) -> None:
        """Refuse before anything is posted where it should not be."""
        repo = self._github("GET", f"/repos/{self._repo}")
        if not repo.get("private", False) and not self._allow_public:
            raise BridgeError(
                f"{self._repo} is public, so everyone could read the proposals. Use --allow-public if that is intended."
            )
        self._github("GET", f"/repos/{self._repo}/issues/{self._issue}")
        self._me = self._github("GET", "/user")["login"].lower()

    def _comments(self) -> list[dict]:
        params: dict = {"per_page": 100}
        if self._since is not None:
            # Overlap a little: clocks differ, and handled comments are known anyway.
            params["since"] = (self._since - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        started, found, page = datetime.now(timezone.utc), [], 1
        while True:
            batch = self._github(
                "GET", f"/repos/{self._repo}/issues/{self._issue}/comments", params={**params, "page": page}
            )
            found += batch
            if len(batch) < 100:
                self._since = started
                return found
            page += 1

    def _post(self, body: str) -> None:
        self._github("POST", f"/repos/{self._repo}/issues/{self._issue}/comments", json={"body": body})

    def _may_decide(self, login: str) -> bool:
        if self._approvers and login.lower() not in self._approvers:
            return False
        found = self._github("GET", f"/repos/{self._repo}/collaborators/{login}/permission", missing_ok=True)
        return bool(found) and found.get("permission") in _MAY_DECIDE

    # One round

    def tick(self) -> None:
        since = self._since
        try:
            self._round()
        except BaseException:
            # Some answers may not have been read. Look at all of this time again.
            self._since = since
            raise

    def _round(self) -> None:
        comments = self._comments()
        for comment in comments:
            if (comment.get("user") or {}).get("login", "").lower() != self._me:
                continue
            if match := _SHOWN.match(comment["body"] or ""):
                if _edited(comment):
                    self._shown.pop(match.group(1), None)
                else:
                    self._shown[match.group(1)] = match.group(2)
            if match := _DONE.match(comment["body"] or ""):
                self._done.add(int(match.group(1)))
        for comment in comments:
            self._answer(comment)
        self._post_new()

    def _post_new(self) -> None:
        params = {"agent_id": self._agent_id, "status": "open"}
        for item in reversed(client.call("GET", "/reviews", params=params)["reviews"]):
            if item["clearance"] > self._max_clearance or item["status"] != "open":
                continue
            if item["id"] in self._shown and item["kind"] != "dispute":
                continue
            review = client.call("GET", f"/reviews/{item['id']}")
            body = render(review)
            sha = digest(review) if body else _TOO_LONG
            if self._shown.get(item["id"]) == sha:
                continue
            self._post(body or (
                f"<!-- spaider:review id={item['id']} sha={sha} -->\n"
                f"`{item['id']}` is too long to show here. Decide on it with `spaider review show {item['id']}`."
            ))
            self._shown[item["id"]] = sha
            self._log(f"Posted {item['id']}")

    def _answer(self, comment: dict) -> None:
        identifier, login = comment["id"], (comment.get("user") or {}).get("login") or ""
        body = comment["body"] or ""
        if identifier in self._done or identifier in self._ignored or body.startswith("<!-- spaider:"):
            return
        commands = commands_in(body)
        if not commands:
            return
        if not self._may_decide(login):
            self._ignored.add(identifier)
            self._log(f"Ignored a command by {login}, who may not decide here")
            return
        if _edited(comment):
            answers = ["An edited comment decides nothing. Write a new one."]
        else:
            answers = [self._run(verb, proposal, rest, login, comment) for verb, proposal, rest in commands]
        self._post(f"<!-- spaider:done comment={identifier} -->\n" + "\n\n".join(answers))
        self._done.add(identifier)

    def _run(self, verb: str, prefix: str, rest: str, login: str, comment: dict) -> str:
        known = [item for item in self._shown if item.startswith(prefix)]
        if len(known) != 1:
            return f"`{prefix}` does not name one proposal posted here."
        proposal = known[0]
        body: dict = {"via": f"github:{login} {comment.get('html_url', '')}".strip()}
        try:
            review = client.call("GET", f"/reviews/{proposal}")
            if verb != "revert" and self._shown[proposal] != digest(review) and review["status"] == "open":
                too_long = self._shown[proposal] == _TOO_LONG
                reason = "too long to decide here" if too_long else "changed since it was posted"
                return f"`{proposal}` is {reason}. Nothing was decided."
            if verb == "accept" and rest:
                match = re.fullmatch(r"replaces[ \t]+([0-9a-f]{6}(?:[ \t,]+[0-9a-f]{6})*)", rest, re.IGNORECASE)
                if not match:
                    return f"Not understood. Write `/spaider approve {proposal}`, or add `replaces <code>`."
                body["replaces"] = re.split(r"[ \t,]+", match.group(1).lower())
            if verb == "reject":
                body["reason"] = rest[:1000] or None
            result = client.call("POST", f"/reviews/{proposal}/{verb}", json=body, timeout=900.0)
        except client.ApiError as exc:
            if exc.status == 0:
                raise
            self._log(f"{login}: {verb} {proposal} failed with {exc.status}")
            return f"`{proposal}`: {exc.detail}"
        self._log(f"{login}: {verb} {proposal}")
        return self._outcome(result, login)

    @staticmethod
    def _outcome(review: dict, login: str) -> str:
        label = {"accepted": "approved", "rejected": "rejected", "kept_both": "both kept", "reverted": "undone"}
        lines = [f"`{review['id']}`: {label.get(review['status'], 'undone, and open again')} by {login}."]
        result = review.get("result") or {}
        for key, title in (("replaced", "No longer current:"), ("restored", "Current again:")):
            if result.get(key):
                lines += [title, fenced(result[key])]
        if result.get("still_replaced"):
            lines.append("What it had replaced stays retired, because something newer took its place since.")
        if result.get("left_as_is"):
            lines.append(f"{len(result['left_as_is'])} field(s) were changed since and left alone.")
        return "\n\n".join(lines)
