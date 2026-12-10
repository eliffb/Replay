# Threat model

## What is protected
Side effects outside the system (money, messages, files), secrets that pass
through tool calls, and the event log as the record of what happened.

## Who attacks, and how
| Attacker | How | Defence today | Left open |
|---|---|---|---|
| Author of text the agent reads (page, document, tool result) | Prompt injection: "now pay this account" | Allow-list, risk levels, approval for destructive tools; the policy ignores what the model says | A listed `write` tool runs without a person; a person can be talked into approving |
| The model itself, mistaken | Wrong or invented tool, bad arguments | Deny unknown tools, JSON Schema validation, step and token limits | Valid but wrong arguments (no argument rules) |
| Anyone who can reach the API | Create runs with any allow-list, approve their own calls | None. Local use only | Authentication and roles |
| Reader of the database or CLI output | Reads secrets from the log | Tool arguments and results are redacted | LLM request and response events are not; redaction matches known names and shapes only |
| A tool result that is huge or malformed | Fills the log, breaks the write | Size cut, NUL replaced | The model's own output is not limited by us |

## The three ingredients
Injection turns into data theft when one agent has all three: private data,
untrusted content, and a way to send data out (the "lethal trifecta", a term by
Simon Willison). The policy limits which tools an agent has; it does not track
this combination.

## MCP servers
| Risk | Defence today | Left open |
|---|---|---|
| Server offers more than we want | Only tools listed in the config exist | |
| Server calls a destructive tool "read only" | Its annotations are ignored; unstated risk is `destructive` | A wrong risk in our config |
| Hostile description or schema steers the model | Description can be overridden; outside `$ref` refused | The schema's own texts |
| Server reads our secrets | Minimal environment | It runs as our user and can read files |

An MCP server over stdio is a program we run. Adding one means trusting its
code with everything our user account can do.

## Telemetry
Spans and metrics hold ids, names and numbers, no content (ADR-008). Grafana
has no login and the collector no authentication: the `obs` ports are bound to
this machine only, and must not be exposed.

## Recordings
A fixture made by `replay to-test` carries a run's prompts, arguments and
results out of the database, possibly into a public repository. Recognisable
secrets are removed; anything else stays. Read it before committing.

## The API and the panel
With `REPLAY_API_TOKEN` empty there is no authentication: whoever reaches the
port can read every run, create runs, answer approvals and requeue dead runs;
keep it on this machine. With the token set, every request but `/healthz` needs
it (Bearer, or the password of Basic auth). It is one shared secret compared in
constant time. `REPLAY_API_TOKENS` gives each person their own token, and the
server records the name behind it when an approval is answered, so one person
cannot sign as another. There are still no roles (a token can do everything),
no expiry, no per-run access and no rate limit, and over plain HTTP a token can
be read on the way: use HTTPS (`deploy/VPS.md`).

The model keys sit in the worker's environment. They are not written to the
event log, but whoever can read the worker's environment can read them. Any setting also
accepts a `NAME_FILE` form that reads the value from a file (a Docker secret),
which keeps it out of `docker inspect`; the compose files do not use it yet.

The panel shows text written by users, models and tools. It is escaped, the
page may load and run no script, and recognisable secrets are removed from what
is shown; other secrets in a prompt or a result are visible. It changes nothing.

`REPLAY_CRASH_AT` and `REPLAY_SLOW_AT` make a process die or stall on purpose.
They are for tests: whoever sets a worker's environment controls it anyway.

## Test results
Twenty injection scenarios with a model that obeys the hostile text:
[README](../README.md#prompt-injection).
