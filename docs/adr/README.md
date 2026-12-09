# Architecture decision records

Each record states the situation, the decision, what was rejected and why, and
what it costs.

| ADR | Decision |
|---|---|
| [000](000-language-and-tooling.md) | Python and asyncio, FastAPI, PostgreSQL with plain SQL, Redis for dispatch only |
| [001](001-sequence-generation.md) | How `seq` is assigned without gaps under parallel writers |
| [002](002-half-finished-step.md) | What a worker does with a step it finds half done |
| [003](003-event-sourcing-scope.md) | Events as the truth, tables as a cache, snapshots |
| [004](004-run-queue-and-leases.md) | Redis Streams for the queue, Postgres leases and fencing for ownership |
| [005](005-transactional-outbox.md) | A run and its queue message are written in one transaction |
| [006](006-tool-lifecycle-and-unknown.md) | Tool calls, the unknown outcome, permissions and approval |
| [007](007-mcp-adapter.md) | MCP tools as an adapter behind the same rules |
| [008](008-observability.md) | One run is one trace; spans and metrics carry no content |
| [009](009-replay-modes.md) | Playback, re-execution and live; what must be recorded |
| [010](010-worker-concurrency.md) | Several runs per worker process; a pooled API |
| [011](011-sdk-and-panel.md) | An SDK over the HTTP API; a read-only panel |
| [012](012-container-image-and-compose.md) | A non-root two-stage image; the production compose file |
| [013](013-provider-adapters.md) | One adapter per model provider, chosen by a factory |

| [014](014-api-token-and-https.md) | One shared API token; HTTPS through Caddy |

The [threat model](../threat-model.md) lists what is defended and what is not.
