# SpAIder

<p align="center">
  <a href="https://github.com/Spaider-studio/spaider/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Spaider-studio/spaider/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="MCP-native" src="https://img.shields.io/badge/MCP-native-violet">
  <img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue">
</p>

**Shared memory for coding agents that a person can review.** Your agents write down what they learn about a codebase. You approve it, replace what is outdated, and undo what was wrong. Open source, self-hosted, and works with any MCP client.

<p align="center">
  <img src="docs/images/review.webp" alt="The Reviews page: an agent proposes that the shop is deployed with Fly.io instead of Heroku. The older sentence that it contradicts is ticked, and Accept would replace it." width="100%">
</p>

## Why SpAIder

A team works with Claude Code, Cursor and others. Each agent learns things: how to deploy, which library was dropped, why a workaround exists. That knowledge ends up in separate files nobody reviews, and agents keep following it after it stopped being true.

- **Nothing is believed unseen.** New statements can wait for approval, in the Studio, on the command line or as comments on a GitHub issue. [How reviews work](docs/review.md)
- **Outdated means gone.** A replaced fact is withheld from answers, recall, the graph, saved answers and training exports, and its history stays readable by date.
- **Decisions can be undone.** Undoing an approval takes back everything it changed.
- **Answers show their sources.** Every claim links back to the statement it came from, with when it was written, by whom, and who approved it. What a model only knows from elsewhere is not an answer.
- **Keys stay out.** A text with an API key, a private key or a password is refused before it is stored.
- **It stays yours.** Self-hosted, with or without Docker. One memory for nine clients, a key for each, roles and clearance levels. Runs fully local with Ollama.

## Quickstart

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which brings a fitting Python by itself, or Python 3.11 or later with [pipx](https://pipx.pypa.io). Docker is optional on Linux and on a Mac with an Apple processor.

```bash
uv tool install spaider-cli     # or: pipx install spaider-cli
spaider init
```

`spaider init` asks for your LLM provider (OpenAI, Anthropic or local Ollama) and whether new statements should wait for you, starts SpAIder, creates your first knowledge base and connects Claude Code. Then open the Studio, already signed in:

```bash
spaider studio
```

There you see what your agents want to remember, and decide. The same works in the terminal:

```bash
spaider review list
spaider review accept 3f2a
spaider review accept 3f2a --replaces "We deploy with Heroku."
spaider review undo 3f2a
```

Something off? Run `spaider doctor`. For other setups, see [installation](docs/installation.md).

## Connect your agents

```bash
spaider mcp install --for cursor --for codex
```

Works with `claude-code`, `claude-desktop`, `cursor`, `windsurf`, `vscode`, `zed`, `opencode`, `codex` and `gemini`. Each client gets its own key, so you can see who wrote what and revoke one without touching the others.

## How people use it

- **Several agents, one memory.** Claude Code learns how your team deploys, and Cursor knows it too.
  Both use the same knowledge base, each with its own key.
- **A decision changes.** "We use Fly.io instead of Heroku" waits for you. Accept it, name what it replaces, and no
  agent is given the old fact as current any more. One undo brings it back.
- **Separate areas.** Work, studies and private life each have a knowledge base and a key that opens only that one.

[Follow the three examples step by step](docs/use-cases.md).

## What you get

| | |
|---|---|
| **Memory** | Knowledge graph, raw notes and consolidation. [How it works](docs/architecture.md) |
| **Review** | Proposals, disputes, undo, GitHub. [Guide](docs/review.md) |
| **Studio** | Decide reviews, browse the graph, manage members and sharing in the browser. [Guide](docs/studio.md) |
| **Clients** | [Python](sdk/python/README.md), [TypeScript](sdk/typescript/README.md), [REST](docs/api.md), MCP and the [CLI](cli/README.md) |

Experimental, and not where the work goes right now: [on-device memory for robots](sdk/edge/README.md) with a [ROS 2 bridge](sdk/ros2/README.md) (tested with a simulated ROS 2 only), and [training-data export](docs/finetuning-export.md).

## What is proven, and what is not

- That retired and deleted facts stay gone, and who may retire them, is covered by [tests](backend/tests/core) against a real Neo4j. There is no independent benchmark of it yet.
- SpAIder does not answer questions better than its competitors. On private data a model can't already know (16 questions), `gpt-4o-mini` alone scores **0.00** and with SpAIder **0.96** (95% CI 0.89 to 1.00, judged by `gpt-4o`, measured on 0.5.0). In earlier head-to-head tests it was statistically tied with two of them.
- For one coding agent, SpAIder is no better than a file of notes. In 11 tasks that depend on an earlier decision, the agent solved none with only the code, 10 with 2,700 notes in SpAIder, and 11 with the same notes in one file that it can search. Several agents or people with one memory are not tested yet.

Methods and full results: [benchmarks](docs/benchmarks.md).

## More

[All documentation](docs/README.md) · [Upgrading](docs/upgrading.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Backend and Studio are AGPL-3.0, the CLI and SDKs Apache-2.0. If your company cannot use AGPL software, [talk to us](docs/licensing.md).
