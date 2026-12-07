"""Dead letter queue: runs the engine gave up on.

They stay `dead` until someone looks and requeues them.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.rows import class_row


@dataclass(frozen=True)
class DeadLetter:
    run_id: UUID
    error_class: str
    error_message: str
    created_at: datetime


def add(
    conn: psycopg.Connection,
    run_id: UUID | str,
    error_class: str,
    error_message: str,
    now: datetime,
) -> None:
    """Call inside the transaction that marks the run dead."""
    conn.execute(
        "INSERT INTO dead_letters (run_id, error_class, error_message, created_at) "
        "VALUES (%s, %s, %s, %s)",
        (run_id, error_class, error_message, now),
    )


def close(conn: psycopg.Connection, run_id: UUID | str, now: datetime) -> None:
    conn.execute(
        "UPDATE dead_letters SET requeued_at = %s "
        "WHERE run_id = %s AND requeued_at IS NULL",
        (now, run_id),
    )


def open_letters(conn: psycopg.Connection, limit: int = 50) -> list[DeadLetter]:
    with conn.cursor(row_factory=class_row(DeadLetter)) as cur:
        cur.execute(
            "SELECT run_id, error_class, error_message, created_at "
            "FROM dead_letters WHERE requeued_at IS NULL ORDER BY id LIMIT %s",
            (limit,),
        )
        return cur.fetchall()
