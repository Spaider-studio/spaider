# Installation

Every way to install SpAIder and to connect your coding agents: with or without Docker, with a model in the cloud or fully local. The short way is two commands.

```bash
uv tool install spaider-cli  # or: pipx install spaider-cli
spaider init                 # interactive setup, without Docker on Linux and macOS
spaider init --docker        # the same with Docker
spaider studio               # open it in the browser, signed in
```

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which brings a fitting Python by itself, or Python 3.11 or later with [pipx](https://pipx.pypa.io). On Windows, SpAIder needs Docker or WSL.

`spaider init` asks for your LLM provider (OpenAI, Anthropic or Ollama) and checks the key, asks whether new statements should wait for your approval, generates the database password and the other secrets, starts SpAIder, creates a knowledge base `dev-<USER>`, and connects Claude Code: the server in `~/.claude.json` and the skill in `~/.claude/skills/spaider/SKILL.md`. Claude Code gets a contributor key of its own, so [reviews](review.md) apply to it. `--review contributors` or `--review off` answers the question beforehand. Restart Claude Code and you're done. Running it again is safe: secrets and keys are kept.

Run `spaider doctor` any time for a read-only audit of the install.

**From a checkout.** Inside one, `spaider init` builds and starts that code with Docker, or with `--native` runs it as ordinary processes:

```bash
git clone https://github.com/Spaider-studio/spaider.git && cd spaider
python3 -m venv .venv && source .venv/bin/activate
pip install -e ./cli
spaider init
```

**By hand, with prebuilt images.** Pull the published containers and run the stack:

```bash
git clone https://github.com/Spaider-studio/spaider.git && cd spaider
cp .env.example .env          # defaults to local Ollama (LLM + embeddings, no key)
docker compose pull           # fetch ghcr.io/spaider-studio/spaider-* images
docker compose up -d          # latest by default; pin with SPAIDER_VERSION=<x.y.z>
```

The default compose builds the app images from source (`docker compose up --build`); the lines above pull the prebuilt images from GHCR instead.

## Without Docker

`spaider init --native` runs Neo4j and the API as ordinary processes of your user. It works on Linux with x64 and ARM, and on a Mac with an Apple processor, with Python 3.11 to 3.14. On Windows, use Docker or WSL. On a Mac with an Intel processor, use Docker.

```bash
spaider init --native        # first time
spaider up --native          # start again, for example after a restart of the machine
spaider up --native --at-login   # and at every login from now on
spaider down                 # stop, your data stays
spaider logs
```

- Everything is in `~/.spaider/native`, about 1.5 GB with an empty database. Your data is in `data`, the settings are in `.env`. Changed settings take effect with the next `spaider up --native`.
- Neo4j 5.23 comes from `dist.neo4j.org` and is checked against a fixed checksum. Java comes from a Python package, so nothing is installed system-wide.
- The libraries of the API come from PyPI in exactly the versions that this release was tested with, and are checked against their checksums, too.
- Both listen on this machine only. They need the ports 7474, 7687 and 8000.
- Inside a checkout the API runs from that code, otherwise from the release that belongs to the CLI.
- The [Studio](studio.md) is part of it, at `http://localhost:8000`. From a checkout it is built once, which needs Node 20 or later. Without Node everything else works, and `spaider studio` says what is missing.
- If you already use SpAIder with Docker, stop it first (`spaider down`), because both need the same ports. The one without Docker starts empty and has its own owner and key. `spaider init --native` keeps the key you had in `~/.spaider/config.backup-1.json`, and `spaider up` or `spaider up --native` switches to the right one. Your editor holds a key too: run `spaider mcp install` after a switch. To take everything along, with accounts, keys and reviews, follow [From Docker to no Docker](upgrading.md#from-docker-to-no-docker-and-back). For a single knowledge base, use `spaider export` before and `spaider import` after.
- `spaider up --native --at-login` starts it at every login from then on, `--no-at-login` ends that. It writes a launchd agent on macOS and a systemd user unit on Linux, and needs no administrator rights. A login starts what is installed and never updates it. `spaider status` says which it is. Without it, `spaider studio` and `spaider up` start it after a restart. For a server that a whole team uses, take Docker.

## Wire it into your coding agent

`spaider init` connects Claude Code. Any other MCP client takes one command, and you can name several at once:

```bash
spaider mcp install                                    # Claude Code (default)
spaider mcp install --for cursor --for codex --for opencode
spaider mcp add gemini                                 # the MCP entry only, no skill
spaider doctor                                         # what is connected, how the key is held, which skills are current
```

Every client gets **its own contributor key**: one service account per client (`mcp-cursor`, `mcp-codex`, ...), created once and reused on later runs, so connecting a second client never breaks the first. `--rotate-key` replaces a client's key, `--api-key` uses one key for everything, and `--rotate-agent-key` is the old behavior of rotating the agent's own key.

| Client | User scope (`--scope user`, default) | Project scope (`--scope project`) | Skills folder it reads |
|---|---|---|---|
| Claude Code | `~/.claude.json`, written with `claude mcp add-json` | private local scope, keyed by the git root | `~/.claude/skills` |
| Cursor | `~/.cursor/mcp.json` | `.cursor/mcp.json` with `${env:SPAIDER_MCP_KEY}` | `~/.agents/skills`, `~/.cursor/skills`, `~/.claude/skills` |
| opencode | `~/.config/opencode/opencode.json` | `opencode.json` with `{env:SPAIDER_MCP_KEY}` | `~/.config/opencode/skills`, `~/.claude/skills`, `~/.agents/skills` |
| Codex | `~/.codex/config.toml`, native `url` and `http_headers` | `.codex/config.toml` with `bearer_token_env_var` (trusted projects) | `~/.agents/skills` |
| VS Code | by hand (the path is not documented): `MCP: Open User Configuration` | `.vscode/mcp.json` with a password prompt | `~/.copilot/skills`, `~/.claude/skills`, `~/.agents/skills` |
| Gemini CLI | `~/.gemini/settings.json` | by hand (variables are documented only for `env`) | `~/.gemini/skills`, `~/.agents/skills` |
| Claude Desktop | its config file, through an `mcp-remote` bridge | none | none |
| Windsurf, Zed | by hand: the snippet is printed | by hand | none confirmed |

**Where the key goes.** A literal key is written only into a private file in your home folder (mode 0600), never into a file inside a repository. With `--scope project` a repo file gets a reference, and the key waits in `~/.spaider/env/<client>.env`: run `source` on it in the shell you start the client from (a client started from a launcher may not see your shell environment). The variable is `SPAIDER_MCP_KEY`, not `SPAIDER_API_KEY`, which the CLI itself reads as your login key. A bridge gets the key through its `env`, not its arguments, where the process list would show it. A file with comments is never rewritten: the exact snippet is printed instead.

**The skill.** The packaged skill is the open-standard `spaider/SKILL.md`. It goes into the fewest folders that reach every client you selected, and never twice into folders one client reads, where that can be avoided; the result says when it cannot. Older versions put guidance into `AGENTS.md` (opencode) and `.cursorrules` (Cursor, which also held the key); that block moves out once the client has the skill. The MCP server also sends the core rules as its own instructions, five lines, so a client that honors them behaves sensibly even without the skill.

## Run fully local

SpAIder is provider-agnostic end to end. **No model step is pinned to a proprietary API.** The shipped `.env.example` defaults to local [Ollama](https://ollama.com) for **both** the LLM and embeddings, so the whole stack runs offline with no API key:

```bash
ollama pull qwen3.5:9b           # LLM (or gemma4:e4b)
ollama pull embeddinggemma:300m  # embeddings (768-dim)
cp .env.example .env             # already defaults to the two models above
docker compose up -d
```

Pair it with [OpenCode](https://opencode.ai) (which also runs on Ollama) for a 100% self-hosted agent + memory stack. Switch any step to OpenAI/Anthropic by uncommenting the cloud block in `.env`. One caveat: `EMBEDDING_DIMENSIONS` must match your embedder (Ollama `embeddinggemma` = 768, OpenAI `text-embedding-3-small` = 1536) and be set **before the first ingest** (it sizes the Neo4j vector index). See [docs/opencode.md](opencode.md) for the OpenCode walkthrough.

<details>
<summary><b>Manual install</b> (advanced)</summary>

```bash
git clone https://github.com/Spaider-studio/spaider.git
cd spaider
make setup                   # copies .env.example → .env
```

Edit `.env` and fill in your secrets:

```bash
LLM_API_KEY=sk-your-key-here
NEO4J_PASSWORD=choose-a-strong-password
SPAIDER_BOOTSTRAP_TOKEN=$(python -c "import secrets; print(secrets.token_hex(32))")
CONNECTOR_SECRET_KEY=$(python -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())")
```

Bring up the stack and wire MCP by hand:

```bash
make dev          # development with hot reload   (make prod for production)
scripts/dev/setup_mcp_dev_agent.sh
# copy the printed JSON block into ~/.claude.json under mcpServers,
# or, for one repo only, run `spaider mcp install --scope project` inside it
# (private to you; a repo's .mcp.json would put the key in a file meant to be committed.
#  Do not paste the key into a `claude mcp add-json '<json>'` argument either: command
#  lines are visible to other users. Claude Code does not read ~/.claude/.mcp.json)
```

(`spaider init` does all of the above in one command.)

</details>


### Coding clients on local models

Ollama is a model runtime, not an MCP client, so SpAIder needs no adapter for it. `ollama launch claude` and `ollama launch opencode` (Ollama 0.15 or later, a context of at least 64000 tokens) run those clients on a local model, and the SpAIder setup in them works unchanged. Small local models are worse at deciding on their own when to use memory, which is why the rules the MCP server sends (and, later, hooks) matter more there.

## Running only Neo4j and the API

Set `COMPOSE_PROFILES=lite` in `.env` for the Lite profile. Key-value, job and audit features then run in-process and in Neo4j, so Kafka, Redis, Postgres and ClickHouse are not needed.

## Use SpAIder in Claude Code

Once `spaider init` completes:

1. Restart Claude Code so it picks up the server in `~/.claude.json` and the new `~/.claude/skills/spaider/SKILL.md` skill. If an older version put them in `~/.claude/.mcp.json` and `~/.claude/skills/spaider.md`, run `spaider mcp migrate` once: Claude Code never read those files.
2. In a fresh session, ask Claude *"what do you remember about this project?"*. It should reach for `spaider.list_recent` and `spaider.query` on its own.
3. Capture non-obvious learnings via `spaider.ingest_fact`. The skill file documents when each tool is appropriate, the feedback protocol (`spaider.feedback`), and how to fail gracefully when the backend is down.

The skill tells the agent when to use which tool. Source: [`SKILL.md`](../cli/src/spaider_cli/skills/spaider/SKILL.md), free to copy and adapt for other AI tools.

## Python SDK

```bash
pip install spaider-client
```

```python
from spaider import Spaider

sp = Spaider(api_key="sk-...", agent_id="my-agent")
sp.ingest("Priya Nair is the CEO of Zephyr Robotics.")
answer = sp.query("Who runs Zephyr Robotics?")
print(answer.text, answer.subgraph.nodes)

# Fine-tuning dataset export
sp.synthesize(strategy="reasoning", max_samples=1000).save("training.jsonl")
```

An async client (`AsyncSpaider`) and **LangChain** / **LlamaIndex** memory adapters ship in the same package. See [`sdk/python/README.md`](../sdk/python/README.md) for full SDK documentation.
