"""
How well does this model recognise that a statement is out of date, and how often does it ask for nothing?

Sends the pairs of ``replacing.yaml`` through a running SpAIder, the way an agent would, and
reports what became of the older statement: replaced, asked, or nothing. Then writes ordinary
notes into one knowledge base and counts the questions, and measures whether writing gets slower.

    SPAIDER_API_KEY=... python backend/tests/eval/run_replacing.py --api http://localhost:8000/api/v1

Needs an organization key, httpx and PyYAML. Every pair gets a knowledge base of its own, which is
deleted afterwards. With a paid model this costs about 450 small calls.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import sys
import time
import uuid
from pathlib import Path

import httpx
import yaml

CASES = Path(__file__).with_name("replacing.yaml")


class Memory:
    def __init__(self, client: httpx.AsyncClient, patience: float) -> None:
        self._client = client
        self._patience = patience

    async def call(self, method: str, path: str, **kwargs):
        response = await self._client.request(method, path, **kwargs)
        if response.is_error:
            raise SystemExit(f"{method} {path} answered {response.status_code}: {response.text[:300]}")
        return response.json() if response.content else None

    async def create(self, supersede: bool = True) -> str:
        body = {"name": f"replacing-{uuid.uuid4().hex[:10]}", "description": "Made by run_replacing.py, may be deleted"}
        kb = (await self.call("POST", "/agents", json=body))["agent"]["id"]
        await self.call("POST", f"/agents/{kb}/supersession", json={"supersede": supersede})
        return kb

    async def delete(self, kb: str) -> None:
        await self.call("DELETE", f"/agents/{kb}")

    async def tell(self, kb: str, text: str) -> float:
        started = time.perf_counter()
        await self.call("POST", "/ingest/sync", json={"agent_id": kb, "text": text})
        return time.perf_counter() - started

    async def decisions(self, kb: str, status: str) -> list[dict]:
        return (await self.call("GET", "/reviews", params={"agent_id": kb, "status": status}))["reviews"]


    async def settled(self, kb: str) -> tuple[list[dict], list[dict]]:
        """What was asked and what was replaced. The check runs after the statement was stored."""
        before, quiet_since = None, time.monotonic()
        while time.monotonic() - quiet_since < self._patience:
            now = await self.decisions(kb, "open"), await self.decisions(kb, "automatic")
            if [len(part) for part in now] != before:
                before, quiet_since = [len(part) for part in now], time.monotonic()
            await asyncio.sleep(0.3)
        return now


async def outcome(memory: Memory, old: str, new: str) -> str:
    kb = await memory.create()
    try:
        await memory.tell(kb, old)
        await memory.tell(kb, new)
        asked, replaced = await memory.settled(kb)
        return "replaced" if replaced else "asked" if asked else "nothing"
    finally:
        await memory.delete(kb)


async def pairs(memory: Memory, cases: list, slots: asyncio.Semaphore) -> list[tuple[str, str, str]]:
    async def one(old: str, new: str) -> tuple[str, str, str]:
        async with slots:
            return await outcome(memory, old, new), old, new

    return await asyncio.gather(*(one(*pair) for pair in cases))


async def notes(memory: Memory, texts: list[str], supersede: bool) -> tuple[list[float], list[dict], list[dict]]:
    """One after the other, because every note is compared with the ones before it."""
    kb = await memory.create(supersede)
    try:
        times = [await memory.tell(kb, text) for text in texts]
        return times, *await memory.settled(kb)
    finally:
        await memory.delete(kb)


def show(title: str, results: list[tuple[str, str, str]], bad: str) -> None:
    count = {kind: sum(result[0] == kind for result in results) for kind in ("replaced", "asked", "nothing")}
    print(f"\n{title}: " + ", ".join(f"{number} {kind}" for kind, number in count.items()) + f" of {len(results)}")
    for kind, old, new in results:
        if kind == bad:
            print(f"  {bad}: {old}  ->  {new}")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default=os.environ.get("SPAIDER_API_BASE", "http://localhost:8000/api/v1"))
    parser.add_argument("--only", choices=["updates", "different", "notes"])
    parser.add_argument("--parallel", type=int, default=6)
    parser.add_argument("--patience", type=float, default=10, help="Seconds without a new decision until it is over")
    args = parser.parse_args()
    key = os.environ.get("SPAIDER_API_KEY")
    if not key:
        raise SystemExit("Set SPAIDER_API_KEY to an organization key.")
    cases = yaml.safe_load(CASES.read_text())
    slots = asyncio.Semaphore(args.parallel)
    failed = False
    async with httpx.AsyncClient(
        base_url=args.api.rstrip("/"), headers={"Authorization": f"Bearer {key}"}, timeout=180
    ) as client:
        memory = Memory(client, args.patience)
        if args.only in (None, "updates"):
            results = await pairs(memory, cases["updates"] + cases["unsettled"] + cases["told"] + cases["reworded"], slots)
            show("Updates", results, "nothing")
            failed |= sum(result[0] != "nothing" for result in results) < 0.88 * len(results)
        if args.only in (None, "different"):
            results = await pairs(memory, cases["different"], slots)
            show("Not the same", results, "replaced")
            failed |= any(result[0] == "replaced" for result in results)
        if args.only in (None, "notes"):
            (times, asked, replaced), (plain, _, _) = await asyncio.gather(
                notes(memory, cases["notes"], True), notes(memory, cases["notes"], False)
            )
            print(f"\nOrdinary notes: {len(asked)} questions and {len(replaced)} replacements for {len(times)} notes")
            for item in (*asked, *replaced):
                print(f"  {item['status']}: {item['against']}  ->  {item['statements']}")
            print(
                f"Seconds per note, median: {statistics.median(times):.2f} with the check, "
                f"{statistics.median(plain):.2f} without"
            )
            failed |= bool(replaced)
    return int(failed)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
