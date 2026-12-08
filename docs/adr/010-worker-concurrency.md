# ADR-010: Several runs per worker process, and a pooled API

## Status
Accepted (week 10).

## Context
Load tests (`loadtests/`) showed that a worker finished about 2.5 runs a second
and that throughput grew in a straight line with the number of processes, while
Postgres and Redis were almost idle. A worker handled one run at a time and
spent most of it waiting for the model.

## Decision
- A worker process holds N slots (`--concurrency`, `REPLAY_CONCURRENCY`,
  default 8). A slot is a whole `Worker`: its own two connections, its own
  consumer name and lease owner. The engine, the leases and fencing are
  unchanged; slots are to each other what processes were.
- The API takes connections from a pool (`REPLAY_API_POOL`, default 10).

## Why not
- **Asynchronous psycopg and a shared pool in the worker.** It would change
  every store function for a gain that was not measured.
- **Many more slots.** Beyond 8, one process got slower, not faster.
- **Fewer statements per event now.** It is the likely next gain, but it
  touches the code that guarantees fencing and gap-free `seq`.

## Consequences
- A crashing worker interrupts up to N runs instead of one. Leases bring them
  back as before.
- A worker uses 2N Postgres connections (16 by default). With Postgres's
  default limit of 100, that is about five workers next to the API.
- A blocking call in a tool now stalls every slot of its process.
- The best N depends on how long a run waits. Real models are far slower than
  the 50 ms mock, so the useful number may well be higher.
- If one slot fails (the database is gone), the whole process stops.
