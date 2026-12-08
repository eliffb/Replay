"""Numbers about the whole system, for the dashboards."""

from dataclasses import dataclass
from datetime import datetime

import psycopg

from replay.state_machine import RunStatus


@dataclass(frozen=True)
class Health:
    outbox_pending: int  # due and not yet published
    outbox_lag_seconds: float  # how long the oldest of them has been due
    dlq_depth: int
    approvals_pending: int
    runs: dict[str, int]  # unfinished runs per status


_UNFINISHED = (RunStatus.PENDING, RunStatus.RUNNING, RunStatus.WAITING_APPROVAL)


def read(conn: psycopg.Connection, now: datetime) -> Health:
    # A scheduled retry is not late until its time comes.
    outbox = conn.execute(
        "SELECT count(*), min(coalesce(available_at, created_at)) FROM outbox "
        "WHERE published_at IS NULL "
        "AND (available_at IS NULL OR available_at <= %s)",
        (now,),
    ).fetchone()
    assert outbox is not None
    dead = conn.execute(
        "SELECT count(*) FROM dead_letters WHERE requeued_at IS NULL"
    ).fetchone()
    asking = conn.execute(
        "SELECT count(*) FROM approvals WHERE decision IS NULL"
    ).fetchone()
    assert dead is not None and asking is not None
    counted: dict[str, int] = dict(
        conn.execute(
            "SELECT status, count(*) FROM runs WHERE status = ANY(%s) "
            "GROUP BY status",
            ([status.value for status in _UNFINISHED],),
        ).fetchall()
    )
    return Health(
        outbox_pending=outbox[0],
        outbox_lag_seconds=(
            max((now - outbox[1]).total_seconds(), 0.0) if outbox[1] else 0.0
        ),
        dlq_depth=dead[0],
        approvals_pending=asking[0],
        # Zeros too, or the last value of a status would linger on a graph.
        runs={
            status.value: counted.get(status.value, 0) for status in _UNFINISHED
        },
    )
