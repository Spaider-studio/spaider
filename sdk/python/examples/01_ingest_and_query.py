"""Store a few facts and ask a question. Prints the answer and the nodes it rests on.

    export SPAIDER_API_KEY=ss-...
    export SPAIDER_AGENT_ID=...        # the knowledge base, see `spaider agent list`
    python 01_ingest_and_query.py
"""

import os

from spaider import Spaider

FACTS = (
    "Max Mustermann works at Google as a Software Engineer since 2023.",
    "Google was founded in 1998 by Larry Page and Sergey Brin.",
    "Google's headquarters is in Mountain View, California.",
)
QUESTION = "Where does Max work and when did he start?"


def main() -> None:
    base_url = os.environ.get("SPAIDER_BASE_URL", "http://localhost:8000")
    agent_id = os.environ["SPAIDER_AGENT_ID"]

    with Spaider(api_key=os.environ["SPAIDER_API_KEY"], agent_id=agent_id, base_url=base_url) as sp:
        for text in FACTS:
            # wait=True: go on when the text is stored, not when it is queued.
            result = sp.ingest(text, source="examples-01", wait=True)
            print(f"stored: {result.nodes_created} new nodes, {result.edges_created} new edges")

        answer = sp.query(QUESTION, top_k=5)

        print(f"\nQuestion:   {QUESTION}")
        print(f"Answer:     {answer.answer}")
        print(f"Confidence: {answer.confidence_score:.2f}")
        print("Rests on:")
        for node in answer.subgraph.nodes:
            print(f"  - {node.type}: {node.label}")


if __name__ == "__main__":
    main()
