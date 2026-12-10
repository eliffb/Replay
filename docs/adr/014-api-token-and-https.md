# ADR-014: One shared API token, and HTTPS through Caddy

## Status
Accepted (week 13).

## Context
The API and the panel had no authentication and were kept on `127.0.0.1`. That
is fine on a laptop and wrong on a server. Full accounts (users, roles, per-run
access) are a product of their own and out of scope.

## Decision
- **`REPLAY_API_TOKEN`**, checked by an ASGI middleware. Set: every request but
  `/healthz` needs it, as `Authorization: Bearer` or as the password of HTTP
  Basic auth, so a browser can open the panel with its own login box. Empty: no
  check. The comparison is constant-time.
- **The SDK sends the token** when the variable is set; the CLI goes through
  the SDK.
- **`/healthz` stays open** for the container health check.
- **HTTPS is not done in the app.** `docker-compose.caddy.yml` adds Caddy, which
  gets and renews a certificate for `REPLAY_DOMAIN` and proxies to the API.
- **The smoke test checks it**: no token and a wrong token get 401, the right
  one gets the panel.

## Consequences
- One secret for everybody: it says who may use the engine, not who did what.
- No rate limiting, so a leaked token or a guessed one can be tried quickly;
  use a long random token.
- Run on a real server afterwards (Oracle Cloud Arm VM, DuckDNS name): the
  certificate was issued, 401 without a token and 200 with it, SDK over HTTPS
  worked. Details and pitfalls are in `deploy/VPS.md`.
