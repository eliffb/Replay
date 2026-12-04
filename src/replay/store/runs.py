"""Run storage: events are the history, `runs` and `steps` are current state.

Both are written in one transaction, so they cannot disagree. A worker's
writes also carry its fencing token and fail once its lease is gone.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from replay.core.fold import (
    STATE_VERSION,
    InvalidEventError,
    RunState,
    apply,
    fold,
)
from replay.events import (
    AnyEvent,
    EventBase,
    RunCreated,
    RunFailed,
    RunStarted,
    StepCompleted,
    StepStarted,
    parse_event,
)
from replay.state_machine import RunStatus
from replay.store import leases
from replay.store.events import RunNotFoundError, append_event
from replay.store.outbox import enqueue_run

SNAPSHOT_EVERY = 10


class BrokenRunError(Exception):
    """The stored history of a run cannot be read."""

    def __init__(self, run_id: UUID) -> None:
        super().__init__(f"Run {run_id} has an invalid history")
        self.run_id = run_id


@dataclass(frozen=True)
class RunRow:
    id: UUID
    status: str
    agent_def: dict[str, object]
    input: dict[str, object] | None
    last_seq: int
    created_at: datetime
    updated_at: datetime


_COLUMNS = "id, status, agent_def, input, last_seq, created_at, updated_at"


def create_run(
    conn: psycopg.Connection,
    run_id: UUID | str,
    agent_def: dict[str, object],
    run_input: dict[str, object],
    now: datetime,
) -> None:
    with conn.transaction():
        conn.execute(
            "INSERT INTO runs (id, status, agent_def, input, last_seq, "
            "created_at, updated_at) VALUES (%s, %s, %s, %s, 0, %s, %s)",
            (
                run_id,
                RunStatus.PENDING.value,
                Jsonb(agent_def),
                Jsonb(run_input),
                now,
                now,
            ),
        )
        append_event(
            conn, run_id, RunCreated(run_id=str(run_id), input=run_input), now
        )
        enqueue_run(conn, run_id, now)


def get_run(conn: psycopg.Connection, run_id: UUID | str) -> RunRow:
    with conn.cursor(row_factory=class_row(RunRow)) as cur:
        cur.execute(f"SELECT {_COLUMNS} FROM runs WHERE id = %s", (run_id,))
        row = cur.fetchone()
    if row is None:
        raise RunNotFoundError(str(run_id))
    return row


def list_runs(conn: psycopg.Connection, limit: int = 20) -> list[RunRow]:
    with conn.cursor(row_factory=class_row(RunRow)) as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM runs ORDER BY created_at DESC LIMIT %s",
            (limit,),
        )
        return cur.fetchall()


def load_events(
    conn: psycopg.Connection, run_id: UUID | str, after_seq: int = 0
) -> list[AnyEvent]:
    rows = conn.execute(
        "SELECT payload FROM events WHERE run_id = %s AND seq > %s ORDER BY seq",
        (run_id, after_seq),
    ).fetchall()
    try:
        return [parse_event(row[0]) for row in rows]
    except ValidationError as exc:
        raise InvalidEventError(f"Unreadable event in run {run_id}") from exc


def load_state(conn: psycopg.Connection, run_id: UUID | str) -> RunState:
    """Latest usable snapshot plus the events after it."""
    snapshot: RunState | None = None
    after_seq = 0
    row = conn.execute(
        "SELECT upto_seq, state FROM snapshots "
        "WHERE run_id = %s AND state_version = %s ORDER BY upto_seq DESC LIMIT 1",
        (run_id, STATE_VERSION),
    ).fetchone()
    if row is not None:
        try:
            snapshot = RunState.model_validate(row[1])
            after_seq = row[0]
        except ValidationError:
            pass  # A snapshot is only a cache: fall back to all events.
    events = load_events(conn, run_id, after_seq)
    try:
        return fold(events, initial=snapshot)
    except ValidationError as exc:
        raise InvalidEventError(f"Unreadable event in run {run_id}") from exc


def record_event(
    conn: psycopg.Connection,
    run_id: UUID | str,
    event: EventBase,
    state: RunState,
    now: datetime,
    snapshot_every: int = SNAPSHOT_EVERY,
    fencing_token: int | None = None,
) -> int:
    """Append an event and update everything derived from it, atomically.

    With a `fencing_token`, nothing is written unless that token still holds
    a live lease on the run (I3); `LeaseLostError` is raised instead.
    """
    with conn.transaction():
        if fencing_token is not None:
            leases.check(conn, run_id, fencing_token, now)
        seq = append_event(conn, run_id, event, now)
        conn.execute(
            "UPDATE runs SET status = %s WHERE id = %s",
            (state.status.value, run_id),
        )
        if isinstance(event, StepStarted):
            conn.execute(
                "INSERT INTO steps (run_id, step_no, status, attempts) "
                "VALUES (%s, %s, 'running', 1)",
                (run_id, event.step_no),
            )
        elif isinstance(event, StepCompleted):
            conn.execute(
                "UPDATE steps SET status = 'completed' "
                "WHERE run_id = %s AND step_no = %s",
                (run_id, event.step_no),
            )
        elif isinstance(event, RunFailed):
            conn.execute(
                "UPDATE steps SET status = 'failed' "
                "WHERE run_id = %s AND status = 'running'",
                (run_id,),
            )
        if seq % snapshot_every == 0:
            conn.execute(
                "INSERT INTO snapshots (run_id, upto_seq, state_version, state) "
                "VALUES (%s, %s, %s, %s)",
                (run_id, seq, STATE_VERSION, Jsonb(state.model_dump(mode="json"))),
            )
    return seq


def find_runnable(
    conn: psycopg.Connection,
    now: datetime,
    skip: Collection[UUID] = (),
    limit: int = 10,
) -> list[UUID]:
    """Unfinished runs nobody holds a live lease on: interrupted ones first.

    Only a hint: the lease decides who actually gets a run.
    """
    rows = conn.execute(
        """
        SELECT r.id FROM runs r
        WHERE r.status IN ('running', 'pending')
          AND NOT (r.id = ANY(%s::uuid[]))
          AND NOT EXISTS (
              SELECT 1 FROM leases l WHERE l.run_id = r.id AND l.expires_at > %s)
        ORDER BY (r.status = 'running') DESC, r.created_at, r.id
        LIMIT %s
        """,
        (list(skip), now, limit),
    ).fetchall()
    return [row[0] for row in rows]


def start_run(
    conn: psycopg.Connection, run_id: UUID, fencing_token: int, now: datetime
) -> RunState:
    """Current state of a leased run; a pending run gets `RunStarted` first."""
    try:
        state = load_state(conn, run_id)
        if state.status is RunStatus.PENDING:
            event = RunStarted(run_id=str(run_id))
            state = apply(state, event)
            record_event(conn, run_id, event, state, now, fencing_token=fencing_token)
    except InvalidEventError as exc:
        raise BrokenRunError(run_id) from exc
    return state
