# ADR-006: Tool Lifecycle, Unknown Outcomes, Permissions and Approval

## Status
Accepted. Permissions and approval added in week 6 (second part).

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
- Supersedes the tool rule of [ADR-002](002-half-finished-step.md).

# Permissions and human approval

## Context
What the model asks for is untrusted input: text it has read (a web page, a
document, a tool result) can steer it. Some calls must not happen without a
person, and a person may take hours.

## Options
1. Each tool checks permission itself. Rules scatter, and a new tool can forget.
2. One policy function in front of every call.

For waiting:

1. The worker waits in memory. The question is lost with the process, and a
   worker and its lease are held for hours.
2. The question is an event; the run stops and any worker continues it later.

## Decision
Option 2 for both.

- `tools.policy.evaluate(allowed_tools, approval_risks, tool, risk)` is pure and
  returns `allow`, `deny` or `require_approval`. It does not look at the
  arguments: there are no argument rules yet.
- With an allow-list only listed tools run. Without one, only tools whose risk
  is `none` (changed in week 7: a `read` can carry data out). Risks in `approval_risks` (default: `destructive`) also
  need a person. Denied tools are not offered to the model.
- A refusal is recorded as `ToolDenied` with a reason and who refused, and the
  model gets it as an error result.
- `ApprovalRequested` moves the run to `waiting_approval`; the lease is
  released. `ApprovalDecided` (`approve`, `reject`, `mark_done`) and the wake-up
  message are written in one transaction. The `approvals` table is a view of
  these events for listing and expiry.
- An answer names the `tool_call_id` it answers. Only one answer is accepted.
- Silence is "no": the publisher rejects overdue questions (default 24 h), and a
  late "yes" is refused.
- Rejection skips the call (`on_reject: skip`) or fails the run (`fail`).
- For an unknown outcome, `approve` allows one more attempt (if that is lost
  too, we ask again); `mark_done` records that it already happened.
- Arguments in `ToolRequested`, `ApprovalRequested` and `tool_executions` are
  redacted; results are redacted and cut at 20,000 characters. The tool itself
  gets the real arguments.

## Consequences
- A waiting run holds no worker and survives restarts of all of them (I6).
- Behaviour change: an agent definition without `allowed_tools` can no longer
  use `write` or `destructive` tools. Runs created before this change are
  affected too, including ones already waiting: `approve` is then overruled by
  the policy.
- `LlmRequested` and `LlmResponded` are not redacted: they must replay exactly.
- The approver sees redacted arguments, so approves those fields unseen.
- The API has no authentication. Anyone who can reach it can approve.
- Expiry needs the publisher to be running.
- An answer that arrives while the asking worker still holds the lease is only
  picked up by the sweeper, about a minute later.

See the [threat model](../threat-model.md).

