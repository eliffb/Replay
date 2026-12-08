# ADR-009: Replay Modes and What is Recorded

## Status
Accepted

## Context
"Replay" can mean two different things: show again what happened, or find out
what a changed agent would do. A third wish is to try the new version for real.
Mixing them gives tests that call real services, or "replays" that quietly
differ from the original.

## Decision

| Mode | Model | Tools | Writes | Command |
|---|---|---|---|---|
| Playback | recorded | recorded | none | `replay playback` |
| Re-execution | real or mock | recorded results | none | `replay rerun` |
| Live | real | real, writes need approval | a new run | `replay rerun --live` |

- **A recording is the run's definition and its events.** No separate table:
  a second copy could disagree with the log. The events gained what was
  missing: request, agent and prompt hashes, provider, each tool's declared
  risk, idempotency and reconcile, error class and duration.
- **Playback drives the real agent loop.** Model, tools, clock and retry times
  come from the recording, and each event produced must equal the recorded one
  (duration aside). Anything else is an error. Runs recorded before this are
  refused.
- **Hashes are over sorted JSON**, because jsonb does not keep key order.
- **Re-execution never executes a tool.** Results are found by tool name and
  arguments. An unrecorded call ends the re-execution; no result is invented.
- **A diff compares behaviour** (calls, results, answers, end), not requests:
  after a prompt change every request differs.
- **Live is an ordinary run**, so leases, claims and the log apply. Write and
  destructive tools need approval whatever the original definition said.
- **Generated tests** hold a scrubbed fixture with editable expectations, and
  may point to the agent's definition file so that changes to it are tested.
  A run that did not succeed gets the expectation "succeeds".

## Consequences
- Playback proves that the engine treats a history as it did then. It says
  nothing about what the model would answer today.
- A change to what the engine writes (a message format, an event field) makes
  old fixtures diverge. That is detected, not repaired; regenerate them.
- Re-execution stops at the first new call, so a version that legitimately
  uses another tool needs a new recording.
- The model may be nondeterministic: exact match suits the mock, not a real
  model. Use regex, schema or tool sequence there.
- An LLM judge is available as a scorer but is not part of generated tests.
- Fixtures contain prompts and results. Scrubbing removes recognisable secrets
  only.
