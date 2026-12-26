# How people use SpAIder

Three complete examples to follow along. They assume that you ran `spaider init`, which connects Claude Code and creates your first knowledge base. All names and facts are invented.

Everything works with and without Docker. `spaider studio` opens the [Studio](studio.md), already signed in.

## 1. Several agents, one memory

Claude Code learns how your team deploys. Cursor should know it too, without anyone copying a file.

**Connect both to the same knowledge base:**

```bash
spaider mcp install --for claude-code --for cursor
```

Restart both. Each one has a key of its own, so you can see who wrote what and revoke one without the other.

**Tell one of them.** In Claude Code:

> Remember in SpAIder: we deploy the shop with Heroku.

**Ask the other one.** In Cursor:

> How do we deploy the shop? Look it up in SpAIder.

**Check it yourself**, without a language model:

```bash
spaider recall "How do we deploy the shop?"
```

```
- We deploy the shop with Heroku.
  written 2026-12-24 by mcp-claude-code
```

If nothing stored fits a question, `recall` returns nothing, and agents are told so. They may also see up to three statements that come close, if there are any, and are told that these may be about something else.

Agents decide on their own when to use the memory, and small models do so less reliably. If it matters, say "remember" and "look it up" as above.

## 2. A decision changes

The team moves from Heroku to Fly.io. From then on no agent should be told Heroku any more, and someone should have a look at the change first.

**Let new statements of agents wait for you,** if you did not choose that during setup:

```bash
spaider review mode contributors
```

**An agent hears about the change.** In Cursor:

> Remember in SpAIder: we deploy the shop with Fly.io instead of Heroku.

The agent is told that this waits for a person. Until you decide, every agent still gets the old answer.

**Decide in the Studio.** `spaider studio reviews` opens it. The menu shows a number next to **Reviews**. Open the entry, tick "We deploy the shop with Heroku." as what it replaces, and press **Accept**.

![The proposal of mcp-cursor on the Reviews page. "We deploy the shop with Heroku." is ticked below it, with the note that the two contradict each other.](images/review.webp)

**Or in the terminal:**

```bash
spaider review list
spaider review show 97c2
```

```
Proposed by mcp-cursor

New:
  - We deploy the shop with Fly.io instead of Heroku.

The memory now says (similar wording, best match first):
  50e150  We deploy the shop with Heroku.
```

```bash
spaider review accept 97c2 --replaces 50e150
```

`spaider recall "How do we deploy the shop?"` now returns only the Fly.io fact, and so does every connected agent. The old one is kept for questions about the past, but not handed out as current.

**It was a mistake?** Press **Undo** in the Studio, or:

```bash
spaider review undo 97c2
```

```
✓ Undone.
Current again:
  - We deploy the shop with Heroku.
```

Name what a statement replaces whenever you know it. That is what SpAIder promises: the one you name is gone. With **When a fact changes** set to **Replace**, it also looks for contradictions itself. It then replaces only what the wording settles, as in "with Fly.io instead of Heroku", and asks about the rest. A language model does the looking, so it can miss some. See [Reviews](review.md#disputes).

## 3. Separate areas

Work, studies and private life should not mix. Give each its own knowledge base, and each project folder a key that opens only that one.

**Run this in each folder:**

```bash
cd ~/work     && spaider mcp install --scope project --agent work
cd ~/studies  && spaider mcp install --scope project --agent studies
cd ~/private  && spaider mcp install --scope project --agent private
```

`--agent` names the knowledge base and creates it if it is missing. `--scope project` connects Claude Code in this folder only. The key goes into Claude Code's private settings for the folder, not into a file in it, so it can't be committed by accident.

**Try it.** In Claude Code, started in `~/studies`:

> Remember in SpAIder: the statistics exam is on 12 February.

Ask for the exam in `~/work`, and SpAIder finds nothing. The key used there may not read the other knowledge base, even if someone names it.

**You see all of them.** Your own key is the owner's:

```bash
spaider agent list
spaider recall "exam" --agent ID_OF_STUDIES
```

In the Studio, choose the knowledge base at the top. **Members**, under **Advanced → People and sharing**, shows who can open the chosen one, people and agents, and what each of them may do. A key that is not in the list opens nothing here.

![Members of the knowledge base "work": three people and the keys of two agents, each with a role.](images/members.webp)

**Should one area read another after all?** Ask for it, with the ids from `spaider agent list`. A steward of the one that is read has to approve, and can end it at any time:

```bash
spaider grant request ID_OF_STUDIES ID_OF_WORK    # work wants to read studies
spaider grant approve ID_OF_THE_GRANT
spaider recall "exam" --agent ID_OF_WORK --federated
spaider grant revoke ID_OF_THE_GRANT
```

## What to expect

- Whether a memory shared by several agents or people makes coding agents better has not been measured. For one agent, it helps against having no notes, but [a file of notes did at least as well](benchmarks.md#does-the-memory-help-a-coding-agent-yes-but-no-more-than-a-file). What is tested is that they get the same facts, and that replaced ones stay out.
- Reviews cover new statements. Editors and stewards can still change and delete facts directly. Agents connected as above are contributors, who can't.
- A statement is as good as its wording. "We deploy the shop with Fly.io" is found later, "we use the other one now" is not.
