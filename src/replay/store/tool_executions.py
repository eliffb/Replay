"""One row per started tool call (ADR-006).

    claim -> RUNNING -> SUCCEEDED / FAILED   (with the ToolResulted event)
                     -> FAILED -> RUNNING    (did not happen, retried)
                     -> UNKNOWN              (nobody knows if it happened)

Every claim checks the fencing token in the same transaction, so a worker that
lost its lease cannot even start a tool.
"""

from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from replay.store import leases
from replay.tools.claims import Claim, ToolIntent


def claim(
    conn: psycopg.Connection,
    intent: ToolIntent,
    now: datetime,
    fencing_token: int | None = None,
    rerun: bool = False,
) -> Claim:
    """Take the call before running it.

    A RUNNING row found here was left by someone who never reported: it becomes
    UNKNOWN and only a caller that passes `rerun` may run it again.
    """
    with conn.transaction():
        if fencing_token is not None:
            leases.check(conn, intent.run_id, fencing_token, now)
        row = conn.execute(
            "SELECT status, result FROM tool_executions "
            "WHERE idempotency_key = %s FOR UPDATE",
            (intent.key,),
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO tool_executions (idempotency_key, run_id, step_no, "
                "tool_call_id, tool, tool_schema_version, status, attempt, "
                "lease_token, input, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'RUNNING', 1, %s, %s, %s)",
                (
                    intent.key,
                    intent.run_id,
                    intent.step_no,
                    intent.tool_call_id,
                    intent.tool_name,
                    intent.schema_version,
                    fencing_token,
                    Jsonb(intent.arguments),
                    now,
                ),
            )
            return Claim("run")

        status, result = row
        if status == "SUCCEEDED":
            return Claim("done", str(result["content"]))
        if rerun or status in ("PENDING", "FAILED"):
            conn.execute(
                "UPDATE tool_executions SET status = 'RUNNING', "
                "attempt = attempt + 1, lease_token = %s, updated_at = %s "
                "WHERE idempotency_key = %s",
                (fencing_token, now, intent.key),
            )
            return Claim("run")
        _set_status(conn, intent.key, "UNKNOWN", now)
        return Claim("unknown")


def mark_unknown(
    conn: psycopg.Connection,
    intent: ToolIntent,
    now: datetime,
    fencing_token: int | None = None,
) -> None:
    with conn.transaction():
        if fencing_token is not None:
            leases.check(conn, intent.run_id, fencing_token, now)
        _set_status(conn, intent.key, "UNKNOWN", now)


def finish(
    conn: psycopg.Connection,
    key: str,
    content: str,
    is_error: bool,
    now: datetime,
) -> None:
    """Call inside the transaction that records ToolResulted."""
    conn.execute(
        "UPDATE tool_executions SET status = %s, result = %s, updated_at = %s "
        "WHERE idempotency_key = %s",
        (
            "FAILED" if is_error else "SUCCEEDED",
            Jsonb({"content": content}),
            now,
            key,
        ),
    )


def fail_attempt(
    conn: psycopg.Connection, key: str, error_class: str, now: datetime
) -> None:
    """The running attempt did not happen. An UNKNOWN row stays UNKNOWN."""
    conn.execute(
        "UPDATE tool_executions SET status = 'FAILED', error_class = %s, "
        "updated_at = %s WHERE idempotency_key = %s AND status = 'RUNNING'",
        (error_class, now, key),
    )


def allow_again(conn: psycopg.Connection, key: str, now: datetime) -> None:
    """A human allowed one more attempt of an unknown call."""
    _set_status(conn, key, "PENDING", now)


def statuses(
    conn: psycopg.Connection, run_id: UUID | str
) -> list[tuple[str, str, int]]:
    """(tool, status, attempt) of a run's tool calls, oldest step first."""
    rows = conn.execute(
        "SELECT tool, status, attempt FROM tool_executions WHERE run_id = %s "
        "ORDER BY step_no, tool_call_id",
        (run_id,),
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in rows]


def _set_status(
    conn: psycopg.Connection, key: str, status: str, now: datetime
) -> None:
    conn.execute(
        "UPDATE tool_executions SET status = %s, updated_at = %s "
        "WHERE idempotency_key = %s",
        (status, now, key),
    )
