"""Many requests at once from a single event loop.

    export SPAIDER_API_KEY=ss-...
    export SPAIDER_AGENT_ID=...        # the knowledge base, see `spaider agent list`
    python 04_async_client.py
"""

import asyncio
import os

from spaider import AsyncSpaider

FACTS = (
    "Marie Curie discovered radium in 1898.",
    "Marie Curie was the first person to win two Nobel Prizes.",
    "Marie Curie founded the Radium Institute in Paris in 1909.",
)
QUESTIONS = ("Who discovered radium?", "Who won two Nobel Prizes?", "What did Marie Curie found?")


async def main() -> None:
    base_url = os.environ.get("SPAIDER_BASE_URL", "http://localhost:8000")
    agent_id = os.environ["SPAIDER_AGENT_ID"]

    async with AsyncSpaider(api_key=os.environ["SPAIDER_API_KEY"], agent_id=agent_id, base_url=base_url) as sp:
        results = await asyncio.gather(*(sp.ingest(fact, source="examples-04", wait=True) for fact in FACTS))
        print(f"Stored {len(FACTS)} texts: {sum(result.nodes_created for result in results)} new nodes")

        answers = await asyncio.gather(*(sp.query(question, top_k=3) for question in QUESTIONS))
        for question, answer in zip(QUESTIONS, answers):
            print(f"\nQ: {question}\nA: {answer.answer}")


if __name__ == "__main__":
    asyncio.run(main())
