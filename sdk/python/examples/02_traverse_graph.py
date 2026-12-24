"""Walk the graph from one node: everything that is connected to it.

    export SPAIDER_API_KEY=ss-...
    export SPAIDER_AGENT_ID=...        # the knowledge base, see `spaider agent list`
    python 02_traverse_graph.py
"""

import os

from spaider import Spaider

FACTS = (
    "Alice founded Acme Corp in 2018.",
    "Acme Corp acquired Beta LLC in 2022.",
    "Beta LLC is based in Berlin and was founded by Bob in 2015.",
    "Bob and Alice studied together at TU Munich.",
)


def main() -> None:
    base_url = os.environ.get("SPAIDER_BASE_URL", "http://localhost:8000")
    agent_id = os.environ["SPAIDER_AGENT_ID"]

    with Spaider(api_key=os.environ["SPAIDER_API_KEY"], agent_id=agent_id, base_url=base_url) as sp:
        for text in FACTS:
            sp.ingest(text, source="examples-02", wait=True)

        # Ask for her to learn the id of her node.
        nodes = sp.query("Who is Alice?", top_k=3).subgraph.nodes
        if not nodes:
            print("Nothing about Alice was found.")
            return
        start = next((node for node in nodes if "alice" in node.label.lower()), nodes[0])
        print(f"Start: {start.label} (id={start.id})")

        subgraph = sp.traverse(node_id=start.id, depth=3)

        labels = {node.id: node.label for node in subgraph.nodes}
        print(f"\n{len(subgraph.nodes)} nodes within three steps:")
        for node in subgraph.nodes:
            print(f"  - {node.type}: {node.label}")
        print(f"\n{len(subgraph.edges)} relations:")
        for edge in subgraph.edges:
            print(f"  - {labels.get(edge.source_id)} --[{edge.relation}]--> {labels.get(edge.target_id)}")


if __name__ == "__main__":
    main()
