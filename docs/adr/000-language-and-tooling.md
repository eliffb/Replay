# ADR-000: Language and Tooling Choices

## Status
Accepted

## Context
Replay is a durable, replayable AI agent execution engine built solo, with a
small budget and limited AI assistance. The core must be written and
understood line by line, so tooling should be transparent and cheap.

## Decision
- Python 3.12 + asyncio + FastAPI: fastest path given existing experience and
  the best agent/MCP ecosystem. A Go worker rewrite stays optional (weeks 13-14).
- PostgreSQL as the source of truth, accessed with psycopg 3 and plain SQL (no
  ORM) for full control over transactions and row locks.
- Plain SQL migration files in `migrations/` with a small runner
  (`replay.migrate`), instead of Alembic: transparent and easy to explain.
- uv for dependency management; ruff, mypy (strict-ish) and pytest in CI.
- Redis is added in week 4 for dispatch only, never as a source of truth.
- Non-deterministic inputs go through `Clock` and `IdGen`; direct
  `datetime.now()` / `uuid4()` calls are banned by a ruff rule.
- Tests use testcontainers (real Postgres) rather than mocks.

## Consequences
- Fast iteration and good test ergonomics.
- More hand-written SQL than an ORM; accepted as a learning goal.
- Python concurrency limits may show up in the week-10 benchmark; revisit then.
