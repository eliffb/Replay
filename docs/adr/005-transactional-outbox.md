# ADR-005: Transactional Outbox for Run Messages

## Status
Accepted

## Context
Creating a run writes to Postgres; the workers learn about it from Redis.
Writing to both directly is the **dual-write problem**:

- Postgres first, then Redis: a crash in between leaves a run that nobody is
  told about.
- Redis first, then Postgres: a worker may get a message for a run that does
  not exist yet, or never will (the transaction rolled back).

There is no transaction that spans both systems.

## Options
1. Dual write and hope; fix leftovers by hand.
2. Two-phase commit across Postgres and Redis: Redis does not support it.
3. **Transactional outbox**: write the message to an `outbox` table in the
   same transaction as the run; a separate publisher copies it to Redis.
4. Change data capture (e.g. Debezium on the WAL): robust, but much heavier
   to operate.
5. Polling Postgres only, no Redis: see ADR-004.

## Decision
Option 3.

- `create_run` inserts the run, its `RunCreated` event and an outbox row in
  one transaction. All or nothing.
- The publisher (`replay publisher`) selects unpublished rows with
  `FOR UPDATE SKIP LOCKED`, sends them with `XADD`, then sets
  `published_at`, all in one transaction.
- If `XADD` fails, nothing is marked and the rows wait (I7). If the publisher
  dies after `XADD` and before the commit, the rows are sent again.
  Delivery is therefore **at-least-once**; consumers deduplicate through the
  lease and the event log (I8).
- The sweeper writes its re-announcements to the outbox too, so there is
  exactly one path into Redis.

## Consequences
- No run is ever created without its message (I7).
- Messages are delayed by the publisher's poll interval (0.2 s).
  `LISTEN/NOTIFY` could remove that delay later.
- Published rows are never deleted yet; the table grows. A retention job is
  needed before real load (week 10).
- One more process to run. It is stateless; several can run side by side.
