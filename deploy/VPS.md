# Running Replay on a small server

This puts the production compose file on one cheap Linux server, behind HTTPS
and a token. It has not been run on a real server yet; the pieces were checked
locally (`docker compose config`, the smoke test with a token).

## What you need
- A server with Docker and the compose plugin (1 vCPU / 2 GB is enough for a
  few workers; the mock model and Postgres are small).
- A domain name whose A record points at the server.
- Ports 80 and 443 open; nothing else.

## Steps
```bash
git clone https://github.com/eliffb/Replay.git && cd Replay
cp .env.prod.example .env.prod
```
Edit `.env.prod`:
```
POSTGRES_PASSWORD=<a long random password>
REPLAY_API_TOKEN=<a long random token>      # openssl rand -hex 24
REPLAY_DOMAIN=replay.example.com
LLM_PROVIDER=anthropic                      # or gemini / openai; add that key
ANTHROPIC_API_KEY=...
```
```bash
chmod 600 .env.prod
docker compose --env-file .env.prod -f docker-compose.prod.yml -f docker-compose.caddy.yml up -d --build --wait
```
Open `https://replay.example.com/panel`. The browser asks for a password: that
is `REPLAY_API_TOKEN` (the user name is ignored). The SDK and curl send it as
`Authorization: Bearer <token>`.

## What protects it, and what does not
- Only Caddy listens publicly. The API still publishes `127.0.0.1:8000` only.
- Every request but `/healthz` needs the token. It is one shared secret, not
  accounts: it does not say who did what.
- The model keys are in the worker's environment. Anyone who can run commands
  on the server can read them. Use keys with a spending limit.
- To keep a key out of the environment, put it in a file and set
  `ANTHROPIC_API_KEY_FILE=/run/secrets/anthropic` (any setting accepts a
  `_FILE` form). With Docker secrets, add a `secrets:` entry to the worker
  service in a compose override. This is supported by the code but not wired
  into the compose files yet.
- No rate limiting, no backups. Back up the `pgdata` volume yourself
  (`docker compose ... exec postgres pg_dump -U replay replay`).
