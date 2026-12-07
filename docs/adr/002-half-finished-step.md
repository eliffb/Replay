# ADR-002: Resuming a Half-Finished Step

## Status
Accepted. The tool rule is superseded by
[ADR-006](006-tool-lifecycle-and-unknown.md).

## Context
A worker can die between any two events. The dangerous gaps are those where an
outside action happened, or may have happened, but its result was not recorded:

1. `LlmRequested` exists, `LlmResponded` does not.
2. `ToolRequested` exists, `ToolResulted` does not.

## Options
1. Fail every interrupted run: safe, but then nothing is durable.
2. Restart the whole step or run: repeats side effects.
3. Continue from the last recorded event, with a rule per gap.

## Decision
Option 3. The loop derives its next action from the folded state.

- **LLM gap:** send the *recorded* request again; no second `LlmRequested` is
  written. An LLM call has no side effect. We accept paying for it twice.
- **Tool gap, idempotent tool:** run it again.
- **Tool gap, non-idempotent tool:** do not run it; fail the run with
  `ToolOutcomeUnknown`.

## Consequences
- The second answer may differ from the lost one. Only recorded answers count.
- Tokens of a lost answer are not counted in `total_tokens`, so real usage can
  be higher than recorded.
- Failing on an unknown outcome is deliberately blunt. Week 5 replaces it with
  `tool_executions`, an `UNKNOWN` state, reconciliation and human approval.
- Safety relies on each tool declaring `idempotent` truthfully.
