# Changelog

All notable changes to `spaider-client` are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-23

### Added
- `IngestResult.proposal_id`. When a knowledge base reviews new statements, `status` is `pending_review` and
  nothing is stored until a person approves the proposal. Needs a server from 0.6.0.

### Fixed
- `spaider.__version__` said 0.1.0.

## [0.2.0] - 2026-11-08

### Added
- `remember`, `recall`, `feedback`, `sleep`, grants, Knowledge PRs and fine-tuning on both clients.
- `query_id` and `citations` on `QueryResult`.

### Removed
- `create_swarm_connection`. Use `request_grant`.

## [0.1.0] - 2026-05-23

Initial public release.

### Added

- Synchronous `Spaider` client and asynchronous `AsyncSpaider` client over `httpx`.
- Knowledge-graph methods: `ingest`, `query`, `traverse`, `get_graph`, `get_node`, `delete_node`.
- Fine-tuning dataset synthesis via `synthesize`.
- Swarm queries across multiple agents: `create_swarm_connection`, `swarm_query`.
- Typed exception hierarchy: `SpaiderError`, `AuthError`, `NotFoundError`, `RateLimitError`, `ValidationError`, `ServerError`.
- LangChain memory integration: `spaider.integrations.langchain.SpaiderMemory`.
- LlamaIndex integration: `spaider.integrations.llamaindex.SpaiderIndex` and `SpaiderQueryEngine`.
- PEP 561 `py.typed` marker so downstream type checkers pick up the inline type hints.

[Unreleased]: https://github.com/Spaider-studio/spaider/compare/sdk-python/v0.1.0...HEAD
[0.1.0]: https://github.com/Spaider-studio/spaider/releases/tag/sdk-python/v0.1.0
