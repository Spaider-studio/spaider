"""
Finish what 0.5 started when it replaced a fact.

0.5 marked the outdated relation but left other copies of the sentence in place:
the raw episode and the descriptions of entities can still be recalled. Where
the sentence was part of a longer text, it hid that whole text instead.

This lists every such replacement. Read the list first: the model that decided
was sometimes wrong, mostly about things that can have several values.

    docker exec spaider-backend-api python -m app.scripts.retire_superseded    # Lite: spaider-backend-lite
    ... --restore ID [ID ...]   this one is still true, make it current again
    ... --apply                 withhold the others everywhere, as 0.6 does

Applying twice changes nothing the second time, and ``spaider review undo``
takes back a single one afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from typing import Optional

from app.services.retirement import Statement, still_told
from app.services.review_service import record_replacement
from app.services.supersession import edge_text, retire

_PENDING = """
MATCH (a:SpaiderNode)-[r:RELATION]->(b:SpaiderNode)
WHERE r.superseded AND r.texts_retired IS NULL AND r.relation <> 'MENTIONS' AND r.agent_id IS NOT NULL
  AND ($kb IS NULL OR r.agent_id = $kb)
OPTIONAL MATCH (c:SpaiderNode)-[new:RELATION {id: r.superseded_by, agent_id: r.agent_id}]->(d:SpaiderNode)
RETURN r.id AS edge_id, r.agent_id AS kb, r.expired_at AS expired_at, r.superseded_by AS new_id,
       a.label AS subj, r.relation AS rel, b.label AS obj, coalesce(r.properties, '{}') AS props,
       coalesce(r.episode_ids, []) AS episode_ids, new.id IS NOT NULL AS known,
       c.label AS new_subj, new.relation AS new_rel, d.label AS new_obj, coalesce(new.properties, '{}') AS new_props,
       coalesce(new.recorded_at, new.created_at, r.expired_at, '') AS new_at,
       coalesce(new.episode_ids, []) AS new_episode_ids,
       reduce(top = 1, n IN [a, b] | CASE WHEN coalesce(n.clearance_level, 1) > top
                                          THEN n.clearance_level ELSE top END) AS clearance
ORDER BY kb, r.expired_at, r.id
"""

COUNT_PENDING = """
MATCH ()-[r:RELATION]->()
WHERE r.superseded AND r.texts_retired IS NULL AND r.relation <> 'MENTIONS' AND r.agent_id IS NOT NULL
RETURN count(r) AS n
"""

# 0.5 gave the relation and the texts it hid the same successor.
_CURRENT_AGAIN = """
MATCH ()-[r:RELATION {id: $edge_id, agent_id: $kb}]->()
SET r.valid_to = CASE WHEN r.valid_to = r.expired_at THEN null ELSE r.valid_to END
REMOVE r.superseded, r.superseded_by, r.expired_at
WITH count(r) AS found
MATCH (f:SpaiderNode {agent_id: $kb, type: 'FACT', superseded_by: $new_id})
WHERE f.superseded AND f.description CONTAINS $text
REMOVE f.superseded, f.superseded_by, f.superseded_at
"""


async def pending(driver, kb: Optional[str] = None) -> list[dict]:
    """The replacements made by 0.5, each with the number of texts that still tell the old fact."""
    async with driver.session() as session:
        rows = await (await session.run(_PENDING, kb=kb)).data()
    for row in rows:
        row["text"] = edge_text(row["props"], row["subj"], row["obj"], row["rel"])
        row["by"] = edge_text(row["new_props"], row["new_subj"], row["new_obj"], row["new_rel"]) if row["known"] else ""
        row["copies"] = await still_told(
            driver, row["kb"], Statement(row["edge_id"], row["text"], row["episode_ids"]),
            before=row["new_at"], keep_episodes=row["new_episode_ids"],
        )
    return rows


async def restore(driver, item: dict) -> None:
    async with driver.session() as session:
        await session.run(
            _CURRENT_AGAIN, edge_id=item["edge_id"], kb=item["kb"], new_id=item["new_id"], text=item["text"]
        )


async def apply(driver, item: dict) -> str:
    """Replace it again, by the rules of this version. Returns the id that undoes it."""
    new_id = item["new_id"] or ""
    decision = await record_replacement(driver, item["kb"], new_id, item["by"], [item], None, item["edge_id"])
    # Undoing has to find it the way it was before it was replaced.
    await restore(driver, item)
    await retire(driver, item["kb"], new_id, [item], None, decision=decision, at=item["expired_at"])
    return decision


async def run(driver, kb: Optional[str], *, restored: list[str], applying: bool) -> int:
    items = await pending(driver, kb)
    unknown = set(restored) - {item["edge_id"] for item in items}
    if unknown:
        print(f"Not in the list, so nothing was changed: {', '.join(sorted(unknown))}")
        return 1
    if not items:
        print("Nothing to do: no fact was replaced by 0.5, or all of them are settled.")
        return 0
    seen = None
    for item in items:
        if item["kb"] != seen:
            seen = item["kb"]
            print(f"\nKnowledge base {seen}")
        print(f"\n  {item['edge_id']}\n    was: {item['text']}\n    now: {item['by'] or '(deleted since)'}")
        if item["edge_id"] in restored:
            await restore(driver, item)
            print("    current again")
        elif applying:
            print(f"    withheld everywhere. Undo with: spaider review undo {await apply(driver, item)}")
        elif item["copies"]:
            print(f"    still told by {item['copies']} text(s)")
    if not applying and not restored:
        print(
            "\nNothing was changed. If one of these is still true, run this again with --restore and its id. "
            "Then run it with --apply."
        )
    return 0


async def _main(args) -> int:
    from app.core.kv import bump_cache_generation, kv_is_external
    from app.services.graph_service import GraphService

    # Neo4j comments on the syntax of every query, which would bury the list. The API leaves that out too.
    logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)
    graph = GraphService()
    await graph.initialize()
    try:
        touched = {item["kb"] for item in await pending(graph._driver, args.agent_id)}
        code = await run(graph._driver, args.agent_id, restored=args.restore, applying=args.apply)
        if args.apply or args.restore:
            for kb in touched:
                await bump_cache_generation(kb)
            if touched and not kv_is_external():
                print("\nRestart the API now: without Redis it keeps recent answers in its own memory.")
        return code
    finally:
        await graph.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent-id", help="Only this knowledge base. All of them by default.")
    parser.add_argument("--restore", nargs="+", default=[], metavar="ID")
    parser.add_argument("--apply", action="store_true")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
