# ADR-012: The container image and the production compose file

## Status
Accepted (week 12).

## Context
One image had to run the API, the workers, the publisher and the mock model,
for the demo, the load test and the chaos test. It ran as root, carried uv,
and had no health check. Nothing started the whole engine with one command.

## Decision
- **Two stages.** The first installs the dependencies with uv; the second gets
  only the result. Dependencies come before the source, so a code change does
  not reinstall them.
- **Not root.** A system user (uid 10001) owns `/sandbox`, the only place the
  tools write. The compose file also drops all capabilities, sets
  `no-new-privileges` and mounts the root file system read-only.
- **One health check, in the image, for the API.** Worker and publisher have no
  port; compose switches the check off for them rather than inventing one.
- **`docker-compose.prod.yml` is the whole engine**: Postgres, Redis, a
  migration that runs once and that everything else waits for, the mock model,
  the API, a publisher, two workers. The database password has no default: the
  file refuses to start without `POSTGRES_PASSWORD`.
- **Docker's restart policy is the supervisor.** Workers and the publisher stop
  when they lose the database; `restart: unless-stopped` starts them
  again. This is the same arrangement the chaos test relies on.
- **Ports on `127.0.0.1` only**, and Postgres and Redis are not published at all.
- **Its own compose project name** (`replay-prod`). The development
  `compose.yaml` is a project called `replay` as well; sharing the name made
  the first attempt replace the development containers and mount their database
  volume.
- **CI starts it.** `deploy/smoke.sh` runs the stack as the README says, makes
  two runs (one with an approval) and removes it, under a third project name so
  that it can never delete the volumes of a stack someone really uses.

## Why not
- **Kubernetes.** It is not needed to show anything this project is about, and
  a cluster on a laptop costs more time than it teaches here.
- **A deployment on a rented server with TLS.** It needs a server, a domain and
  an authenticating proxy, because the API has no login. Without those it would
  show a public page with no protection.
- **A wheel installed into the image.** The migrations are found next to the
  source (`migrations/`); an installed copy would not find them. The project is
  installed in place instead.
- **A distroless or Alpine image.** Smaller, but it changes nothing this project
  shows, and a different C library is one more thing that can differ between
  the tests and the image.

## Consequences
- A person who has Docker and nothing else can run the engine, see the panel
  and approve a payment.
- The stack has one Postgres and one Redis with no failover: it is a demo of
  correct behaviour under failure, not of availability.
- The API and the panel still have no authentication; opening them to a network
  needs a proxy that adds it.
- Upgrading a base image is a rebuild; there is no scan of the image in CI.
