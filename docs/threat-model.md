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

## Known gaps in the current tools
- `read` tools run without being listed. That is acceptable for `fake_http_get`
  (no network). A real HTTP GET can carry data out in the URL and must not be
  allowed by default.
- `sandbox_write_file` can overwrite `payments.log`, which `fake_payment` uses
  to answer "did I already charge?". An agent holding both could undo that
  check. A real tool's record must be out of other tools' reach.
