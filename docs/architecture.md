# Architecture


```
                          ┌─────────────────────────────────────────┐
                          │              Kong Gateway :8080          │
                          │   rate-limiting · CORS · routing         │
                          └────────────────┬────────────────────────┘
                                           │
                          ┌────────────────▼────────────────────────┐
                          │           FastAPI Backend :8000          │
                          │  /ingest  /query  /graph  /synthesize   │
                          │  /agents  /connectors  /swarm           │
                          └──┬───────────────┬──────────────┬───────┘
                             │               │              │
               ┌─────────────▼──┐   ┌────────▼──────┐  ┌───▼────────┐
               │  Kafka :9092   │   │  Neo4j :7687  │  │ Redis :6379│
               │  spaider.ingest│   │  Graph Store  │  │  Cache /   │
               │  .raw topic    │   │  + APOC + FTS │  │  Sessions  │
               └────────┬───────┘   └───────────────┘  └────────────┘
                        │
               ┌────────▼───────────────────┐   ┌─────────────────────────────┐
               │  backend-worker (x N)       │   │  PostgreSQL :5432           │
               │  SemanticCompressor (LLM)   │   │  Connector state +          │
               │  EntityResolver (embeddings)│   │  credentials (AES-256-GCM)  │
               │  ConnectorScheduler         │   └─────────────────────────────┘
               └─────────────────────────────┘   ┌─────────────────────────────┐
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

| | Synaptic Memory | Supersede updates | Hibernation |
|---|---|---|---|
| **Archive** (long-term) | off | Archive | off |
| **Working** (short-term) | on | Working | daily / hourly |

- **Synaptic Memory** raises the ranking of facts an agent uses and gave good feedback on, and lowers unused ones. In our [benchmark](benchmarks.md) it scored within noise of plain retrieval, so don't expect better answers from it yet.
- **Supersede updates** decides what happens on a contradiction. An *archive* agent keeps both "Idris was CEO" and "Priya is CEO", the full history. A *working* agent supersedes the stale fact, so retrieval returns only the current answer. The outdated sentence is retired everywhere it was stored: the fact, the raw episode, descriptions made from it, summaries and saved answers. In a longer text only that sentence is cut. History stays readable through `as_of`. A fact is replaced without a person only if the wording leaves no doubt and the author may edit the old fact (a `contributor` may edit what they wrote). Everything else waits as a [dispute](review.md#disputes), and what was replaced can be undone. Off by default.
- **Hibernation** consolidates the graph on a schedule (prune orphans, fuse duplicates), the way sleep consolidates memory.

Same facts in, different memory out: ask *"who is the CEO?"* and the archive agent answers *"Idris Kane and Priya Nair"* while the working agent answers *"Priya Nair."*

How often the language model misses an update, or suggests a wrong one, has not been measured on public data. Use [reviews](review.md) when that matters: a person then names what a statement replaces, and can undo it.
