# spaider-cli

The command-line interface for [SpAIder](https://github.com/Spaider-studio/spaider), the shared memory for coding agents that a person can review.

```bash
uv tool install spaider-cli  # or: pipx install spaider-cli
spaider init                 # without Docker on Linux and macOS, --docker with it
spaider studio               # open it in the browser, signed in
```

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which brings a fitting Python by itself, or Python 3.11 or later with [pipx](https://pipx.pypa.io).

| Command | |
|---|---|
| `spaider init` | Set everything up and connect Claude Code |
| `spaider studio` | Open the Studio, already signed in. [Guide](https://github.com/Spaider-studio/spaider/blob/main/docs/studio.md) |
| `spaider mcp install` | Connect Cursor, opencode, Codex, VS Code, Gemini CLI, Claude Desktop (Windsurf and Zed: printed snippet) |
| `spaider review` | Approve, reject and undo what agents want to remember, here or on a GitHub issue. [Guide](https://github.com/Spaider-studio/spaider/blob/main/docs/review.md) |
| `spaider review still-true` | List facts nobody used for a long time, and keep or retire them |
| `spaider import-notes` | Bring CLAUDE.md, AGENTS.md, Cursor's rules and Claude Code's notes. You approve each statement |
| `spaider ingest`, `query`, `recall` | Write and ask |
| `spaider export`, `import` | Copy or restore a knowledge base |
| `spaider up`, `down`, `status`, `logs` | Run the stack, with Docker or with `--native` |
| `spaider doctor` | Check the installation without changing it |
| `spaider model [NAME]` | Show the model that learns and answers, or change it |

`spaider --help` lists the rest.

## What it does

1. **`spaider init`**: sets up a working stack and connects Claude Code:
   - Without Docker, install Neo4j, Java, the API and the Studio into `~/.spaider/native`. With `--docker`, or inside a checkout, check Docker and use that.
   - Ask whether new statements of agents should wait for your approval.
   - Prompt for the LLM provider (OpenAI / Anthropic / Ollama) and **validate the credentials** with a live probe (Ollama needs no key; it checks the daemon is reachable). Choosing Ollama configures local embeddings too, for a no-API-key stack.
   - Generate the secrets you shouldn't have to type (database password, connector key, first-login token) and write `.env`. **Re-run safe**: existing secrets are preserved, never regenerated, so re-running never locks the stack out of its own database.
   - Start the stack and wait for `/health`.
   - Provision a `dev-${USER}` knowledge base (or `--agent <name>`), unless it exists.
   - Add the MCP server and the skill to Claude Code, with a contributor key of its own.

   - Offer to open the Studio.

   Flags: `--provider`, `--llm-key`, `--llm-base-url`, `--skip-docker`, `--skip-mcp`, `--agent`, `--native`/`--docker`, `--review`.
2. **`spaider doctor`**: read-only audit covering Docker or the native stack, `.env`, LLM key, backend `/health`, embedding-dimension consistency, the MCP + skill wiring of every client that has a SpAIder entry, and a warning for a literal key in a repo file. Exit 0 when all green/warn, 1 on a blocking failure.
3. **`spaider agent ...`**: create / list / rotate-key / delete agents against the REST API (resolves agents by name).
4. **`spaider mcp install`**: non-destructively merge SpAIder into the MCP config of one or more clients (`--for` can be repeated: `claude-code`, `cursor`, `opencode`, `codex`, `vscode`, `gemini`, `claude-desktop`, `windsurf`, `zed`; `--scope user` | `project`); each client gets its own key (a service account `mcp-<client>`, reused on later runs), a literal key only ever goes into a private file in your home folder, and the standard `spaider` skill is installed so that agents know when to use SpAIder. `spaider mcp add <client>` writes only the MCP entry. Targets the modern Streamable HTTP endpoint (`/api/v1/mcp`).

## The skill file

`spaider mcp install` also installs a **skill** (`~/.claude/skills/spaider/SKILL.md`, the only layout Claude Code loads) that tells the agent when to use SpAIder's tools and when not to.

If an older version installed SpAIder for Claude Code, its files sit where Claude Code never looked (`~/.claude/.mcp.json` and `~/.claude/skills/spaider.md`). `spaider mcp migrate` moves them to `~/.claude.json` and `skills/spaider/SKILL.md`, backing up every file it changes and keeping your keys as they are (`--dry-run` shows what would move). `spaider mcp install` does the same first. Claude Code servers are added with `claude mcp add-json`, the entry passed on stdin so the key never appears on a command line, when the `claude` binary exists and the command is not run inside a Claude Code session; otherwise, or with `--no-claude-cli`, `~/.claude.json` is edited directly. `--scope project` stores the server in Claude Code's private local scope for that repo, so the key is never in a repo file; SpAIder entries an older version put into the repo's `.mcp.json` move there, and if that file was ever in git you are told to rotate the key. `--name spaider-uni` adds a second knowledge base next to the first.

Source content is at `src/spaider_cli/skills/spaider/SKILL.md` (Apache 2.0); copy and adapt for your own tools if useful.

## Development

```bash
git clone https://github.com/Spaider-studio/spaider.git
cd spaider/cli
pip install -e ".[dev]"
pytest
```

Or from the SpAIder monorepo root:

```bash
make cli-dev    # editable install of the CLI
make cli-test   # run cli/tests/
```

## Release (maintainers only)

CI runs as the `cli-tests` job of `.github/workflows/ci.yml` (every PR + push to main that touches `cli/`); releases run from `.github/workflows/cli-release.yml` on tag push.

One-time setup before the first PyPI release:

1. Create a [PyPI account](https://pypi.org/account/register/) for the project.
2. Register a Trusted Publisher (pending publisher) for `spaider-cli`:

   - PyPI Project → Publishing → Add a new pending publisher.
   - Owner: `Spaider-studio`, repo: `spaider`, workflow: `cli-release.yml`, environment: `pypi`.
   - GitHub: Settings → Environments → Create environment named `pypi` (no protection rules needed for the first release).

3. Tag and push (CLI releases use namespaced `cli/v*` tags; plain `v*` tags release the container images instead):

   ```bash
   git tag cli/v0.1.0
   git push origin cli/v0.1.0
   ```

   The workflow builds sdist + wheel, runs `twine check`, then publishes via the OIDC trusted-publisher flow (no API tokens stored in the repo).

To rehearse without publishing, use the manual `workflow_dispatch` trigger with `dry_run: true`: it builds the artifacts but skips PyPI.

## License

Apache 2.0. See [LICENSE](https://github.com/Spaider-studio/spaider/blob/main/LICENSE).
