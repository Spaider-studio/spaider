# Architecture

How the parts of SpAIder fit together: the API, the database that holds the knowledge, the services of the full profile, and the settings that decide what a knowledge base keeps and what it finds.

```
                          ┌─────────────────────────────────────────┐
                          │            Kong Gateway :8080           │
                          │      rate-limiting · CORS · routing     │
                          └────────────────┬────────────────────────┘
                                           │
                          ┌────────────────▼────────────────────────┐
                          │          FastAPI Backend :8000          │
                          │  /ingest  /query  /graph  /synthesize   │
                          │  /agents  /connectors  /swarm           │
                          └──┬───────────────┬──────────────┬───────┘
                             │               │              │
               ┌─────────────▼──┐   ┌────────▼──────┐  ┌────▼─────────┐
               │  Kafka :9092   │   │  Neo4j :7687  │  │  Redis :6379 │
               │  spaider.ingest│   │  Graph Store  │  │  Cache /     │
               │  .raw topic    │   │  + APOC + FTS │  │  Sessions    │
               └────────┬───────┘   └───────────────┘  └──────────────┘
                        │
               ┌────────▼────────────────────┐  ┌─────────────────────────────┐
               │  backend-worker (x N)       │  │  PostgreSQL :5432           │
               │  SemanticCompressor (LLM)   │  │  Connector state +          │
               │  EntityResolver (embeddings)│  │  credentials (AES-256-GCM)  │
               │  ConnectorScheduler         │  └─────────────────────────────┘
               └─────────────────────────────┘  ┌─────────────────────────────┐
                                                │  Next.js Frontend :3000     │
                                                │  3D Force Graph (WebGL)     │
                                                └─────────────────────────────┘
```

ClickHouse (:8123) stores analytics and audit logs. See [docs/operations.md](operations.md) for the full service table and scaling.

The full profile is shown above. The Lite profile, and SpAIder without Docker, run only Neo4j and the API.

## Memory settings

Each knowledge base decides for itself how much it keeps, with three independent switches on its card in the Studio.

<p align="center">
  <img src="images/memory-tiers.svg" alt="Two-tier memory per agent: an archive agent keeps the full history while a working agent supersedes stale facts" width="92%">
</p>

| | Learn from use | When a fact changes | Tidying up |
|---|---|---|---|
| **Archive** (long-term) | off | Keep both | off |
| **Working** (short-term) | on | Replace | daily / hourly |

- **Learn from use** (`memory_mode` in the API) raises the ranking of facts an agent uses and gave good feedback on, and lowers unused ones. In our [benchmark](benchmarks.md) it scored within noise of plain retrieval, so don't expect better answers from it yet.
- **When a fact changes** (`supersede` in the API) decides what happens on a contradiction: **Keep both** or **Replace**. It is **Replace** while [reviews](review.md) are on, unless you set it. An *archive* agent keeps both "Idris was CEO" and "Priya is CEO", the full history. A *working* agent looks for the stale fact and supersedes it, so retrieval returns only the current answer. The outdated sentence is retired everywhere it was stored: the fact, the raw episode, descriptions made from it, summaries and saved answers. In a longer text only that sentence is cut. History stays readable through `as_of`. A fact is replaced without a person only if the wording leaves no doubt and the author may edit the old fact (a `contributor` may edit what they wrote). Everything else waits as a [dispute](review.md#disputes), and what was replaced can be undone. Without reviews it is **Keep both** by default.
- **Tidying up** joins duplicates and removes loose ends on a schedule, the way sleep consolidates memory.

Same facts in, different memory out: ask *"who is the CEO?"* and the archive agent answers *"Idris Kane and Priya Nair"* while the working agent answers *"Priya Nair."*

How often the language model misses an update, or suggests a wrong one, depends on the model. [`run_replacing.py`](../backend/tests/eval/run_replacing.py) measures it with yours. Use [reviews](review.md) when it matters: a person then names what a statement replaces, and can undo it.

## Finding something

`recall` searches the statements themselves, without a language model. It holds each one against the question and leaves out what covers too little of it (`RECALL_MIN_RELEVANCE`, 0.3). If nothing is left, the answer is that nothing stored fits. An agent that uses `spaider.recall` then sees up to three statements with a cosine of at least 0.25, marked as possibly about something else. Where the words fit poorly, it also compares the meaning, which takes one request to the embedding model (`RECALL_MIN_SIMILARITY`, a cosine of 0.4, chosen for `text-embedding-3-small`), and what is closest comes first: "When does Atlas ship?" shares a word with everything about Atlas. `"meaning": false` switches that off.

Two things come on top, because a single statement found by its likeness is often not enough:

- **Exact names.** A number (`#2914`), a name with an underscore, or a name in backticks or quotes brings the statements that hold it, whatever `RECALL_MIN_RELEVANCE` says, as long as no more than 40 hold it. A word that nobody marked counts the same way if at most three statements hold it and they are at most one in fifty; it only adds to an answer and never makes one. Such hits say so in `exact`, come first, and take at most two thirds of `limit`.
- **Neighbours.** The best three hits come with `next_to`: the statement written right before and right after. That means the same knowledge base, source, session and author, at most ten minutes apart, in the order of writing and, within one batch, the order of the batch. Where nothing tells the order, there are none. They are read through the same filter as the search itself (clearance, review, replaced and deleted statements, time and kind), and a neighbour whose fact is replaced or restricted is left out. A hit through a grant gets none.

`query` asks a language model for an answer, but only if something stored is about the question. It tells apart whether the facts are right and about it (`confidence_score`) and whether something is missing (`complete`).

Questions that agents asked, and the answers they got, are kept, so that SpAIder can learn which facts helped, but they are not handed out as knowledge.
