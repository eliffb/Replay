# Replay

Replay is a durable and replayable execution engine for AI agents.

The project focuses on building reliable AI applications through concepts
from backend engineering and distributed systems.

## Project Goals

- Durable execution state and append-only event history
- Reliable tool execution and idempotency
- Worker coordination using leases and fencing tokens
- Replayable execution with deterministic playback
- Fault-tolerant execution and recovery
- Observability and testing of distributed behavior

## Technology Stack

- Python 3.12 and asyncio
- FastAPI
- PostgreSQL
- Redis Streams
- Docker Compose
- OpenTelemetry, Prometheus and Grafana
- pytest and Hypothesis

## Project Status

This project is under active development.

The implementation follows a milestone-based development plan.
Features will be documented as they are implemented and tested.

## Quick Start

```bash
docker compose --profile core --profile queue --profile ai up -d --build
uv run replay db migrate
uv run replay publisher &   # outbox -> Redis
uv run replay worker &      # Redis -> runs (start as many as you like)
uv run replay runs create "say hello" --model single_tool
uv run replay runs list
```

`uv run replay worker --once` works through Postgres directly, without Redis.
`uv run replay dlq list` shows runs the engine gave up on;
`uv run replay dlq requeue <id>` gives one another chance.

`.env.example` lists the settings; the API (`uvicorn replay.main:app`) needs a
`.env` copied from it.

## Kill test

`uv run pytest -m chaos -s` kills real worker processes 100 times at random
points while they call a payment tool (it can be asked whether it charged) and
an e-mail tool (it cannot). Result of one run (seed 1, 100 kills, 53 runs):

| Tool | Run ended | Side effects | Runs |
|---|---|---:|---:|
| payment | succeeded | 1 | 22 |
| e-mail | succeeded | 1 | 14 |
| e-mail | waiting for a human | 1 | 11 |
| e-mail | waiting for a human | 0 | 6 |

No side effect happened twice. This is not exactly-once: when nobody can tell
whether a call happened, the run stops and asks
([ADR-006](docs/adr/006-tool-lifecycle-and-unknown.md)).

## License

This project is licensed under the MIT License.
See the [LICENSE](LICENSE) file for details.
