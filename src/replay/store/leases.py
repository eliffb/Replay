"""Leases: which worker may write to a run, and until when.

Postgres is the only judge of ownership; Redis only says "look at this run".
Time always comes from the caller's Clock, so tests can move it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

import psycopg

from replay.store.events import RunNotFoundError


class LeaseLostError(Exception):
    """This worker no longer owns the run; another one may be writing to it."""

    def __init__(self, run_id: UUID | str) -> None:
        super().__init__(f"Lease on run {run_id} was lost")
        self.run_id = run_id


@dataclass(frozen=True)
class Lease:
    run_id: UUID
    worker_id: str
    token: int
    # The previous holder, if it never gave the run back (died or stalled).
    taken_over_from: str | None = None


def acquire(
    conn: psycopg.Connection,
    run_id: UUID,
    worker_id: str,
    now: datetime,
    ttl: timedelta,
) -> Lease | None:
    """Take the run if nobody holds a live lease on it; None otherwise.

    Every successful acquisition gets a larger fencing token than the last.
    """
    try:
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO leases (run_id, worker_id, fencing_token, expires_at)
                VALUES (%(run_id)s, %(worker_id)s, 1, %(expires_at)s)
                ON CONFLICT (run_id) DO UPDATE
                    SET worker_id = EXCLUDED.worker_id,
                        fencing_token = leases.fencing_token + 1,
                        expires_at = EXCLUDED.expires_at,
                        released = false,
                        taken_over_from = CASE
                            WHEN leases.released THEN NULL
                            ELSE leases.worker_id END
                    WHERE leases.expires_at <= %(now)s
                RETURNING fencing_token, taken_over_from
                """,
                {
                    "run_id": run_id,
                    "worker_id": worker_id,
                    "expires_at": now + ttl,
                    "now": now,
                },
            ).fetchone()
    except psycopg.errors.ForeignKeyViolation:
        raise RunNotFoundError(str(run_id)) from None
    if row is None:
        return None
    return Lease(
        run_id=run_id, worker_id=worker_id, token=row[0], taken_over_from=row[1]
    )


def takeovers(conn: psycopg.Connection) -> dict[UUID, tuple[str, str]]:
    """Runs whose latest holder took over from a worker that never gave them
    back: run id -> (previous worker, new worker)."""
    rows = conn.execute(
        "SELECT run_id, taken_over_from, worker_id FROM leases "
        "WHERE taken_over_from IS NOT NULL"
    ).fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


def renew(
    conn: psycopg.Connection, lease: Lease, now: datetime, ttl: timedelta
) -> bool:
    """Heartbeat. False means the lease expired or was taken over."""
    with conn.transaction():
        row = conn.execute(
            "UPDATE leases SET expires_at = %s "
            "WHERE run_id = %s AND fencing_token = %s AND expires_at > %s "
            "RETURNING 1",
            (now + ttl, lease.run_id, lease.token, now),
        ).fetchone()
    return row is not None


def release(conn: psycopg.Connection, lease: Lease, now: datetime) -> None:
    """Let another worker take the run at once. The token stays, so it keeps growing."""
    with conn.transaction():
        conn.execute(
            "UPDATE leases SET expires_at = %s, released = true "
            "WHERE run_id = %s AND fencing_token = %s AND expires_at > %s",
            (now, lease.run_id, lease.token, now),
        )


def check(
    conn: psycopg.Connection, run_id: UUID | str, token: int, now: datetime
) -> None:
    """Inside a write transaction: fail unless `token` still owns the run.

    FOR SHARE keeps the lease row unchanged until the transaction ends, so a
    takeover waits for this write to commit and cannot overlap with it.
    """
    row = conn.execute(
        "SELECT 1 FROM leases "
        "WHERE run_id = %s AND fencing_token = %s AND expires_at > %s FOR SHARE",
        (run_id, token, now),
    ).fetchone()
    if row is None:
        raise LeaseLostError(run_id)
