# Reviewing what the memory believes

Agents write quickly and are sometimes wrong. With reviews switched on, a new statement waits until a person approves it. Until then no answer, search, graph view or export contains it.

## Switch it on

```bash
spaider review mode contributors
```

| Mode | Who has to wait |
|---|---|
| `off` | Nobody. This is the default. |
| `contributors` | Writers without edit rights. Every client connected with `spaider mcp install` is one. |
| `everyone` | Every writer, including editors and admins. |

`spaider init --review contributors` sets it during setup. The mode belongs to one knowledge base, and changing it needs the steward role. It covers new statements from every source: MCP, REST, SDKs, file upload, batch, connectors and the queue.

Stewards can also change it in the Studio, on the **Reviews** page.

## Decide

In the Studio, **Reviews** lists what is waiting, what was decided, and what was replaced without asking. The number in the menu counts what waits for you in all your knowledge bases. Open an entry to read it in full, next to what the memory says now, then accept or reject it. Those without edit rights see their own proposals there, with the reason if one was rejected.

The same works in the terminal:

```bash
spaider review list                       # what is waiting
spaider review show 3f2a                  # one proposal, and what the memory says about it now
spaider review accept 3f2a
spaider review reject 3f2a --reason "We never did this."
spaider review undo 3f2a                  # take an approval back, with everything it changed
```

The first characters of an id are enough.

**When the new statement replaces an old one,** name the old one. It is then withheld everywhere, and stays readable for questions about the past.

```bash
spaider review accept 3f2a --replaces "We deploy with Heroku."
```

`show` lists related statements with a short code that works in place of the sentence.

**Undo** restores what the approval retired and removes what it added. Something another statement has confirmed since then stays.

**Forget** deletes the text of a decided proposal and keeps the decision: `spaider review forget 3f2a`.

## Disputes

If **Supersede updates** is on for the knowledge base (off by default; a switch in the Studio, or `POST /api/v1/agents/{agent_id}/supersession`), a language model compares new facts with old ones and suggests what is outdated. An old fact is replaced without asking only when all of this holds:

- The author of the new fact may change the old one.
- The wording leaves no doubt: the new sentence says that something changed ("now", "no longer", "moved to", "replaces"), or both state the same single-valued attribute of the same thing: its CEO (or another chief officer), headquarters, owner, status, version or deadline.
- Both can't be true at once. "2.1 in staging" does not replace "2.0 in production", and neither does a former CEO, a regional headquarters, or "moved to Rome in 2010".
- The value can be one: a full name for a chief officer, one word or a usual phrase such as "on hold" for a status. "The CEO is Danish" and "the status is updated weekly" say something else.
- The new sentence is said as a fact, without "if", "maybe" or "plans to". What counts is the sentence you wrote, not how the model quoted it or how many relations it made of it.
- The new sentence does not sound like an addition ("also", "supports", "uses", "has an office in", "is a member of").

Otherwise both facts stay and a dispute appears in `spaider review list`. `accept` lets the new one win, `reject` keeps the old one, `keep-both` says they do not contradict each other.

What was replaced without asking is kept, and can be taken back:

```bash
spaider review list --status automatic
spaider review undo 3f2a
```

The wording rules know English and German. In other languages, almost every replacement becomes a dispute.

**What the model still misses.** The rules catch replacements the model was wrong to suggest. They can't help with an update it does not suggest, or never gets to see: then both facts stay current.

- Two facts are compared only if they are about the same thing. For the attributes above, SpAIder reads that from the sentence, as in "the owner of the billing service is …". In all other sentences the model has to recognise the thing, and small ones often do so only for proper names.
- "Our website" or "this service" can be anything, so it is not read from the sentence. Use the name.
- Of a text with several sentences, only those are compared in which the model found a relation between two things. One statement per write works best.
- "Tom Beck replaced Ana Roth as CEO of Zephyr" is understood, and replaces a fact that names Ana Roth. Any other change told as an event, such as "Dana joined Borealis", is often not taken for an update. "Dana now works at Borealis" is clearer.
- At most ten older facts are compared with a new one, those worded most alike first.

To be certain, name the old fact yourself with `--replaces`.

## Who may decide

- Stewards and organization admins, and editors who are people. A service account with the editor role can't decide, so an agent's key is not enough.
- Nobody decides their own proposal, except organization admins. Someone working alone would otherwise be stuck.
- Nobody sees a proposal above their clearance.

## Review on GitHub

The bridge posts open proposals as comments on one issue or pull request, and acts on the answers.

```bash
spaider review github --repo acme/shop --issue 42            # once
spaider review github --repo acme/shop --issue 42 --watch    # keep going
```

Answer with a comment:

```
/spaider approve 3f2a
/spaider reject 3f2a
/spaider keep-both 3f2a
/spaider undo 3f2a
```

It only connects outwards, so it also works for a SpAIder on your own machine. It uses `GITHUB_TOKEN` or a logged-in `gh`.

- Whoever may write to the repository may decide. `--approver LOGIN` narrows that to the people you name.
- Decisions are made with the SpAIder key of whoever runs the bridge. The GitHub login and the comment are stored with the decision.
- Edited comments don't count, and a proposal that changed or was too long to show in full can't be approved there.
- Only proposals with clearance 1 are posted unless you raise `--max-clearance`. A public repository needs `--allow-public`.

## What reviews do not cover

- **Edits and deletes** by editors and stewards take effect at once. Give agents the contributor role, which can do neither to what others wrote.
- **Imports** of a knowledge base file, which only organization admins can do.
- **Feedback** from agents changes the order of results, not what is stored.
- **An agent with a shell on your machine** can read `~/.spaider/config.json` or use your logged-in `gh`, and then decide as you. If that matters, run SpAIder and the bridge under another user or on another machine.
