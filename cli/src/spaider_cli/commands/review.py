"""``spaider review``: approve, reject and undo what others want the memory to believe."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

import typer
from rich.console import Console
from rich.markup import escape

from spaider_cli.lib import client, github_review

app = typer.Typer(no_args_is_help=True)
console = Console(highlight=False)
_AGENT = typer.Option(None, "--agent", "-a", help="Knowledge base id. Defaults to the logged-in one.")
_JSON = typer.Option(False, "--json", help="Print the raw answer.")
_ID = typer.Argument(..., metavar="ID", help="Proposal id. The first few characters are enough.")
# Approving runs the language model.
_TIMEOUT = 900.0
_FULL_ID = 10


class Mode(str, Enum):
    off = "off"
    contributors = "contributors"
    everyone = "everyone"


def _age(iso: Optional[str]) -> str:
    if not iso:
        return ""
    seconds = max((datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds(), 0)
    for size, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if seconds >= size:
            return f"{int(seconds // size)} {unit} ago"
    return "just now"


def _who(review: dict, field: str) -> str:
    return review.get(f"{field}_name") or review.get(field) or "unknown"


def _resolve(prefix: str, agent: Optional[str]) -> str:
    """The full id. Short ones are looked up in one knowledge base."""
    prefix = prefix.strip().lower()
    if len(prefix) >= _FULL_ID:
        return prefix
    params = {"agent_id": client.agent_or_exit(agent), "status": "all", "limit": 500}
    reviews = client.request("GET", "/reviews", params=params)["reviews"]
    matches = [item["id"] for item in reviews if item["id"].startswith(prefix)]
    if len(matches) != 1:
        console.print(f"[red]✗[/] {'No' if not matches else 'More than one'} proposal starts with {escape(prefix)}.")
        raise typer.Exit(code=1)
    return matches[0]


def _against(dispute: dict) -> str:
    return "replaced" if dispute["status"] in ("automatic", "accepted") else "contradicts"


def _bullets(lines: list[str], style: str = "") -> None:
    for line in lines:
        body = escape(line).replace("\n", "\n    ")
        console.print(f"  [{style}]- {body}[/]" if style else f"  - {body}")


@app.command("list")
def list_reviews(
    agent: Optional[str] = _AGENT,
    status: str = typer.Option(
        "open", "--status",
        help="open, automatic (replaced without asking), accepted, rejected, reverted, kept_both, outdated or all.",
    ),
    raw: bool = _JSON,
) -> None:
    """Show what is waiting for a decision."""
    params = {"agent_id": client.agent_or_exit(agent), "status": status}
    reviews = client.request("GET", "/reviews", params=params)["reviews"]
    if raw:
        console.print_json(json.dumps(reviews))
        return
    if not reviews:
        console.print("[dim]Nothing is waiting.[/]" if status == "open" else "[dim]None.[/]")
        return
    for item in reviews:
        state = "" if status == "open" else f" [cyan]{item['status'].replace('_', ' ')}[/]"
        console.print(
            f"[bold]{item['id']}[/]{state}  [dim]{escape(_who(item, 'created_by'))}, {_age(item['created_at'])}[/]"
        )
        if item["erased"]:
            console.print("  [dim](text deleted)[/]")
        _bullets(item["statements"])
        if item["kind"] == "dispute":
            console.print(f"  [yellow]{_against(item)}[/]")
            _bullets(item["against"])
        more = item["statement_count"] - len(item["statements"])
        if item["truncated"]:
            rest = f"and {more} more, " if more else ""
            console.print(f"  [dim]{rest}shortened: spaider review show {item['id']}[/]")
    if status == "open":
        console.print("\n[dim]Next: spaider review show ID, then accept or reject.[/]")
    if status == "automatic":
        console.print("\n[dim]Wrong? spaider review undo ID[/]")


@app.command("still-true")
def still_true(
    keep: Optional[list[str]] = typer.Option(None, "--keep", metavar="ID", help="This one still holds."),
    retire: Optional[list[str]] = typer.Option(None, "--retire", metavar="ID", help="This one does not hold any more."),
    limit: int = typer.Option(20, "--limit", "-n"),
    agent: Optional[str] = _AGENT,
    raw: bool = _JSON,
) -> None:
    """List facts nobody used for a long time, and keep or retire them. Both can be undone."""
    params = {"agent_id": client.agent_or_exit(agent)}
    for fact, holds in [*((item, True) for item in keep or []), *((item, False) for item in retire or [])]:
        body = {"still_true": holds, "via": "cli"}
        decision = client.request("POST", f"/reviews/still-true/{fact}", params=params, json=body)
        console.print(f"[green]✓[/] {'Kept' if holds else 'Retired'}: {escape(decision['statements'][0])}")
        console.print(f"[dim]  Wrong? spaider review undo {decision['id']}[/]")
    if keep or retire:
        return
    found = client.request("GET", "/reviews/still-true", params={**params, "limit": limit})
    if raw:
        console.print_json(json.dumps(found))
        return
    if not found["after_days"]:
        console.print("[dim]Switched off for this knowledge base.[/]")
        return
    if not found["facts"]:
        console.print(f"[dim]Every fact was written, confirmed or used in the last {found['after_days']} days.[/]")
        return
    console.print(f"Not used for {found['after_days']} days or longer ({found['total']}):\n")
    for fact in found["facts"]:
        by = f" by {escape(fact['written_by'])}" if fact.get("written_by") else ""
        console.print(f"  [cyan]{fact['id']}[/]\n    {escape(fact['text'])}")
        console.print(f"    [dim]{_age(fact['written_at'])}{by}[/]")
    console.print("\n[dim]spaider review still-true --keep ID     or --retire ID[/]")


@app.command("show")
def show(proposal: str = _ID, agent: Optional[str] = _AGENT, raw: bool = _JSON) -> None:
    """Show one proposal in full, and what the memory says about it now."""
    item = client.request("GET", f"/reviews/{_resolve(proposal, agent)}")
    if raw:
        console.print_json(json.dumps(item))
        return
    console.print(f"[bold]{item['id']}[/]  [cyan]{item['status'].replace('_', ' ')}[/]")
    source = f" from {escape(item['source'])}" if item["source"] else ""
    console.print(f"Proposed by {escape(_who(item, 'created_by'))}{source}, {_age(item['created_at'])}")
    console.print("\nNew:")
    _bullets(item["statements"], "green")
    if item["kind"] == "dispute":
        console.print(f"\n{_against(item).capitalize()}:")
        _bullets(item["against"], "red")
    if item.get("rejected_before"):
        console.print(f"\n[yellow]The same text was rejected {item['rejected_before']} time(s) before.[/]")
    if item.get("related"):
        console.print("\nThe memory now says (similar wording, best match first):")
        for related in item["related"]:
            same = " [dim](the same statement)[/]" if related["same"] else ""
            same = " [yellow](contradicts it)[/]" if related.get("conflicts") else same
            console.print(f"  [cyan]{related['ref']}[/]  {escape(related['text'])}{same}")
    if item["error"]:
        console.print(f"\n[yellow]The last attempt to approve this failed: {escape(item['error'])}[/]")
    if item["decided_by"]:
        via = f" via {escape(item['via'])}" if item["via"] else ""
        reason = f": {escape(item['reason'])}" if item["reason"] else ""
        console.print(f"\nDecided by {escape(_who(item, 'decided_by'))}{via}, {_age(item['decided_at'])}{reason}")
    if item["status"] == "automatic":
        console.print(f"\nReplaced automatically, {_age(item['decided_at'])}.")
        console.print(f"\n[dim]spaider review undo {item['id']}     bring the old one back[/]")
    if item["status"] != "open":
        return
    identifier = item["id"]
    if item["kind"] == "dispute":
        choices = [
            f"spaider review accept {identifier}     the new one is right",
            f"spaider review reject {identifier}     the old one is right",
            f"spaider review keep-both {identifier}  both are",
        ]
    else:
        choices = [f"spaider review accept {identifier}"]
        if item.get("related"):
            choices.append(f"spaider review accept {identifier} --replaces {item['related'][0]['ref']}")
        choices.append(f'spaider review reject {identifier} --reason "…"')
    console.print()
    for choice in choices:
        console.print(f"[dim]{escape(choice)}[/]")


def _report(item: dict) -> None:
    result = item.get("result") or {}
    label = {
        "accepted": "Approved", "rejected": "Rejected", "kept_both": "Both kept", "reverted": "Undone",
        "open": "Undone, and open again",
    }.get(item["status"], item["status"])
    console.print(f"[green]✓[/] {label}.")
    if result.get("replaced"):
        console.print("No longer current:")
        _bullets(result["replaced"])
    for dispute in result.get("disputes") or []:
        console.print(f"[yellow]It may contradict something else. Decide with: spaider review show {dispute}[/]")
    if result.get("restored"):
        console.print("Current again:")
        _bullets(result["restored"])
    if result.get("still_replaced"):
        console.print("[yellow]What it had replaced stays retired, because something newer took its place since.[/]")
    if result.get("left_as_is"):
        console.print("[yellow]Changed by someone else since, and left alone:[/]")
        _bullets(result["left_as_is"])


def _decide(proposal: str, agent: Optional[str], verb: str, **body) -> None:
    _report(client.request("POST", f"/reviews/{_resolve(proposal, agent)}/{verb}", json=body, timeout=_TIMEOUT))


@app.command("accept")
def accept(
    proposal: str = _ID,
    replaces: Optional[list[str]] = typer.Option(
        None, "--replaces", "-r",
        help="A statement that is no longer true with this one: its code from 'show', or the sentence. Repeatable.",
    ),
    agent: Optional[str] = _AGENT,
) -> None:
    """Let the memory believe it."""
    _decide(proposal, agent, "accept", replaces=replaces or [], via="cli")


@app.command("reject")
def reject(
    proposal: str = _ID,
    reason: Optional[str] = typer.Option(None, "--reason", help="Shown to whoever proposed it."),
    agent: Optional[str] = _AGENT,
) -> None:
    """Keep it out. In a dispute, the old statement stays."""
    _decide(proposal, agent, "reject", reason=reason, via="cli")


@app.command("keep-both")
def keep_both(proposal: str = _ID, agent: Optional[str] = _AGENT) -> None:
    """Close a dispute: the two statements do not contradict each other."""
    _decide(proposal, agent, "keep-both", via="cli")


@app.command("undo")
def undo(proposal: str = _ID, agent: Optional[str] = _AGENT) -> None:
    """Take a decision back, or an automatic replacement, with everything it changed."""
    _decide(proposal, agent, "revert", via="cli")


@app.command("forget")
def forget(proposal: str = _ID, agent: Optional[str] = _AGENT) -> None:
    """Delete the text of a decided proposal. The decision stays on record."""
    client.request("DELETE", f"/reviews/{_resolve(proposal, agent)}/text")
    console.print("[green]✓[/] Text deleted.")


@app.command("mode")
def mode(
    value: Optional[Mode] = typer.Argument(None, help="Leave out to see the current one."),
    agent: Optional[str] = _AGENT,
) -> None:
    """Choose whose statements need approval: nobody's, contributors', or everyone's."""
    params = {"agent_id": client.agent_or_exit(agent)}
    if value is None:
        console.print(client.request("GET", "/reviews/mode", params=params)["mode"])
        return
    now = client.request("PUT", "/reviews/mode", params=params, json={"mode": value.value})
    meaning = {
        Mode.off: "Everyone who may write, writes.",
        Mode.contributors: "Contributors propose. People with edit rights decide, and still write directly.",
        Mode.everyone: "Every new statement waits for a second person.",
    }[value]
    console.print(f"[green]✓[/] {value.value}: {meaning}")
    if now.get("supersede") and value is not Mode.off:
        console.print("New statements are compared with older ones. What the wording leaves open, you are asked.")


