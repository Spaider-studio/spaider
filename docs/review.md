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

## Bring the notes you already have

```bash
spaider import-notes --show     # only print the statements
spaider import-notes            # choose files, and propose what is in them
```

Run it in a project. It finds `CLAUDE.md`, `AGENTS.md`, Cursor's rules, Copilot's instructions, and what Claude Code has written down about the project on this machine. Any other text file can be named: `spaider import-notes NOTES.md`. Each bullet and each paragraph becomes one proposal, with the headings above it, the file, and the day it last changed.

They always wait for approval, even if reviews are off, and no language model reads them before. Accept what still holds and reject the rest: in the Studio, the next one opens by itself. What you have decided on once is not proposed again, and the files stay as they are. In a team, a second person decides, as with every proposal.

## Decide

In the Studio, **Reviews** lists what is waiting, what was decided, and what was replaced without asking. The number in the menu counts what waits for you in all your knowledge bases. A proposal that contradicts something current is marked. Open an entry to read it in full, next to what the memory says now, with who wrote and approved that, then accept or reject it. Those without edit rights see their own proposals there, with the reason if one was rejected.

It works on a phone, too:

<p align="center">
  <img src="images/review-phone.webp" alt="The Reviews page on a phone, with an open proposal and the buttons Accept and Reject." width="300">
</p>

And in the terminal:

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

If **When a fact changes** is set to **Replace** for the knowledge base, new facts are compared with older ones about the same. In a knowledge base made with 0.7 or later that is so while reviews are on. In older ones it stays as it was. A switch in the Studio, or `POST /api/v1/agents/{agent_id}/supersession`, sets it either way.

First the wording decides whether a question is worth asking. The new sentence says that something changed ("now", "no longer", "instead of", "moved to", "since May", "rewritten", "has a new number: …", "we left …", "allowed again"), or it differs from the old one in one value: "Refunds take 10 days" and "Refunds take 5 days". Two people with the same job, two projects described in the same words, a sentence that begins with "It" or "They", and something that somebody once did are not compared. Then a language model says which of the old ones are outdated, which takes one request per new fact that has any. Whatever it suggests is either replaced or asked about. Nothing it finds disappears silently.

A change that is told in quite different words, without a word that says so, is not noticed: "The password rule asks for 8 characters" and "Passwords need 12 characters". Neither is one in which only the name at the beginning differs, "Nadia signs off the budgets" and "Olek signs off the budgets", unless it is about an owner or a CEO. Name what a statement replaces when you know it.

An old fact is replaced without asking only when all of this holds:

- The author of the new fact may change the old one.
- The wording leaves no doubt, in one of two ways:
  - The new sentence says what changed, and apart from that both say the same. "We deploy the shop with Fly.io **instead of** Heroku", "the portal moved **from** MySQL **to** PostgreSQL", "the standup was moved to 10 am", "das Projekt Atlas wird **jetzt** von Mira Koch geleitet".
  - Both state the same single-valued attribute of the same thing: its CEO (or another chief officer), headquarters, owner, status, version or deadline.
- Nothing hints at a special case. "**The audit logs** moved from S3 to GCS" does not replace "logs are kept in S3", and neither does "**for partners**", "**in staging**", "**this week**" or "**one order**".
- It is said as a fact and about now, without "if", "maybe", "plans to", "next year" or "in 2010".
- It does not sound like an addition ("also", "supports", "uses", "has an office in", "is a member of"), unless it names what it takes the place of.

Otherwise both facts stay and a dispute appears in `spaider review list`. `accept` lets the new one win, `reject` keeps the old one, `keep-both` says they do not contradict each other.

![A contradiction on the Reviews page: "Refunds are paid within 5 days." against "Refunds are paid within 14 days.", with the buttons Use the new one, Keep the old one, and Both are true.](images/review-contradiction.webp)

What was replaced without asking is kept, and can be taken back:

```bash
spaider review list --status automatic
spaider review undo 3f2a
```

The check runs after a statement was stored, so writing does not get slower. It costs one request to the model per new statement, and none if nothing older is about the same. The wording rules know English and German. In other languages, almost every replacement becomes a dispute.

**What it can still miss.** The model has to notice that two facts contradict each other, and small ones do not always. Then both stay current.

