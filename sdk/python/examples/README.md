# spaider-client examples

Runnable scripts demonstrating the SDK. Set the environment variables and run them.

## Setup

```bash
pip install spaider-client                  # or `pip install -e ..` from the repo
export SPAIDER_API_KEY=ss-your-key-here     # see the main README for how to issue one
export SPAIDER_AGENT_ID=your-knowledge-base # its id, see `spaider agent list`
export SPAIDER_BASE_URL=http://localhost:8000   # the default; change it for a server elsewhere
```

If you do not have a key yet, `spaider init` starts a server and creates your first knowledge base with a key.

## Scripts

| File | What it shows |
|---|---|
| [`01_ingest_and_query.py`](01_ingest_and_query.py) | The basic loop: ingest unstructured text, ask a natural-language question, read the answer + supporting subgraph |
| [`02_traverse_graph.py`](02_traverse_graph.py) | Pick a node, walk N hops from it; useful for "show me everything connected to X" |
| [`03_swarm_query.py`](03_swarm_query.py) | Ask two knowledge bases at once, and let one read the other with a grant |
| [`04_async_client.py`](04_async_client.py) | Many requests at once with `AsyncSpaider` |

