# ADR-006: Tool Lifecycle, Unknown Outcomes and Retries

## Status
Accepted (permissions and human approval follow in week 6)

## Context
A worker can die after a tool's side effect happened and before the result was
recorded. No protocol closes that window: the effect and our database cannot be
committed together. Failures of the LLM and of tools also need a bounded way to
be tried again.

## Options
1. Run an interrupted call again. Simple, and it charges the customer twice.
2. Never run it again, fail the run. Safe, but throws away recoverable work.
3. Record that the call is about to run, and when that record is left over,
   decide per tool.

## Decision
Option 3.

- `tool_executions` has one row per started call, keyed by
  `sha256(run_id, step_no, tool_call_id)`. The row is claimed (`RUNNING`, with
  the lease's fencing token) before the tool runs, and finished in the same
  transaction as `ToolResulted`.
- A `RUNNING` row found by a new claimer becomes `UNKNOWN`. Then:
  1. idempotent tool: run again with the same key;
  2. else a `reconcile` function: ask it; record the result, or run if the call
     did not happen;
  3. else: `ApprovalRequested`, the run waits (`waiting_approval`).
- A timeout or an unexpected error of a non-idempotent tool is also unknown.
- `RetryableToolError` means "refused, nothing happened": retried.
- Retries are durable, not a sleep in the worker: `RetryScheduled` records the
  chosen time (exponential backoff, full jitter, `Retry-After` as a floor), the
  outbox message carries `available_at`, and the worker is free meanwhile.
- After `max_attempts` the run is `dead` and listed in `dead_letters`. So is a
  run claimed 5 times without a new event, and a run with unreadable history.
- LLM calls are rate limited by a Redis token bucket that fails open.

## Consequences
- A side effect is never repeated blindly (I2). It is not "exactly once": some
  calls end up waiting for a human, and a tool that lies about `idempotent` or
  whose `reconcile` is stale can still be run twice.
- `reconcile` must be right even while the original call is still in flight; a
  slow external service can answer "not found" just before the effect lands.
- Claiming costs one extra transaction per tool call.
- Runs interrupted before this change have no row, so their open call is
  treated as never started. All tools that existed then were idempotent.
- A `waiting_approval` run cannot be resolved until week 6.
- Supersedes the tool rule of [ADR-002](002-half-finished-step.md).
