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
- **Named tokens.** `REPLAY_API_TOKENS=alice:<token>,bob:<token>`; a broken entry
  is skipped and logged, and if entries exist but none is usable nobody gets in
  (a typo must not open the API). The middleware puts the name in the request
  state; an approval is recorded under that name, not under the client's
  `decided_by`, and creating, approving and requeuing are logged with it.
- **The SDK sends the token** when the variable is set; the CLI goes through
  the SDK.
- **`/healthz` stays open** for the container health check.
- **HTTPS is not done in the app.** `docker-compose.caddy.yml` adds Caddy, which
  gets and renews a certificate for `REPLAY_DOMAIN` and proxies to the API.
- **The smoke test checks it**: no token and a wrong token get 401, the right
  one gets the panel.

## Consequences
- Named tokens say who did what for approvals (the record cannot be forged by
  another token holder) but are not accounts: no roles, no expiry, no reset.
- No rate limiting, so a leaked token or a guessed one can be tried quickly;
  use a long random token.
- Run on a real server afterwards (Oracle Cloud Arm VM, DuckDNS name): the
  certificate was issued, 401 without a token and 200 with it, SDK over HTTPS
  worked. Details and pitfalls are in `deploy/VPS.md`.
