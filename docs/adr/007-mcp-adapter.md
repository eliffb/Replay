# ADR-007: MCP as an Adapter

## Status
Accepted

## Context
MCP is a common way to offer tools to agents. The engine already has a tool
lifecycle with claims, permissions, approval and an event log (ADR-006). An MCP
server is code we did not write, and what it says reaches the model.

## Options
1. Build the engine around MCP: tool calls go to servers, local tools become
   servers too. The core then depends on a protocol that is still changing, and
   our guarantees have to be rebuilt around it.
2. An adapter: each MCP tool becomes an ordinary `Tool` in the registry. The
   rest of the engine does not know.

## Decision
Option 2, with the official Python SDK, over stdio only.

- A config file names each server and, per server, the tools we use
  (`<server>__<tool>`). Anything else the server offers does not exist for us.
- Risk and idempotency come from the config, never from the server's
  annotations, which are only hints. Unstated: `destructive`, not idempotent.
- One connection per call. A failure before the request is sent is retryable
  (nothing happened); a failure after it is an unknown outcome.
- MCP tools have no `reconcile`: a non-idempotent call with an unknown outcome
  goes to a human.
- Our idempotency key is sent in `_meta` (`replay/idempotencyKey`).
- A worker does not start if a configured server cannot be asked or lacks a
  listed tool. Starting anyway would permanently deny calls of runs needing it.
- The server gets a minimal environment plus what the config gives it.
- Only text results are passed on; they are redacted, cut and marked like any
  tool output. Schemas referring to outside URLs are refused.

## Consequences
- One lifecycle for all tools; removing MCP would delete one module.
- Starting a process per call costs time (about a second for a Python server).
- A server that is down stops workers from starting, including runs that do not
  use it.
- All workers need the same config. A worker without it denies MCP calls.
- A server's argument schema and, unless overridden, its tool description reach
  the model: a hostile server can inject through them.
- A server can report an error after the side effect happened. The model then
  sees a failure and may ask again.
- No Streamable HTTP, authentication, resources or prompts.
