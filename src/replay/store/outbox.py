"""Transactional outbox (ADR-005).

A message is written in the same transaction as the change it announces, so
"run created" and "message queued" both happen or neither does. A publisher
copies the rows to Redis afterwards and marks them: at-least-once delivery.
"""

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from replay.faults import crash_point
from replay.obs import tracing

RUNS_TOPIC = "runs"


def enqueue_run(
    conn: psycopg.Connection,
    run_id: UUID | str,
    now: datetime,
    available_at: datetime | None = None,
) -> None:
    """Queue "run_id needs work". Call inside the caller's transaction.

    With `available_at` the message is not sent before that time (a retry).
    The run's traceparent travels with it, if it has one.
    """
    conn.execute(
        "INSERT INTO outbox (topic, payload, created_at, available_at) "
        "VALUES (%s, %s || coalesce("
        "(SELECT jsonb_build_object('traceparent', traceparent) FROM runs "
        "WHERE id = %s AND traceparent IS NOT NULL), '{}'::jsonb), %s, %s)",
        (RUNS_TOPIC, Jsonb({"run_id": str(run_id)}), run_id, now, available_at),
    )


def publish_batch(
    conn: psycopg.Connection,
    send: Callable[[Sequence[dict[str, str]]], None],
    now: datetime,
    limit: int = 100,
) -> int:
    """Send unpublished rows, then mark them. Returns how many were sent.

    If `send` fails, nothing is marked and the rows are tried again later.
    If the process dies after `send` but before the commit, the rows are sent
    again: consumers must tolerate duplicates (I8).
    SKIP LOCKED lets several publishers run without sending a row twice at once.
    """
    with conn.transaction():
        rows = conn.execute(
            "SELECT id, payload, coalesce(available_at, created_at) "
            "FROM outbox WHERE published_at IS NULL "
            "AND (available_at IS NULL OR available_at <= %s) "
            "ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED",
            (now, limit),
        ).fetchall()
        if not rows:
            return 0
        messages = [
            ({key: str(value) for key, value in row[1].items()}, row[2])
            for row in rows
        ]
        with tracing.publishing(messages, now) as outgoing:
            send(outgoing)
        crash_point("after:XADD")
        conn.execute(
            "UPDATE outbox SET published_at = %s WHERE id = ANY(%s)",
            (now, [row[0] for row in rows]),
        )
    return len(rows)


def sweep_orphans(
    conn: psycopg.Connection,
    now: datetime,
    grace: timedelta,
    limit: int = 100,
) -> list[UUID]:
    """Re-announce unfinished runs that nobody owns. Returns their ids.

    Covers every way a message can disappear: lost by Redis, acknowledged by
    a worker that then died, or never read. `grace` gives the normal path time
    to work first, and a run is announced at most once per `grace`.
    Duplicates are harmless; a run is only claimed via a lease.
    """
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT r.id FROM runs r
            WHERE r.status IN ('pending', 'running')
              AND r.updated_at < %(cutoff)s
              AND (r.retry_at IS NULL OR r.retry_at <= %(now)s)
              AND NOT EXISTS (
                  SELECT 1 FROM leases l
                  WHERE l.run_id = r.id AND l.expires_at > %(now)s)
              AND NOT EXISTS (
                  SELECT 1 FROM outbox o
                  WHERE o.topic = %(topic)s
                    AND o.payload ->> 'run_id' = r.id::text
                    AND (o.published_at IS NULL
                         OR o.published_at >= %(cutoff)s
                         OR o.created_at >= %(cutoff)s))
            ORDER BY r.updated_at
            LIMIT %(limit)s
            """,
            {"cutoff": now - grace, "now": now, "topic": RUNS_TOPIC, "limit": limit},
        ).fetchall()
        run_ids: list[UUID] = [row[0] for row in rows]
        for run_id in run_ids:
            enqueue_run(conn, run_id, now)
    return run_ids