- Two facts are compared if they name the same thing, are worded alike, or mean something close. "We use the other one now" names nothing, so it is not found.
- Of a text with several sentences, only those are compared in which the model found a relation between two things. One statement per write works best.
- At most ten older facts are compared with a new one, those worded most alike first.

How well it works with your model, you can measure: [`run_replacing.py`](../backend/tests/eval/run_replacing.py) sends made-up changes, special cases and ordinary notes through your server and counts what was replaced, asked and missed.

To be certain, name the old fact yourself with `--replaces`.

## Still true?

A fact can go out of date without anyone saying so. **Reviews → Still true?** lists the facts that nobody wrote, confirmed or used in an answer for 180 days, oldest first. Nothing happens to them by itself, and they don't count in the menu's number. For each one, say **Still true** or **No longer true**. The second withholds it like a fact that was replaced. Both can be undone.

```bash
spaider review still-true                  # what is old
spaider review still-true --keep ID
spaider review still-true --retire ID
```

Stewards choose the time for each knowledge base, or switch it off. `STILL_TRUE_AFTER_DAYS` sets it for all that have none of their own. It is on by default because it only lists: a fact that expires by itself would take away what still holds.

## Keys and passwords

A text that contains an API key, a private key, a token or a password is refused, whichever way it comes and whichever field it is in, such as the source, a name or a reason. It is not stored, not held for review, not sent to a language model and not logged. The answer says what kind it is and where in the text, never the value. A question with one is answered, but not remembered.

It recognizes the shapes of common keys, and long random values that are called a password or token. A short password, or one without its name, it can't tell from any other word. A knowledge base that is restored from a file is not checked, so that an old backup can still be read. `REFUSE_SECRETS=false` switches it off.

## Who may decide

- Stewards and organization admins, and editors who are people. A service account with the editor role can't decide, so an agent's key is not enough.
- Nobody decides their own proposal, except organization admins. Someone working alone would otherwise be stuck.
- Nobody sees a proposal above their clearance.

## Review on GitHub

The bridge posts open proposals as comments on one issue or pull request, and acts on the answers. It is a command that runs where SpAIder can be reached, such as your own machine. It only connects outwards. There is no workflow file, no webhook and no GitHub App to set up, and the token of a GitHub Actions run does not work.

1. Turn reviews on: `spaider review mode contributors`.
2. Sign the CLI in with a key that may decide, one of an editor who is a person or of a steward: `spaider login`.
3. Give it access to GitHub, in one of these ways:
   - `gh auth login`, if you use the GitHub CLI.
   - `GITHUB_TOKEN` with a fine-grained token for that one repository, with **Issues: read and write**, for a pull request also **Pull requests: read and write**. **Metadata: read** comes with it.
   - `GITHUB_TOKEN` with a classic token that has the scope `repo`, or `public_repo` for a public repository.
4. Choose an issue or a pull request, 42 here, and start it:

```bash
spaider review github --repo acme/shop --issue 42            # once
spaider review github --repo acme/shop --issue 42 --watch    # keep going, every 60 seconds
```

Answer with a new comment. Each posted proposal shows the lines that fit it:

```
/spaider approve 3f2a
/spaider approve 3f2a replaces 9c1b07
/spaider reject 3f2a We moved in March.
/spaider keep-both 3f2a
/spaider undo 3f2a
```

`replaces` takes the code in front of a sentence under "The memory now says". `keep-both` is for contradictions. The bridge answers below, with what is no longer current. With `--watch` it goes on after a failure, and `--interval` sets the seconds between two looks, at least 15.

- Whoever may write to the repository may decide. `--approver LOGIN` narrows that to the people you name.
- Decisions are made with the SpAIder key of whoever runs the bridge. The GitHub login and the comment are stored with the decision.
- Edited comments don't count, and a proposal that changed or was too long to show in full can't be approved there.
- Only proposals with clearance 1 are posted unless you raise `--max-clearance`. A public repository needs `--allow-public`.

## What reviews do not cover

- **Edits and deletes** by editors and stewards take effect at once. Give agents the contributor role, which can do neither to what others wrote.
- **Imports** of a knowledge base file, which only organization admins can do.
- **Feedback** from agents changes the order of results, not what is stored.
- **An agent with a shell on your machine** can read `~/.spaider/config.json` or use your logged-in `gh`, and then decide as you. If that matters, run SpAIder and the bridge under another user or on another machine.
