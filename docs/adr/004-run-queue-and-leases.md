# ADR-004: Run Queue on Redis Streams, Ownership by Postgres Leases

## Status
Accepted. Replaces the single-worker advisory lock of ADR-003.

## Context
Several workers must share the runs, and a worker can die, freeze (GC pause,
`SIGSTOP`, a laptop going to sleep) or lose its network at any moment. Workers
should not poll Postgres in a loop to find work.

Two separate questions:
1. How does a worker learn that a run needs work? (delivery)
2. Who may write to a run right now? (ownership)

## Options for delivery
1. **Postgres polling** (`SELECT ... FOR UPDATE SKIP LOCKED` every second).
   No new parts, but constant queries and latency equal to the poll interval.
2. **Redis Streams**: consumer groups, acknowledgements, pending lists and
   `XAUTOCLAIM` for messages of dead consumers. One small server.
3. **Kafka**: partitions, long retention, very high throughput. Heavy to run
   (brokers, partitions, rebalancing) and far beyond our volume.
4. **RabbitMQ**: mature broker with acks; another system to learn and run, and
   no replayable log.

## Decision
- **Delivery: Redis Streams** (option 2). Stream `replay:runs`, group
  `workers`. A message carries only `run_id`, never state.
- **Ownership: a lease row in Postgres**, not in Redis. A worker acquires it
  with a conditional upsert (`... WHERE leases.expires_at <= now`), renews it
  with a heartbeat every TTL/3, and releases it at the end.
- Every acquisition increments a **fencing token**. Every write of a worker
  checks, in the same transaction, that its token still holds a live lease
  (`SELECT ... FOR SHARE`). A worker that lost its lease cannot write (I3).
- A message is acknowledged once handling it needs nothing more from this
  worker. Unacknowledged messages are claimed by others after 60 s.
- A **sweeper** re-announces unfinished runs that nobody owns. It covers
  messages lost by Redis or acknowledged by a worker that then died.
- Time for leases comes from the injected `Clock`, so tests can expire a
  lease without waiting.

## Why not trust Redis with ownership
Redis can lose recent writes on a crash or failover, and a Redis lock
(e.g. Redlock) depends on timing assumptions that pauses break. The events
live in Postgres; the check that protects them must live in the same
transaction, in the same database. Redis is only a doorbell: a lost, late or
repeated message costs time, never correctness (I8).

## Consequences
- Duplicate messages are expected and harmless.
- A crashed worker's run waits up to one TTL (30 s by default) before another
  worker may take it. Shorter TTL = faster takeover but more heartbeats and a
  higher risk of losing the lease during a long blocking call.
- The heartbeat needs a free event loop; blocking work must go through
  `asyncio.to_thread`.
- Clocks of workers must roughly agree (NTP); skew larger than the TTL margin
  could let two workers believe they own a run. Fencing still blocks the
  stale writer, but not side effects it causes before its next write.
- A zombie can still run a tool between losing its lease and its next write.
  Week 5 (`tool_executions` with the lease token) closes that gap.
- Kafka becomes worth revisiting only if we need a long, replayable message
  history or far higher throughput; the event log already gives us history.
