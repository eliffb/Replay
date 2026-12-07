"""The questions waiting for a human (a view of the approval events)."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from replay.events import ApprovalDecided, ApprovalRequested


@dataclass(frozen=True)
class Approval:
    run_id: UUID
    step_no: int
    tool_call_id: str
    tool: str
    arguments: dict[str, object]
    risk: str
    kind: str
    reason: str
    requested_at: datetime
    expires_at: datetime | None


_COLUMNS = (
    "run_id, step_no, tool_call_id, tool, arguments, risk, kind, reason, "
    "requested_at, expires_at"
)


def add(conn: psycopg.Connection, event: ApprovalRequested, now: datetime) -> None:
    """Call inside the transaction that records ApprovalRequested."""
    conn.execute(
        f"INSERT INTO approvals ({_COLUMNS}) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            event.run_id,
            event.step_no,
            event.tool_call_id,
            event.tool_name,
            Jsonb(event.arguments),
            event.risk,
            event.kind,
            event.reason,
            now,
            event.expires_at,
        ),
    )


def close(conn: psycopg.Connection, event: ApprovalDecided, now: datetime) -> None:
    """Call inside the transaction that records ApprovalDecided."""
    conn.execute(
        "UPDATE approvals SET decision = %s, decided_by = %s, comment = %s, "
        "decided_at = %s WHERE run_id = %s AND decision IS NULL",
        (event.decision, event.decided_by, event.comment, now, event.run_id),
    )


def pending(
    conn: psycopg.Connection, run_id: UUID | None = None, limit: int = 50
) -> list[Approval]:
    with conn.cursor(row_factory=class_row(Approval)) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM approvals WHERE decision IS NULL "
            "AND (%(run_id)s::uuid IS NULL OR run_id = %(run_id)s) "
            "ORDER BY id LIMIT %(limit)s",
            {"run_id": run_id, "limit": limit},
        )
        return cur.fetchall()


def overdue(
    conn: psycopg.Connection, now: datetime, limit: int = 100
) -> list[Approval]:
    with conn.cursor(row_factory=class_row(Approval)) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM approvals WHERE decision IS NULL "
            "AND expires_at <= %s ORDER BY expires_at LIMIT %s",
            (now, limit),
        )
        return cur.fetchall()