@app.command("github")
def github(
    repo: str = typer.Option(..., "--repo", help="owner/name"),
    issue: int = typer.Option(..., "--issue", help="Number of the issue or pull request to use."),
    agent: Optional[str] = _AGENT,
    approver: Optional[list[str]] = typer.Option(
        None, "--approver", help="GitHub login that may decide. Default: everyone with write access. Repeatable."
    ),
    max_clearance: int = typer.Option(1, "--max-clearance", min=1, max=5, help="Post nothing above this level."),
    allow_public: bool = typer.Option(False, "--allow-public", help="Also post to a public repository."),
    watch: bool = typer.Option(False, "--watch", help="Keep checking until stopped."),
    interval: int = typer.Option(60, "--interval", min=15, help="Seconds between checks."),
) -> None:
    """Post open proposals to a GitHub issue, and act on the answers there.

    Decisions are made with your SpAIder key, on the word of whoever may write to
    the repository. The connection is outbound only, so this works for a SpAIder
    that runs on your machine. Needs GITHUB_TOKEN, or a logged-in gh.
    """
    try:
        bridge = github_review.Bridge(
            repo, issue, client.agent_or_exit(agent), approvers=approver or [], max_clearance=max_clearance,
            allow_public=allow_public, log=lambda line: console.print(escape(line)),
        )
        bridge.check()
        while True:
            try:
                bridge.tick()
            except (github_review.BridgeError, client.ApiError) as exc:
                if not watch:
                    raise
                # GitHub or SpAIder is away for a moment. Nothing is lost: all state is in the issue.
                console.print(f"[yellow]•[/] {escape(str(exc))} Trying again in {interval} seconds.")
            if not watch:
                return
            time.sleep(interval)
    except (github_review.BridgeError, client.ApiError) as exc:
        console.print(f"[red]✗[/] {escape(str(exc))}")
        raise typer.Exit(code=1)
    except KeyboardInterrupt:
        console.print("[dim]Stopped.[/]")
