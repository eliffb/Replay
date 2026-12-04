# ADR-003: Scope of Event Sourcing (Hybrid Model and Snapshots)

## Status
Accepted

## Context
Run history must be complete for resume and replay, while listing and claiming
runs must stay simple and fast.

## Options
1. Only events; derive everything on read. One source, but every list query
   folds many histories.
2. Only state tables. Simple, but history is lost.
3. Hybrid: append-only events plus current-state tables.

## Decision
Option 3, for runs only (no event sourcing elsewhere).

- `events` is the source of truth. `core/fold.py` rebuilds `RunState` from it.
- `runs.status` and `steps` are derived data, written in the **same
  transaction** as the event.
- A snapshot of `RunState` is stored every 10 events. It is a cache: if its
  `state_version` is old or it cannot be parsed, all events are folded instead.
- Single worker, enforced with a Postgres advisory lock, until leases (week 4).
  *Superseded by [ADR-004](004-run-queue-and-leases.md): leases and fencing
  tokens.*

## Consequences
- Fast status queries without folding.
- Two representations that must agree; guarded by the transaction and tests.
- Changing `RunState` requires bumping `STATE_VERSION`.
- Old events must stay readable; event changes need `schema_version` handling.
- `LlmRequested` stores the full message list, so storage grows roughly with
  the square of the step count. Revisit after the week 10 measurements.
