# ADR-008: Traces and Metrics

## Status
Accepted

## Context
One run is worked on by several processes, over seconds or days: workers, a
retry, a human answering, a takeover after a crash. Logs of one process cannot
show that. Telemetry must not become a second copy of prompts and secrets, and
the engine must work without it.

## Decision
- OpenTelemetry. The code uses only the API; the SDK is installed when
  `OTEL_EXPORTER_OTLP_ENDPOINT` is set.
- One run is one trace. Its W3C `traceparent` is stored in `runs.traceparent`,
  which decides the trace: `worker --once` reads no message. A run created
  without telemetry gets its trace at the first claim.
- A copy goes into the outbox row and the Redis message. The publisher writes
  an `outbox.publish` span lasting from when the message was due until it was
  sent, and the worker's `run.work` hangs below it. A message naming another
  trace is ignored.
- Spans: `run.create`, `run.work` per claim, `lease.acquire` or
  `lease.takeover` (names the previous worker), `step N`, `chat <model>`,
  `execute_tool <name>`, `approval.decided`. LLM and tool attributes follow the
  OTel GenAI conventions, which are still marked as in development.
- A takeover is a claim of a lease that was never released
  (`leases.released`).
- No content: no prompts, arguments, results, error messages or names of
  people. A failure carries its exception type.
- No unbounded labels: never a run id. Tool names are registered ones only
  (others are refused before running), model names are capped at 20.
- Counters are incremented in long-running processes (worker, publisher). The
  publisher samples system state (outbox, dead letters, approvals) from
  Postgres.
- Cost is tokens times prices from `REPLAY_PRICES`. No price list ships with
  the engine.
- Collector, Tempo, Prometheus and Grafana run in the `obs` compose profile,
  reachable from this machine only.

## Consequences
- A killed worker loses what it had not sent: its open spans never arrive, and
  tokens of its last seconds are missing from the metrics. The trace still
  shows that it was replaced. The event log, not telemetry, is the record.
- The cost panel is an estimate, not a bill.
- Graphs of increases miss the first value of a series that appears already
  above zero (for example the first call of a new model).
- With the endpoint set and no collector, exporters log warnings and a CLI
  command can take some seconds longer to exit.
- FastAPI traces HTTP requests by itself once the SDK is installed (route,
  method, status; no bodies).
