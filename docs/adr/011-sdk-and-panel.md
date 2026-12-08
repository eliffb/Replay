# ADR-011: An SDK over the HTTP API, and a read-only panel

## Status
Accepted (week 11).

## Context
The CLI read and wrote the database itself. A program that wanted to use the
engine had to import its internals.

## Decision
- `replay.sdk.ReplayClient` speaks the HTTP API. The CLI's run, approval, dead
  letter and replay commands use it.
- Without `REPLAY_API_URL` the client runs the same API inside its own process
  (an ASGI transport, no socket), so the CLI still needs only the database.
  `db migrate`, `worker` and `publisher` are the engine and stay direct.
- Replay is computed in the client from the recording it fetches. The server
  does not call a model on a client's request.
- The panel is three server-rendered pages, read-only, without scripts.

## Why not
- **CLI that requires a running API.** One more process for every command, for
  no gain on one machine.
- **SDK that talks to Postgres.** Every user would need the database password
  and the schema would become the public interface.
- **A JavaScript or HTMX front end.** Refreshing a list needs one meta tag, and
  no script means the strictest content security policy.
- **Approving from the panel.** A form that changes something needs protection
  against other pages submitting it, and the API has no login to build on.

## Consequences
- The SDK is synchronous and cannot be used inside a running event loop.
- The API grew: listing runs, approvals and dead letters, a run's state, and
  requeue. It still has no authentication.
- Re-execution needs the model settings on the client's side.
