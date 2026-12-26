# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
The published clients (`spaider-cli`, `spaider-client`) version independently of
the core backend; see each package's own metadata and `sdk/python/CHANGELOG.md`
for their released versions. The release process is documented in
[RELEASING.md](RELEASING.md).

## [Unreleased]

### Changed

- **The search shows what was written next to a hit.** `recall` adds `next_to` to its best hit: the statement written right before and right after it, by the same author, from the same source and session, within ten minutes. Who may not find a statement by search does not see it here either.
- **A clear name finds its statements.** A name with `#` (such as `#2914`), in backticks or with an underscore puts the statements that hold it first and names them in `exact`. They take at most two thirds of the places.
- An answer is longer by about a tenth. No data migration. Two indexes are created at the next start and fill in the background.

### Fixed

- **A trained model that is about to end gets a notice too.** If a knowledge base answers with a model trained from one that OpenAI switches off, the Studio, `spaider doctor` and `spaider model` say when, and how to go back to the configured model. OpenAI switches fine-tuned versions off together with their [base model](https://developers.openai.com/api/docs/deprecations). `/health` has the new field `trained_model_ends`; it names only the base model.

- **An incomplete answer no longer says that the rest was never stored.** It says that the search did not find it, and to try other words or an exact name.
- **A statement is no longer refused because the model wrote something behind its JSON.** The first complete object is taken.

## [0.10.0] - 2026-12-25

One look for the Studio, the website and the docs. The Studio is light or dark, as your device is.

**Upgrading:** no data migration, and nothing to change in your own code. See [docs/upgrading.md](docs/upgrading.md#from-09-to-010).

### Added

- **The Studio in light and dark.** It follows the setting of your device, also while it is open. The graph has its own colors for each.

### Changed

- **The Studio has a new look:** one typeface, one logo, and a calmer set of colors. Yellow marks only what waits for you.
- **On a phone** the menu is a bar at the bottom, with everything else under **More**. Sharing, the audit log, training data and the page with all knowledge bases fit the screen now.
- **The 3D graph no longer glows,** so its colors are those of the legend.
- **The image `spaider-frontend` is smaller,** 24 MB of the Studio instead of 61: it no longer holds a library for pictures that the Studio does not have.

### Fixed

- **Building the images:** npm no longer runs on an emulated processor, where it sometimes never ended. Building `spaider-frontend` yourself needs BuildKit now, which Docker uses by default.

## [0.9.0] - 2026-12-25

A Studio in plain words that starts with what waits for you, and a memory that says what is wrong when something is away.

**Upgrading:** no data migration. If you use the API: a model or a database that is away is the status 503 now, not 500 or
422. See [docs/upgrading.md](docs/upgrading.md#from-08-to-09).

### Added

- **An agent finds a note that uses other words.** Where nothing clearly fits, `spaider.recall` shows up to three statements that come close, and says that they may be about something else. In our own notes, the right one was often there, but not shown. The API still returns only what fits.
- **`spaider doctor` warns before the disk is full.** Neo4j stops for good when it can no longer write.
- **A test of whether the memory helps a coding agent,** with an honest result: not shown. 12 tasks, 108 runs. SpAIder solved one task more than the code alone, and a plain file with the same 63 notes did at least as well. See [benchmarks](docs/benchmarks.md#the-first-test-too-easy-to-show-anything).

### Changed

- **The Studio has five places:** Reviews, Memory, Knowledge bases, Activity and Settings. The rest is under Advanced, and pages that belong together have tabs. It opens on Reviews when something waits for you. The addresses of the pages stay.
- **The memory page asks first.** The panel folds away, and the page works on a phone. With several knowledge bases you choose whether a question goes to one or to all that you can open.
- **Plain words** in the Studio: "Memory" and not "Neural Studio", "When a fact changes: Keep both or Replace" and not "Supersede updates: Archive or Working". [All of them](docs/studio.md#words-that-changed-in-09). The API and the commands keep their names.

### Fixed

- **When something is away, SpAIder says what, and what to do.** A key that the model provider refuses, an account without credit, a model that is gone, a stopped database and a full disk used to be raw library errors with the status 500 or 422. They are one plain sentence with the status 503 now, in the API, the Studio and the agent tools.
- **A question with a path in it gets an answer.** `app/services/learning.py` in a question could end in an error of the database.
- **A good key is not called invalid while the database is away.**
- **An account without credit is not asked again and again.** Writing could hang for more than a minute.
- **Notes wait for a model that is gone.** Tidying up gave up on them after three tries, as if the note were the problem. They become facts once a working model is set.
- **What was queued survives a restart.** The text is stored before the answer "queued". Without Kafka it was only in memory. A text that had already failed for good before this update stays that way until you send it again.

## [0.8.1] - 2026-12-25

It still works after 14 January: OpenAI switches `gpt-4o-mini` and `gpt-4o` off on that day, and SpAIder used them by
default.

**Upgrading:** no data migration. Then run `spaider doctor`. If it names your model, `spaider model gpt-6-luna` changes
it. See [docs/upgrading.md](docs/upgrading.md).

### Added

- **SpAIder says when your model ends.** `spaider doctor`, the Studio (for administrators) and `/health` name the day and
  the model to use instead.
- **`spaider model` shows and changes the model** and starts SpAIder again with it. It asks the provider first whether
  your key has that model.

### Changed

- **New default models:** `gpt-6-luna` for OpenAI and `claude-haiku-5-5` for Anthropic. Models that think before they
  answer, or take no temperature, work now. Before, every call to them failed. The one for Anthropic follows its
  documentation and is not measured by us yet.
- **Fewer needless questions about outdated statements.** In our test with `gpt-6-luna`, 9 of 41 pairs that belong next
  to each other led to a question, instead of 33 with `gpt-4o-mini`. It found 85 of 105 updates, instead of 90.
- **Training no longer offers OpenAI,** which stopped training models on 15 December 2026. Together and Tinker stay. What
  OpenAI has trained for you can be used until its base model ends.

### Fixed

- **`spaider init` with Anthropic works again.** It set up `claude-sonnet-4-5`, which was switched off on 30 November.
- **`spaider agent list` shows IDs in one piece.**

## [0.8.0] - 2026-12-25

For everyone who works alone with agents: the memory is not empty at the start, not off after a restart, and not at risk
with an update.

**Upgrading:** no data migration. A login never installs an update, that only happens when you start it yourself. See
[docs/upgrading.md](docs/upgrading.md).

### Added

- **Bring the notes you already have.** `spaider import-notes` finds CLAUDE.md, AGENTS.md, Cursor's and Copilot's rules
  and what Claude Code has written down about a project, and proposes them one statement at a time, with the file and its
  date. Nothing is used before you approve it, also if reviews are off, and what you decided once is not asked again.
  The same for other tools: `POST /api/v1/reviews`.
- **The memory starts with the computer.** `spaider up --native --at-login` starts it at every login, on macOS and Linux,
  and `--no-at-login` ends that. `spaider status` says which it is.
- **A copy of your data before every update.** Without Docker, `spaider up --native` makes it by itself, keeps the last
  three, and does not update if there is no room for it.

### Changed

- **Deciding on many proposals takes one click each.** In the Studio, the next one opens after each decision.

## [0.7.1] - 2026-12-25

Small repairs around signing in and the live feed.

**Upgrading:** nothing to do besides the update itself.

### Fixed

- **Signing out says so if it did not work.** If the server did not answer, the sign-in page was shown although the session
  was still valid. Now the page stays, and offers to try again.
- **Signing out reaches every open tab.** The others go to the sign-in page as well, and whoever signs in there next is
  not led to the page that was open before.
- **A key that is pasted before the sign-in page has loaded can be used.** The button stayed grey until it was changed.
- **In the Docker install, the live feed shows events again, and answers appear word by word.** The Studio's server
  compressed both and held them back until the end.
- **The live feed says in words whether it is connected,** for screen readers and on hover, not by a colour alone.

## [0.7.0] - 2026-12-24

The memory now lives in the browser, too, and says where everything it knows comes from.

- **Start in one line.** `uv tool install spaider-cli && spaider init` sets everything up, with or without Docker, and
  `spaider studio` opens the Studio, already signed in.
- **Decide in the browser.** What agents want to remember waits on a page of its own, next to what it would replace. If a
  new statement contradicts an old one, it is replaced where the wording leaves no doubt, and you are asked where it
  does. Everything can be undone.
- **Answers you can check.** Each one says when it was written, by whom, and who approved it. If nothing stored fits,
  that is the answer, and what a language model only knows from elsewhere is not used.
- **Nothing in it that should not be.** A text with a key or password in it is refused. Facts that nobody used for
  half a year are listed, to keep or retire.
- **More to do in the Studio:** accounts and groups, usage, what is shared and until when, comparing a trained model.

**Upgrading:** no data migration. Everyone signs in to the Studio once more, recall returns less but what fits, and
`spaider mcp install` brings your agents the new skill. Read
[From 0.6 to 0.7](docs/upgrading.md#from-06-to-07) first. The new commands need `spaider-cli` 0.5.0.

### Breaking changes
- `POST /recall` and `query` return nothing if nothing stored fits. `RECALL_MIN_RELEVANCE=0` returns the nearest again.
- A text with a credential in any field is refused with 422. `REFUSE_SECRETS=false` accepts it again.
- `expires_at` of a grant has to be a date with a time zone. Grants with any other text have ended.
- `POST /synthesize` refuses an unknown `strategy` or `output_format` with 422.
- What an MCP client writes has the name of the client as its `source`, not `claude-code-session`.

### Added
- **`spaider studio`** opens the Studio in the browser, already signed in, and starts SpAIder first if it is not running.
  The link holds a code that works once and for a minute, never the key. See [docs/studio.md](docs/studio.md).
- **The Studio without Docker.** `spaider init --native` includes it, at `http://localhost:8000`. The API serves it, so
  no Node is needed to run it.
- **`uv tool install spaider-cli && spaider init`** is the whole installation (or with `pipx`), without cloning the repository. Outside a
  checkout it sets SpAIder up without Docker on Linux and macOS, and `--docker` chooses Docker. It asks whether new
  statements should wait for approval, and ends with the one next step.
- Signing in lasts 7 days (`STUDIO_SESSION_DAYS`) and holds in every tab. The browser keeps no key, only a cookie that
  scripts can't read, and there is a **Sign out**. The page says whether a key is unknown, was replaced, belongs to a
  disabled account, or the server does not answer.
- An empty memory opens with its first three steps, which are ticked off as they happen.
- Recall takes `min_relevance` and `meaning`, and answers of `query` say whether something that was asked is missing
  (`complete`).
- `backend/tests/eval/run_replacing.py` measures how well your language model notices that a fact is out of date.
- `spaider review` accepts `--agent` in every subcommand.
- **Reviews** in the Studio: accept, reject with a reason, keep both or undo, with the older statements next to the new
  one. The menu shows how many proposals wait for you in all your knowledge bases. Stewards choose there who has to
  wait. See [docs/review.md](docs/review.md#decide).
- The review API says what the caller may do with each proposal (`actions`), who wrote the older statement of a dispute
  and when, and how many proposals wait for the caller in all knowledge bases (`GET /api/v1/reviews/count`). Lists can
  be paged with `before`, and `status=decided` returns everything that was decided.
- `POST /api/v1/reviews/{id}/accept` with `"wait": false` answers before the language model is done.
- [Three examples](docs/use-cases.md) of how SpAIder is used: several agents with one memory, a decision that changes,
  and separate areas.
- `GET /api/v1/graph` and `/graph/multiverse` say how many nodes there are in total (`total_nodes`). The Studio shows it
  when it loads only a part of a graph.
- The synthesizer writes ShareGPT conversations (`output_format: "sharegpt"`), and `strategy: "all"` runs every
  strategy.

- `GET /api/v1/node/{id}` reads one node.
- The audit log says in words what happened and where a text came from, and older entries can be loaded
  (`before` and `next` in `GET /api/v1/replay/workflows`).
- `GET /api/v1/agents` and `/auth/whoami` say what the caller may do (`actions`, `org_actions`).
- **Learning** explains each step of a sleep cycle and says when the next one is. **Train** says which model answers,
  and a model that was active before can be promoted again.

- **Every result says where it comes from**: when it was written, by whom and from which source, and who approved it. In
  recall, `query`, the MCP tools, the CLI and the Studio. Through a grant, names stay with the knowledge base they
  belong to.
- **Keys stay out.** A text with an API key, a private key, a token or a password is refused, whichever way it comes and
  whichever field it is in, and the value is not logged. `REFUSE_SECRETS=false` switches it off. See [docs/review.md](docs/review.md#keys-and-passwords).
- **Still true?** lists facts that nobody wrote, confirmed or used for 180 days, to keep or retire, on the review page and
  with `spaider review still-true`. Nothing happens by itself, and both can be undone.
- A proposal that contradicts something current is marked, and the reviewer sees who wrote and approved the older
  statement.
- **Members** shows and changes everyone's clearance, and disabled accounts, which can be enabled again with a new key
  (`PUT /principals/{id}/clearance`, `POST /principals/{id}/enable`). Groups can be made, filled and deleted there.
- **Usage** shows how often a knowledge base was written to and asked, by day and by whom, with and without ClickHouse
  (`GET /analytics/usage`).
- **Sharing** shows and sets when a grant ends, names both sides for readers, too, and proposes knowledge from another
  knowledge base. That needed `spaider kpr create`.
- **Train** compares a trained model with the default one on your own questions, shows the scores, and cancels a training.
- **Settings** replaces your own key. **Agents** downloads the offline snapshot for devices.
- Browser tests run in CI for every pull request, against a stub model (`backend/tests/rig/small.py`).

### Changed
- **Only what somebody said is evidence.** A model describes the names it finds, and small ones add what they know from
  elsewhere: "a fictional company in the DC Comics universe". Such a description is no longer stored if the text does
  not say so, and none of them is used for an answer or returned by recall. The statements are. A description that you
  or a connector gives along with an entity still counts. After the upgrade, descriptions whose text is known and does
  not support them are removed once. Those from before 0.6 stay visible in the graph, but are not used.
- An answer no longer completes a date. "June 28" used to become "June 28, 2023".
- **Recall returns what fits, and nothing if nothing does.** It used to return whatever was nearest: on 25 questions
  about things that were never stored, it answered all 25, and now none, while it still finds 35 of 35 stored ones.
  `query` does not ask the language model either if nothing stored is about the question. `score` is now the share of
  the question that a hit covers, from 0 to 1. `RECALL_MIN_RELEVANCE` and `min_relevance` change the limit. If the
  words fit poorly, one request to the embedding model compares the meaning, in the API and the CLI as well, and what is
  closest comes first: "When does Atlas ship?" shares a word with everything about Atlas. `"meaning": false` switches
  that off, `true` does it every time.
- Questions that agents asked, and the answers they got, no longer come back as knowledge. Ask for them with
  `kinds: ["query", "answer"]`. A statement that is stored as text and as a fact comes once, and a description that a
  model wrote about a thing only if no statement fits.
- `confidence_score` says how clearly the facts are about the question, also if they answer only a part of it. A right
  fact used to get 0.2 because more was asked than was stored, and agents then reported it as wrong.
- The MCP tools tell agents to keep the user's words, to leave out local paths, and to report a failure only for facts
  that are wrong, not for incomplete answers. Run `spaider mcp install` again for the new skill.
- **Supersede updates** is on in new knowledge bases while reviews are, until you set it. Existing ones keep what they
  have. It costs one request to the language model per new statement that may put an older one out of date.
  `DEFAULT_SUPERSESSION` still sets it for all new ones.
- **Supersede updates** asks only where it is worth it: the new sentence says that something changed, or differs from
  the old one in one value. "Since May", "rewritten", "has a new number", "we left" and "again" count as saying so. Two
  people with the same job, two projects described in the same words, and sentences that begin with "It" or "They" are
  not compared, whatever a model says. The same sentence written again joins the open
  question. See [docs/review.md](docs/review.md#disputes).
- **Supersede updates** no longer asks a model first whether a statement is a state at all. Small models said no to
  "The office moved from Bonn to Berlin", and the old fact stayed without anyone being asked. Every contradiction the
  model finds is now either replaced or asked about. More wordings settle it without a question: "instead of", "from X
  to Y", "postponed to", "renamed", "wird jetzt von", "statt". See [docs/review.md](docs/review.md#disputes).
- The audit log says who did something, and tells readers why they can't see it. What agents do through MCP is in it
  now, which it was not at all: that they asked, searched or wrote, never what.
- A grant ends on a date with a time zone, in the future. Any text was accepted, and one such as "tomorrow" never ended.
- `GET /analytics/top-agents` ranks only knowledge bases of the caller's organization.
- The Studio offers only what your role allows, and says who could do the rest. People who may not see all knowledge
  bases together start with their first one instead of a refusal.
- The audit log no longer records the text of answers. It outlived the deletion of the facts it was made from, and
  auditors could read it, who may not see the knowledge itself. Answers that were recorded before are kept until the
  knowledge base, or a fact they quote, is deleted.
- Removing a member and going back to the default model ask first.
- Settings names what the server really uses. The label "Compliant" is gone, because nothing checked it.
- What an MCP client writes carries the name of that client as its `source`: `claude-code`, `cursor`, or `mcp` if it does
  not say. It was `claude-code-session` for every client. Run `spaider mcp install` again, so that clients which do
  not name themselves are recognized.
- `GET /api/v1/graph/stats` no longer counts facts that were replaced, nor their relations. If **Supersede updates**
  was on, the numbers are lower than before the upgrade. Nothing was deleted.
- `POST /api/v1/synthesize` refuses an unknown `strategy` or `output_format` with 422. It used to run something else
  without saying so. `min_confidence` (0.7 by default) and `min_path_length` have an effect now.

### Security
- **What you get is what was tested.** The images, the package and the setup without Docker install exactly the versions in
  `backend/uv.lock`, checked against their checksums. They used to take whatever was newest that day, so two
  installations of one release could differ, and nobody could rebuild an image. The images no longer contain test
  tools, and no longer look for packages in a second place.
- The locks are up to date. Of 125 known holes in the versions that the server's lock named, one is left: Pillow can crash
  on a division in a part of it that SpAIder does not use, and there is no version without it yet. A check looks for new
  ones every week.

### Fixed
- [Upgrading](docs/upgrading.md) has a page of its own, and says how to move everything from Docker to no Docker and back,
  with accounts, keys, reviews and what can be undone.
- The graph in the Studio fits into the part that no panel covers, and again when you choose something else to look at,
  but not while you move it. Many nodes were outside of the picture. Things carry their names, the colors are
  explained, and are the same in 3D and 2D.
- With **Supersede updates** on, a statement in which the model recognised no name was never compared with anything:
  "The canteen now closes at 3 pm" left "The canteen closes at 2 pm" as it was. Statements are now compared by their
  wording and their meaning, whether or not a name was found, and a dispute, a replacement and an undo refer to the fact
  itself. "The app" and "app" are one thing.
- MCP answers at the address that `spaider mcp install` writes. It used to send clients on to the same one with a slash at
  the end, which behind a proxy for HTTPS was an address that they do not follow.
- `make install` works again. It asked for a file that no longer exists.
- `spaider review github --watch` ended when GitHub could not be reached for a moment. It goes on now, and reads the
  answers of that time again. [docs/review.md](docs/review.md#review-on-github) names the access that it needs.
- One in 64 new Docker installations did not start, because the generated Neo4j password began with "-". `spaider init`
  replaces such a password, and `spaider doctor` names it.
- With **Supersede updates** on, "The portal used to run on Oracle" could replace "The portal runs on MySQL", and
  "Dana moved to Berlin" could replace "Dana works at Vexa", if the model suggested it. Now they ask.
- With ClickHouse, times in the audit log and in the analytics were wrong if the API did not run in UTC.
- `SPAIDER_API_BASE` without `/api/v1` failed with an error that did not say so. The path is added now.
- With ClickHouse, erasing a knowledge base left its audit and usage rows there, with the text of answers. They are
  deleted too now. If ClickHouse does not answer, nothing is deleted and the request can be repeated.
- With Kafka and ClickHouse, the audit log never showed what people decided: reviews, deletions, grants and imports.
- An auditor of one knowledge base got only those of its runs that were among the newest 200 of the organization.
- Deleting a node in the Studio failed for everyone whose key has no default knowledge base.
- **Learning** said "has not slept yet" when the report could not be loaded.
- Two datasets that were made in the same second had the same id, and one replaced the other or was downloaded instead
  of it.
- The Python client's `synthesize()`, `traverse()` and `get_node()` did not fit the API, its examples did not run, and its
  LangChain and LlamaIndex parts did not work with current versions. See its own changelog.
- After adding something that has to be reviewed, the Studio said "0 nodes, 0 edges added". It says now that it is
  waiting, and links to it.
- If a model made several relations of one sentence, its replacement or dispute was listed once for each, and undoing
  one of them left the others. One sentence is one entry now.
- As soon as one fact had been replaced, the overview of all knowledge bases crashed, which is the first page an
  owner sees. The API sent edges to facts it does not show, also to those of other organizations or above the
  caller's clearance (ids only).
- Searching or filtering the graph in the Studio hid all facts and every custom type.
- Streamed answers lost the text after a line break. An answer of several lines is sent as the standard for
  server-sent events has it, with one `data:` line for each.
- The synthesizer ran all three strategies whichever was chosen in the Studio, wrote OpenAI messages for ShareGPT, and
  filled only a third of the requested samples with a single strategy.
- The 3D graph kept drawing after its page was left, once more for each visit.
- The 3D graph could fail while loading ("Cannot read properties of undefined"), if it was drawn before its data was ready.
- The overview limited nodes and edges independently, so most edges of a large graph were missing. The numbers beside
  each other on a page now mean the same, and say if only a part of a graph is loaded.
- The Studio claimed "No agents yet", "Nobody has a role" or "No graph data" when access was refused, and said nothing
  when an export or the reflection switch was. It says why now.
- Settings listed keyboard shortcuts that did nothing, and named Kafka and ClickHouse where neither is used.
- The Studio's header called most pages "Home". Its menu starts collapsed on narrow screens, where it left no room
  for the page. The switch for **Supersede updates** and the question before undoing something are easier to read.
- With **Supersede updates** on, "Tom Beck replaced Ana Roth as CEO of Zephyr" was taken for a past event, so
  "The CEO of Zephyr is Ana Roth" stayed. It is replaced now, but only if it names the same person.
- Approving with a language model that took longer than ten minutes counted as interrupted. A second person could then
  approve it again and undo the first approval while it was still being written.

## [0.6.0] - 2026-12-23

A person can review what agents want to remember, and SpAIder starts without Docker. Outdated and deleted facts
stay gone: with **Supersede updates** switched on, a retired fact could still be read through several other paths,
and a writer without edit rights could retire facts they were not allowed to change.

No data migration. If **Supersede updates** was on in 0.5, facts it replaced can still be recalled until you settle
them once, see [From 0.5](docs/upgrading.md#from-05-to-06-or-07).

### Added
- Reviews inside one knowledge base. With `spaider review mode contributors` (or `everyone`), a new statement
  waits for approval and appears in no answer, search, graph view or export until then. A reviewer can accept,
  reject, name what the statement replaces, and undo an approval with everything it changed. Off by default, so
  nothing changes for existing knowledge bases. See [docs/review.md](docs/review.md).
- Disputes, where a new fact contradicts one its author may not change, are settled in the same place.
- `spaider review` for the command line, and `spaider review github`, which posts proposals to a GitHub issue or
  pull request and acts on `/spaider approve <id>` from people with write access.
- `spaider init --native` and `spaider up --native` run Neo4j and the API without Docker on Linux and macOS.
- `spaider import FILE`, with `--into` and `--merge`.
- `python -m app.scripts.retire_superseded` lists the facts that 0.5 replaced but still told, and settles them.
- `spaider review list --status automatic` shows what was replaced without a person, and `spaider review undo`
  takes it back.
- `spaider init --review contributors` switches reviews on during setup.

### Security
- A `contributor` could retire anyone's fact, including one above their clearance, by ingesting a sentence that
  contradicted it. Retiring now needs the same right as editing. A contributor can still retire facts they wrote;
  otherwise the old fact stays and the contradiction waits as a dispute, see above. The rule also holds for
  queued, streamed, batch and Kafka ingest and for the sleep cycle, and facts above the writer's clearance are no
  longer shown to the judge model.
- A `contributor` could overwrite any fact, relation or skill by sending its id to `POST /ingest/graph`. Those
  updates are now dropped unless the writer may edit or wrote the item.
- An ingest response could contain the properties of an existing entity above the caller's clearance.
- Approving and denying a sharing request at the same moment could both succeed, and so could approving and
  rejecting a Knowledge PR, which left an applied change marked as rejected and impossible to revert.

### Fixed
- A retired fact was still returned by `/recall` and `spaider.recall` (as the raw episode), by
  `spaider.list_recent`, by `/graph`, the multiverse view, swarm search and the training exports, and reached
  the answering model through the "Relationships" section and the copy of the sentence kept on each entity.
- One outdated sentence hid the whole document it came from. Now only that sentence is cut.
- Descriptions of entities are written by a model in its own words, so a deleted or replaced fact could live on
  in one. Each now records the text it came from and is removed with it. A description from before 0.6 is removed
  with any fact that mentions the entity.
- With **Supersede updates** on, a true fact could disappear because the model took a second value for an update,
  such as a second language or office. A fact is now replaced without a person only if the wording leaves no
  doubt. Otherwise both stay and a dispute is opened. The model also gets examples for owners, statuses and lists.
- Saved answers and compaction summaries built on a retired fact are dropped or rebuilt.
- Proposing a retired fact in a Knowledge PR made it current again in the target.
- Deleting a fact left its raw episode, the relations extracted from it, saved answers that cited it, cached
  answers, descriptions made from it, and its text in the audit log. All are now removed. `DELETE /node/{id}`
  reports `deleted_episodes` and `remaining_mentions`, the number of other stored texts, entities and relations
  that still contain the text or name. Names of entities stay.
- With **Supersede updates** on, "The owner of the billing service is Team Heron" never replaced "… is Team Falcon",
  because extraction often finds no relation in such a sentence, and not even the service. Texts of one sentence are
  now compared without a relation. For an owner, status, version, deadline, headquarters or chief officer, the thing
  is read from the sentence, and added to the graph if the model left it out. See
  [what is still missed](docs/review.md#disputes). Of many older facts, the ones worded most alike are compared first.
- "Vexa moved its headquarters to Oslo" was taken for a past event, so it never replaced the old place.
- Without asking, a wrong model could replace a CEO by a CTO or an interim one, the version in production by the one in
  staging, or a fact by a sentence with "if" or "maybe" in it. A person decides these now. The rules read the sentence
  as it was written, no longer as the model quoted it.
- An entity whose name read like a stored fact could be merged into that fact, and was deleted with it.
- `/recall` and semantic search could return nothing for a small knowledge base next to a much larger one.
- An exported knowledge base came back changed: retired facts were current again, and clearance levels, dates,
  authors, raw notes and settings were lost. The file now holds all of them. Importing only adds, never changes
  an entry that exists, and adds nothing the second time.
- Connectors failed in the Lite profile with "no such table", because their tables were only created when
  Postgres was configured.
- The prompt files were missing from a normal installation of the backend package.
- Swarm answers were written with a German prompt.

### Changed
- `GET /graph` leaves retired facts out. Pass `include_superseded=true` to get them, marked `superseded: true`.
- `spaider mcp install` gives each client a `contributor` key, so a client no longer retires facts that another
  client wrote. Give a client the `editor` role if it should.
- `spaider init` gives Claude Code a `contributor` key of its own too, instead of the knowledge base's editor key,
  and running it again no longer replaces the key of an existing knowledge base. Keys that are already in use
  stay valid. Run `spaider init` or `spaider mcp install` once so that reviews apply to Claude Code.
- A write to a reviewed knowledge base answers `202` with `status: pending_review` and a `proposal_id`.
- Neo4j no longer sends anonymous usage data to its vendor.
- The README and the documentation no longer claim more than the published measurements show.

## [0.5.2] - 2026-11-30

Connecting coding clients: one setup for nine MCP clients, a key of its own per client and none in a repository,
the skill as a standard `SKILL.md`, and five lines of server instructions. `spaider-cli` 0.3.0 carries the client
side. No data migration; if an older version installed SpAIder for Claude Code, run `spaider mcp migrate` once,
because Claude Code never read the files it wrote.

### Fixed
- The server entries that older versions and hand-written files left in `~/.claude/.mcp.json` have a `url` but no
  `"type": "http"`, and Claude Code skips such an entry (`claude mcp list` warns about it), so they never
  connected, even after being moved. `spaider mcp migrate` now adds the type while moving them, repairs entries
  that are already in `~/.claude.json` or in the local scope of a repo, and `spaider doctor` warns about an
  entry without it. Only SpAIder's own entries are touched.
- `spaider mcp install` wrote Claude Code's user-scope MCP server to `~/.claude/.mcp.json` and the skill to
  `~/.claude/skills/spaider.md`. Claude Code reads neither: user-scope servers live in `~/.claude.json`, and a
  skill is loaded only from `skills/<name>/SKILL.md`. So the server never connected and the skill never
  loaded. The server is now added with `claude mcp add-json`, with the entry on stdin so the key never
  appears on a command line (other local users can read those in the process list), when the `claude`
  binary exists and this does not run inside a Claude Code session; otherwise it is merged into
  `~/.claude.json` with every other key kept. The skill goes to `skills/spaider/SKILL.md`, in the project
  as well with `--scope project`. `spaider mcp add claude-code` had the same wrong path. `spaider doctor`
  checks the new places.
- `spaider mcp install --scope project` wrote the bearer token into the repo's `.mcp.json`, a file meant to be
  committed, and only printed a `.gitignore` hint. The server now goes to Claude Code's local scope
  (`~/.claude.json` under `projects`), which is private to you and that repo. `spaider mcp migrate --scope
  project` (and `install`) moves SpAIder's own entries out of `.mcp.json` and leaves every other server in it;
  the backup of the old file goes to `~/.spaider/backups/`, outside the repo. If the file is or was in git,
  you are told to rotate the key. The repo is the one the directory belongs to: from a subdirectory the
  entry and the skill go to the git root, and in a git worktree the entry is filed under the main working
  tree, which is where Claude Code looks for it.
- `spaider-cli` 0.2.1 unpacks the 0.5.1 stack. Until now `spaider init` and `spaider up` wrote a `.env` with a
  rate limit of 60 requests a minute, which a Studio session hits within a minute, and a compose file without
  Kong's quick re-resolve of a recreated backend and without the expiry of ClickHouse's system logs.
  `spaider doctor` also said "healthy" whenever `/health` answered, even with Kafka down. It now names the
  services that are unavailable and does not count the ones that are switched off on purpose.

### Added
- `spaider mcp migrate` (and `spaider mcp install`, which runs it first) moves what older versions wrote to the
  wrong place: servers from `~/.claude/.mcp.json` to `~/.claude.json`, and the flat skill to
  `skills/spaider/SKILL.md`. Every changed file is backed up first, keys are kept and never printed, and an
  existing entry of the same name is never overwritten. `--dry-run` changes nothing.
- `spaider mcp install --name spaider-uni` adds a second server next to the first, and `--no-claude-cli` always
  edits `~/.claude.json` directly instead of running `claude mcp add-json`.
- One registry of MCP clients behind `spaider mcp install` and `spaider mcp add`, with `--for` repeatable:
  Claude Code, Cursor, opencode, Codex, VS Code, Gemini CLI and Claude Desktop are written; Windsurf and Zed
  print the exact snippet and a manual step, as does anything whose current official documentation does not
  confirm the path or format (the VS Code user file, the Gemini project file, a file with comments, which is
  never rewritten). `--scope project` puts only a reference in a repo file: `${env:SPAIDER_MCP_KEY}` for
  Cursor, `{env:SPAIDER_MCP_KEY}` for opencode, a password prompt for VS Code, `bearer_token_env_var` for
  Codex. The key waits in `~/.spaider/env/<client>.env` (mode 0600).
- The `spaider` skill is a standard `SKILL.md` (agentskills.io) written to the fewest folders that reach
  every selected client, with a note where a client may list it twice. SpAIder's old block in `AGENTS.md`
  (opencode) and `.cursorrules` (Cursor, which also held the key) is removed once the client has the skill.
- The MCP server sends five lines of instructions (when to recall, remember, ingest and give feedback), so a
  client that honors server instructions behaves sensibly with nothing installed.
- `spaider doctor` checks every client that has a SpAIder entry: where it points, how it holds the key and
  whether its skill is current, and warns about a literal key in a repo file without printing it.
- `docs/installation.md` has a table of the clients, the key rules and a note on running coding clients on
  local models with `ollama launch`.

### Changed
- Every client now has its own key: a service account `mcp-<client>`, created once and reused (replaced if it
  was revoked, rotated only with `--rotate-key`). `spaider mcp install` no longer rotates the agent's own key,
  which silently broke every other client, and `spaider mcp add` no longer creates a new account on every run.
  `--rotate-agent-key` keeps the old behavior.
- A literal key is written only into a private (0600) file in your home folder, never into a file inside a
  repository, and never as an argument of a subprocess: the `mcp-remote` bridge of Claude Desktop gets it
  through `env`. Backups are 0600, and one that holds a key and sits in a repo goes to `~/.spaider/backups/`.
- Codex is configured with native streamable HTTP instead of an `npx mcp-remote` bridge whose arguments held the
  key. The old block is replaced and the rest of `config.toml` is left alone.
- `spaider mcp install --for cursor` writes Cursor's MCP config and the skill, not a `.cursorrules` file, and
  `spaider mcp add` takes `--scope`. A project reference uses `SPAIDER_MCP_KEY`, because the CLI itself reads
  `SPAIDER_API_KEY` as your login key.

## [0.5.1] - 2026-11-23

A stability release: no new features, fixes for what a Docker restart, parallel use and
a fresh install exposed.

### Fixed
- Kafka was reported as unavailable for as long as the API ran if it was not up in the
  first seconds. The API now connects in the background and `/health` asks the broker.
- After a restart of Docker, Neo4j, Redis, ClickHouse and Postgres that were slower than
  the API stayed missing: no vector index (semantic search broken), no swarm listener, no
  analytics, no connector tables. Each is now retried until it answers.
- The worker crashed in a loop while Kafka was not up, and it skipped semantic
  duplicate matching for every message because it set up a different graph service than
  the ingest pipeline uses.
- The audit log lost rows under parallel use (25 of 40 query rows and 27 of 80 workflows in a
  test), because one shared ClickHouse session refused parallel queries and a failed insert
  was only logged at debug level. Failed rows are now kept and written again, and failures
  are logged.
- Filtering the audit log by knowledge base failed in ClickHouse and fell back to a seven-day
  Kafka scan. A fallback or an unavailable audit store is now reported, as `complete: false`
  or `503`, instead of an empty list with status 200.
- The audit page asked for its list twice and the later answer won, so results appeared and
  vanished.
- `/analytics/overview` and `/analytics/top-agents` always answered 503, and overview failed
  with a 500 when a knowledge base had ingests but no queries. KB ids are now passed to
  ClickHouse as parameters instead of being pasted into the SQL.
- `GET /graph/stats` returned a count of 0 for every type.
- The live feed stayed dead after the connection dropped, because the single-use ticket was
  reused. It reconnects with a new ticket.
- Kong answered `502` for minutes after the backend container was recreated.
- A fresh install had a rate limit of 60 requests a minute (the code default is 600) and hit
  "API rate limit exceeded" within a minute.
- The Studio called the API at a fixed `localhost:8000` and the allowed origins were fixed in the
  code. `CORS_ORIGINS` and `NEXT_PUBLIC_BACKEND_URL` replace both.
- Three knowledge base pickers that did not know about each other are one, in the header, and
  a pick no longer loads a graph on pages that do not show one.
- The Settings page listed services that do not exist and showed services that are switched
  off as failed. `/health` now reports `disabled` for them and `spaider doctor` no longer says
  "All clear" while a service is down.
- `npm run lint` did not work and CI did not run it.
- A reader without audit access to any knowledge base saw an empty audit log. The API now answers
  `403` with the reason and the page shows it.
- On a fresh database the vector index could stay missing: the API and the worker created the same
  schema at the same moment, and the loser's "already exists" error was swallowed. It is retried.
- Every page now passes the axe accessibility checks: low contrast text and the primary button, buttons
  and sliders without a name, and the synthesizer's labels that were not tied to their fields. The
  memory and supersession switches say which side is on.
- Cmd+K (Ctrl+K) did not open the command palette on the Studio and the Multiverse.
- ClickHouse's own system logs were never deleted and grew by about 0.5 GB a day (6.3 GB of a 6.9 GB
  volume after 13 days, against about 1 MB of audit rows). They now expire after three days (the busy
  ones) or two weeks. An existing install keeps its old logs once, as `system.*_0` tables, which
  [docs/operations.md](docs/operations.md#disk-use-of-clickhouse) shows how to drop.
- An answer that cited its evidence as `[Evidence: n4]` or `[n3, n5]`, as real models often do, came
  back with no citations. Both forms are read now.

### Added
- `/health` reports `clickhouse` and `postgres`, and a `status` of `ok`, `degraded` or `down`.
- Audit list and event responses carry `complete` and `source`.
- A test rig (`backend/tests/rig`) for browser, load and restart tests, Playwright journeys, and a
  check of every Studio API call against the OpenAPI file.

### Changed
- `backend/uv.lock` is regenerated and matches `pyproject.toml` again.
- Docker images and CI use Node 24. Dependency updates: FastAPI 0.162, Uvicorn 0.54, the Neo4j driver 6.4,
  Next.js 16.4, React 19.3, framer-motion 14, ESLint 10 and others.

## [0.5.0] - 2026-11-08

Identity and governance, a learning loop, federation, fast memory paths, robotics,
fine-tuning and a Lite mode. Upgrading needs a data migration: see
[docs/migrating-to-0.5.md](docs/migrating-to-0.5.md).

### Breaking changes
- Authentication is always on and JWT is removed. Use API keys (`sk-` for users,
  `ss-` for service accounts). `SPAIDER_INSECURE_DEV` opts out for local use.
- Organizations, workspaces, users, groups and roles now live in Neo4j. Agent
  records and API key hashes moved there from Redis.
- `?token=` on WebSocket and event-stream URLs is replaced by single-use tickets.
- `/swarm/connections*`, `/agents/connect`, `/agents/links` and `/agents/link` are
  replaced by federation grants.
- Node ids are unique per knowledge base. `DELETE /node/{id}` takes `agent_id` when
  the key has no default KB.
- `docker compose up` needs the `lite` or `full` profile. Compose publishes ports on
  loopback only, Redis needs a password, Kong's admin API is not published, and
  images run as uid 10001.
- Python SDK 0.2.0 removes `create_swarm_connection`.

### Added
- Short-term memory: `POST /episodes`, `POST /recall`, MCP `spaider.remember` and
  `spaider.recall`, with no LLM call, plus idempotency keys and spatial search.
- Bi-temporal edges and `as_of` queries.
- One `IngestPipeline` for every ingest path, with a job queue when Kafka is absent.
- Learning loop: `[nK]` citations, `query_id`, feedback where the latest verdict
  wins, co-activation links and a per-KB `RecallRanker`.
- A ten-pass sleep cycle under a per-KB lease, with lessons, on-demand skills and
  compaction, and MCP `spaider.sleep_report`, `spaider.compact` and resources.
- Federation grants with scope, expiry and approval, enforced inside the Cypher, and
  Knowledge Pull Requests with overlap-safe revert.
- Fine-tuning through OpenAI, Together and Tinker, a `ModelVersion` registry and a
  server-side evaluation gate. Adapters are verified only against reconstructed
  API fixtures.
- `spaider-edge` 0.1.0 for on-device memory and `spaider-ros2` 0.1.0. ROS 2 and
  LeRobot are tested only with fakes.
- CLI 0.2.0 with eight client installers, `@spaider/client` 0.1.0, MCP over stdio,
  and Studio pages for sign-in, members, sharing, learning and training.
- GDPR purge across graph, episodes, connector state, datasets and model artifacts.
- `benchmarks/latency`, a deterministic robotics simulation and runners for
  LongMemEval, LoCoMo and MemoryAgentBench-style datasets.

### Changed
- The entity resolver uses the full-text index, so its cost follows the batch and
  not the size of the graph.
- Clearance applies to every read path, including traversal and exports. Answers
  use the lower of the caller's and the KB's clearance.
- Queries have a deadline and return 504 past it. `LLM_FAST_MODEL` serves routing
  and background work.

### Fixed
- Two facts from one document could supersede each other.
- Orphan pruning never matched because it compared dates with an integer.
- Node energy never decayed below 1.0.
- Fusion rewrote knowledge edges as `RELATED_TO`, which retrieval ignores.
- The streaming ingest route dropped FACT nodes and skipped supersession.
- `feedback` and `system_settings` opened a new Neo4j driver on every call.
- Dataset generation and download used different directories.

### Security
- Connectors check every URL hop, DSN and stdio command against private networks
  and pin connections to the checked address.
- Raw Cypher is limited by an allow-list to knowledge labels and is dev-only once an
  instance has more than one organization.
- Connector secrets are bound to their owner with AES-GCM associated data.
- Rate limiting and security headers are on, and the default Neo4j password is
  refused outside development.

## [0.4.0] - 2026-09-30

Faster ingestion, a fixed MCP server, and a full dependency refresh.

### Fixed
- MCP server was fully down on 0.3.1: `tools/list` crashed with
  `_on_list_tools() takes 1 positional argument but 2 were given`. The mcp 2.2.0
  SDK invokes the handler as `(context, params)`; the handler now matches, and a
  regression test drives the real two-argument dispatch so it cannot silently
  break again.
- Ingestion no longer accumulates duplicate entities: the ingest path built a
  fresh, uninitialized `GraphService` whose `vector_index_available` stayed
  False, so semantic entity-merge was silently skipped on every ingest. It now
  reuses the initialized singleton, so cosine dedup runs as intended.

### Changed
- Ingestion latency cut substantially (measured ~32s to ~13s on a 10-node /
  17-edge document with supersession enabled). Supersession is a consolidation
  function, not perception: it no longer runs inline on the write path (it is
  scheduled fire-and-forget after the response) and its internal per-edge LLM
  passes now run concurrently instead of serially.

### Dependencies
- Backend: `uvicorn[standard]` 0.52.4 to 0.53.0, `neo4j` 6.3.0 to 6.3.1.
- Frontend: `next` to 16.3.5, `react`/`react-dom` to 19.3, `three` to 0.186,
  `zustand` to 5.0.15, `lucide-react` 0.x to 1.45, `typescript` 5 to 7,
  `eslint` 9 to 10, `eslint-config-next` to 16.3.5, and **Tailwind CSS 3 to 4**
  (migrated to the CSS-first `@import "tailwindcss"` + `@tailwindcss/postcss`
  setup, reusing the existing theme via `@config`).
- CI: `actions/setup-python` and `actions/setup-node` to v7,
  `dorny/paths-filter` to 4.0.3.

## [0.3.1] - 2026-09-27

Security patch. Closes broken access control and namespace-isolation gaps on
the REST API. These only affect deployments that run with
`REQUIRE_API_KEY_AUTH=true` (multi-tenant / network-exposed); single-tenant
local deployments with auth off are unchanged. Upgrading is strongly
recommended for any shared deployment.

### Security
- Agent management routes now enforce authentication and ownership. Listing all
  agents, rotating an agent's API key, deleting an agent (and its graph),
  updating an agent, exporting/importing a graph, wiping episodic memory, and
  every per-agent config toggle previously ran with no auth even when
  `REQUIRE_API_KEY_AUTH=true`. They now require a valid key, and a non-admin key
  may act only on its own namespace (admins may act across namespaces).
- Raw Cypher (`POST /query/cypher`) is now admin-only and runs inside a Neo4j
  read transaction. A non-admin key can no longer read another agent's subgraph
  by embedding its UUID in a raw query, and writes smuggled past the keyword
  filter (for example via APOC procedures) are rejected by the database rather
  than executed. The write-keyword filter also now blocks `CALL` and `LOAD CSV`.
- Graph traversal (`POST /query/traverse`) is scoped to the caller's namespace,
  closing the previously acknowledged IDOR on `start_node_id`.
- Node deletion (`DELETE /nodes/{id}`) no longer trusts the spoofable
  `X-Agent-Permission` header. It requires an admin API key, and the audit entry
  records the authenticated identity.
- Ingestion, feedback, and global system-settings routes now require
  authentication; write routes are scoped to the caller's namespace so a valid
  key cannot poison another agent's graph or synaptic weights.
- Analytics, graph, replay, and synthesize routes now require authentication and
  are scoped to the caller's namespace. Per-agent reads (graph pages, clusters,
  stats, analytics, replay workflows/events, dataset export/DPO) are self-only
  for non-admins; inherently fleet-wide views (the multiverse graph, top-agents,
  full-multiverse export, swarm worker health and live-log) are admin-only.
  Dataset download is scoped to the caller's own dataset directory and rejects
  path traversal.
- Swarm connection revoke now checks participation: a non-admin may only revoke
  a connection it is the source or target of (previously any authenticated
  caller could revoke any connection by id).
- WebSocket (`/ws/{agent_id}`) and the swarm SSE live-log now authenticate via a
  `?token=` API key (browsers cannot set handshake headers): the WS key must own
  the requested stream or be admin; the SSE log is admin-only.
- Node deletion, ingestion connectors, and system-settings reads now require a
  valid key rather than being anonymous.
- Deleting an agent now revokes all of its API keys, removing dangling
  credentials that could still authenticate against an orphaned namespace.
- Privilege escalation via agent creation/update is closed: only an admin key
  may grant the `admin` permission. The first admin must be provisioned
  out-of-band (`backend/scripts/bootstrap_admin.py`).
- The backend logs a loud warning at startup when `REQUIRE_API_KEY_AUTH` is off.

## [0.3.0] - 2026-07-04

Vision: agents can now remember what is in images. Plus contradiction-safety
robustness and MCP 2.x compatibility.

### Added
- Vision ingest. A vision-capable model reads an image (documents, charts,
  diagrams, screenshots, photos) into a text knowledge graph, then the same
  resolve, embed, write and retrieve pipeline as text runs unchanged. New
  `POST /ingest/image` endpoint and an Image tab in the Studio ingest panel
  (drop or browse, live preview, animated graph pop-in). No image embeddings or
  new index: the image becomes text nodes, so retrieval is cross-modal by
  construction.

### Changed
- MCP server migrated to the mcp 2.x SDK. The `@server.list_tools()` /
  `@server.call_tool()` decorators removed in mcp 2.0 are replaced by
  constructor callbacks; the `mcp` dependency is unpinned to `>=2.0.0,<3.0.0`.
  The Streamable HTTP transport is unchanged.

### Fixed
- Per-agent config toggles (Synaptic Memory, Hibernation cadence, Supersession)
  no longer fail on an agent that lacks a SystemAgent node: the node is now
  created on demand (MERGE) instead of returning 404.
- The backend (`/health`, FastAPI) and the Studio Settings page now report the
  correct version.

## [0.2.0] - 2026-07-03

Cognitive memory tiers: every agent can be configured as a long-term archive or
a consolidating working memory, with contradiction resolution and measured
continual learning.

### Added
- Per-agent memory tiers. Three independent switches on each agent card:
  Synaptic Memory (Hebbian reinforcement plus decay on the graph edges),
  Supersede updates (Archive keeps the full history, Working keeps only the
  current state), and Hibernation cadence (scheduled consolidation). New
  endpoints `GET/POST /agents/{id}/supersession` join the existing memory-mode
  and consolidation controls.
- Ingest-time contradiction and update resolution (supersession). A current
  state fact that updates a functional attribute (a new CEO, a moved
  headquarters) supersedes the prior fact, so retrieval returns the current
  value instead of both. A state-versus-event gate leaves events untouched: it
  fires zero false updates on a real 83-fact business corpus while lifting
  current-state accuracy from 0 to 100% on genuine updates (95% CI excludes 0).
  Off by default (Archive).
- Continual-learning benchmarks. GEM-style forgetting and knowledge-transfer
  metrics with a task-sequence runner and bootstrapped confidence intervals, so
  the memory system's retention and transfer are measurable.

### Changed
- Benchmarks reorganized into `benchmarks/continual/` (task sequences, runner,
  metrics) and `benchmarks/reports/` (comparison scorecards); continual-learning
  models moved from dataclasses to pydantic.

## [0.1.0] - 2026-06-17

Initial public release.

### Added
- MCP-native knowledge-graph memory backend (FastAPI, Neo4j, Kafka, Redis,
  Postgres, ClickHouse): ingest unstructured text, extract entities and
  relationships, answer questions grounded in the graph.
- Hybrid retrieval: dense vector search plus keyword full-text search fused
  with reciprocal-rank fusion, an agentic retrieve-verify loop, and concise
  direct answers for factoid questions.
- Cognitive memory layer: ACT-R energy decay with retrieval-based
  consolidation, Hebbian edge feedback (`spaider.feedback`), and scheduled
  graph consolidation (orphan pruning, duplicate fusion).
- Verbatim fact preservation: every ingested text is kept as a FACT node,
  including texts the extractor finds no entities in, so literal values are
  never lost.
- `spaider` CLI: one-command `init` wizard (Docker check, provider key
  validation, secret generation, stack startup, agent provisioning, MCP +
  skill install; re-run safe), `doctor` health audit, and agent management.
- `spaider-client` Python SDK with sync/async clients, a typed OpenAPI
  contract guard, and LangChain/LlamaIndex integrations.
- Studio web UI: 3D knowledge-graph canvas, cross-agent Multiverse view,
  agent management, training-data export, and a ClickHouse-backed audit log
  of every ingest and query.
- Training-data export: ChatML (SFT) streaming export and DPO preference
  pairs labeled by the graph's own usage signal (RLHG), via UI, REST, and CLI.
- Connector framework (upload, URL, SQL, MCP) with incremental sync state and
  a Kafka dead-letter queue.
- Public vanilla-vs-with-memory benchmark suite: independent LLM judge,
  multi-sweep runs, bootstrapped confidence intervals, published scorecards.
- CI/CD: consolidated path-filtered CI workflow, grouped release workflows
  with PyPI trusted publishing (OIDC) and GHCR container images, weekly
  dependabot with majors isolated, coverage reporting to Codecov.

[Unreleased]: https://github.com/Spaider-studio/spaider/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Spaider-studio/spaider/releases/tag/v0.1.0
