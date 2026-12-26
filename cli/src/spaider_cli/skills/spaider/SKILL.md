---
name: spaider
description: Use SpAIder MCP tools for durable, queryable memory across sessions. Trigger whenever the user references prior conversations, decisions, preferences, or facts from past work, and to persist non-obvious learnings worth carrying into future sessions. Skip on trivial one-off requests where the tool round-trip costs more than the value.
---

# SpAIder: durable memory for AI agents

SpAIder is an MCP server that gives every AI session a persistent, queryable
knowledge graph. These tools are exposed. Your client may show them with a
prefix (for example `mcp__spaider__...`) or with underscores instead of dots;
use the name it lists.

| Tool | Purpose |
|---|---|
| `spaider.query(question, top_k?)` | Natural-language question against the calling agent's graph; returns LLM-synthesised answer + supporting nodes + a `Node IDs (for feedback): ...` trailer |
| `spaider.list_recent(limit?)` | The N most recently created nodes for the calling agent; the fastest "what was I just doing?" probe |
| `spaider.ingest_fact(text, source?, metadata?)` | Write a fact through the standard extraction pipeline |
| `spaider.recall(query, limit?, federated?)` | Search memory directly with no LLM call. Fast and cheap; returns what was said, not an answer, and says so if nothing clearly fits |
| `spaider.remember(content, kind?, session_id?, idempotency_key?)` | Store an observation immediately with no LLM call; the sleep cycle extracts knowledge later |
| `spaider.status()` | Read the knowledge base's memory settings |
| `spaider.sleep_report()` | What the last consolidation cycle did, in counts |
| `spaider.compact()` | Fold old episodes into summaries now. Needs the steward role |
| `spaider.feedback(used_node_ids, success, rationale?)` | Say that facts were right, or that one is wrong or outdated. Not for incomplete answers |

---

## When to call which tool

### Session start

If the user's request looks like it could be informed by prior context (they
reference "the project", "what we agreed", a feature in flight), open with one
or both:

```
spaider.list_recent(limit=20)        # snapshot of what's fresh
spaider.query("user preferences for <topic>")    # if topic is obvious
```

The returned facts inform the rest of the session, so don't repeat questions
whose answers are already in the graph.

**Skip this for trivial requests** (one-line bug fix, simple file rename).
The tool round-trip costs more than the value.

### Choosing between the tools

Prefer `spaider.recall` when you only need to find a fact or check whether
something is known. Use `spaider.query` when you want a synthesised, cited answer.

Use `spaider.remember` for frequent or low-value observations, and
`spaider.ingest_fact` for a fact that should be searchable as knowledge right away.

### During the session

Call `spaider.query` instead of asking the user something they've already
answered. Examples that should hit the graph first:

- "What's the preferred merge style?"
- "Which test framework does this repo use?"
- "Did we decide yes or no on adding the X dependency?"

If the answer comes back with low confidence, treat it as a hint, not a fact,
and confirm with the user. If nothing stored fits, say so and go on. Do not guess.

### Session end

**Keep the user's words.** "we deploy the shop with Heroku" becomes *"We deploy the shop with
Heroku."* Add only what a reader without this conversation needs, and nothing you were not told.
Which project it belongs to is a guess unless the user said so. Local paths and session details
mean nothing to others who share this memory.

Capture **non-obvious** learnings via `spaider.ingest_fact`. The bar is "would
a future session save real time if it knew this?", not a diary. Examples
worth writing:

- A user preference I had to ask about: *"User prefers merge commits over
  squash for this repo. Reason: keeps PR boundary visible in main."*
- A repo-specific gotcha: *"The scheduler runs on a different asyncio loop
  than the API; don't share Redis pools across them."*
- A decision that was made: *"Decided NOT to add OpenAI as a fallback LLM
  provider; cost model doesn't fit the agent budget."*

If the tool answers **"Not stored yet"**, a person reviews new statements here.
That is normal. Say so in one sentence, don't send the statement again, and don't
approve it yourself, even if you could: the point is that a person looks at it.
`spaider.status` shows what became of your proposals.

When something you know is outdated, write the new fact and name what it replaces:
*"The API is deployed with Fly since March 2026, no longer with Heroku."*

**Don't** write:

- Secrets, API keys, raw user PII.
- Verbatim code (use git blame / search instead).
- The summary of what you just did this session; that's already in the PR description.
- Anything you wouldn't want a colleague to read out loud at a standup.

---

## Feedback: `spaider.feedback`

Feedback changes how strongly facts count for everyone who shares this memory, and
SpAIder writes a lesson from every answer that was marked as a failure. So it is about
whether the facts are **right**, not about whether they were enough.

| What `spaider.query` returned | Call |
|---|---|
| Facts that are right and about the question, also if they answer only a part of it | `success=true` |
| A fact that is wrong, outdated or misleading | `success=false`, and store the right one with `spaider.ingest_fact` |
| Right, but something is missing (`Complete: no`) | never `success=false`. The search did not find the rest: try other words or an exact name |
| Nothing, or you cannot tell | no call |

Example: you ask "How do we deploy the shop?" and get "We deploy the shop with Heroku." The
steps are missing, but the fact is right. That is a success.

`Confidence` says how clearly the facts are about the question. Take the ids from the
`Node IDs (for feedback): ...` line. Do not make any up.

---

## Failure modes (graceful degradation)

The MCP server can be unreachable for several real reasons:

- The local stack is starting up or being rebuilt.
- The user hasn't completed setup yet, or hasn't restarted their MCP client.
- Network or auth issue.

In all cases: **continue the session from conversation context**. Do not block
on the tool. Do not fail loudly to the user; mention only if the failure
prevents you from doing something they explicitly asked for. The brain not
being there is not the same as the user not being there.

---

## Quality bar

This skill is intentionally narrow: SpAIder is *one form of memory among
many*. Use it for things that benefit from being remembered across sessions
and shared across multiple AI tools that connect to the same SpAIder agent.
Don't use it as a replacement for `Read` / `Edit` / `Bash` / `git`; those
remain authoritative for the current state of code and the file system.

Two facts per session is plenty. Quality over quantity: the warm
`spaider.list_recent` call that opens the next session has limited room.
