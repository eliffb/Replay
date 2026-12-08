"""Run storage: events are the history, `runs` and `steps` are current state.

Both are written in one transaction, so they cannot disagree. A worker's
writes also carry its fencing token and fail once its lease is gone.
"""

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
    ApprovalChoice,
    ApprovalDecided,
    ApprovalRequested,
    EventBase,
    RetryScheduled,
    RunCreated,
    RunDead,
    RunFailed,
    RunRequeued,
    RunStarted,
    StepCompleted,
    StepStarted,
    ToolResulted,
    parse_event,
)
from replay.obs import metrics, tracing
from replay.state_machine import RunStatus
from replay.store import approvals, dead_letters, leases, tool_executions
from replay.store.events import RunNotFoundError, append_event
from replay.store.outbox import enqueue_run
from replay.tools.registry import idempotency_key

SNAPSHOT_EVERY = 10
# Claims in a row without a single new event before a run is given up.
MAX_STALLS = 5


class NotDeadError(Exception):
    """Only dead runs can be requeued."""


class ApprovalError(Exception):
    """The answer does not fit what the run is waiting for."""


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
    # The root of the run's trace; every later span hangs below it.
    with tracing.span("run.create", {"replay.run_id": str(run_id)}):
        with conn.transaction():
            conn.execute(
                "INSERT INTO runs (id, status, agent_def, input, last_seq, "
                "created_at, updated_at, traceparent) "
                "VALUES (%s, %s, %s, %s, 0, %s, %s, %s)",
                (
                    run_id,
                    RunStatus.PENDING.value,
                    Jsonb(agent_def),
                    Jsonb(run_input),
                    now,
                    now,
                    tracing.current_traceparent(),
                ),
            )
            append_event(
                conn, run_id, RunCreated(run_id=str(run_id), input=run_input), now
            )
            enqueue_run(conn, run_id, now)


def trace_context(conn: psycopg.Connection, run_id: UUID) -> str | None:
    """The run's traceparent. None only while telemetry is off."""
    row = conn.execute(
        "SELECT traceparent FROM runs WHERE id = %s", (run_id,)
    ).fetchone()
    if row is not None and row[0] is not None:
        return str(row[0])
    # Created by a process without telemetry: the trace starts here.
    with tracing.span("run.adopt", {"replay.run_id": str(run_id)}):
        created = tracing.current_traceparent()
    if created is None:
        return None
    with conn.transaction():
        row = conn.execute(
            "UPDATE runs SET traceparent = coalesce(traceparent, %s) "
            "WHERE id = %s RETURNING traceparent",
            (created, run_id),
        ).fetchone()
    return str(row[0]) if row else None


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
        updated = conn.execute(
            "UPDATE runs SET status = %s, retry_at = %s WHERE id = %s "
            "RETURNING created_at",
            (state.status.value, state.retry_at, run_id),
        ).fetchone()
        assert updated is not None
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
        elif isinstance(event, RunFailed | RunDead):
            conn.execute(
                "UPDATE steps SET status = 'failed' "
                "WHERE run_id = %s AND status = 'running'",
                (run_id,),
            )
            if isinstance(event, RunDead):
                dead_letters.add(
                    conn, run_id, event.error_class, event.error_message, now
                )
                # Given up on a call that was refused: it did not happen, and
                # a requeue must not treat it as unknown.
                if event.error_class == "RetryableToolError":
                    _fail_pending_call(conn, state, event.error_class, now)
        elif isinstance(event, ToolResulted):
            tool_executions.finish(
                conn,
                idempotency_key(event.run_id, event.step_no, event.tool_call_id),
                str(event.result.get("content", "")),
                event.is_error,
                now,
            )
        elif isinstance(event, RetryScheduled):
            conn.execute(
                "UPDATE steps SET attempts = attempts + 1 "
                "WHERE run_id = %s AND step_no = %s",
                (run_id, event.step_no),
            )
            if event.target == "tool":
                _fail_pending_call(conn, state, event.error_class, now)
            # The wake-up call, written with the decision to wait.
            enqueue_run(conn, run_id, now, available_at=event.retry_at)
        elif isinstance(event, ApprovalRequested):
            approvals.add(conn, event, now)
        elif isinstance(event, ApprovalDecided):
            approvals.close(conn, event, now)
            asked = state.approval
            if (
                event.decision == "approve"
                and asked is not None
                and asked.kind == "unknown_outcome"
            ):
                # One more attempt. If it is lost too, we ask again.
                tool_executions.allow_again(
                    conn,
                    idempotency_key(
                        event.run_id, event.step_no, event.tool_call_id
                    ),
                    now,
                )
            enqueue_run(conn, run_id, now)
        elif isinstance(event, RunRequeued):
            conn.execute(
                "UPDATE steps SET status = 'running' "
                "WHERE run_id = %s AND step_no = %s AND status = 'failed'",
                (run_id, state.step_no),
            )
            _reset_stalls(conn, run_id)
            dead_letters.close(conn, run_id, now)
            enqueue_run(conn, run_id, now)
        if seq % snapshot_every == 0:
            conn.execute(
                "INSERT INTO snapshots (run_id, upto_seq, state_version, state) "
                "VALUES (%s, %s, %s, %s)",
                (run_id, seq, STATE_VERSION, Jsonb(state.model_dump(mode="json"))),
            )
    metrics.observe_event(event, (now - updated[0]).total_seconds())
    return seq


def _fail_pending_call(
    conn: psycopg.Connection, state: RunState, error_class: str, now: datetime
) -> None:
    call = state.pending_calls[0]
    tool_executions.fail_attempt(
        conn,
        idempotency_key(state.run_id, state.step_no, call.id),
        error_class,
        now,
    )


def find_runnable(
    conn: psycopg.Connection,
    now: datetime,
    limit: int = 10,
) -> list[UUID]:
    """Unfinished runs nobody holds a live lease on: interrupted ones first.

    Only a hint: the lease decides who actually gets a run.
    """
    rows = conn.execute(
        """
        SELECT r.id FROM runs r
        WHERE r.status IN ('running', 'pending')
          AND (r.retry_at IS NULL OR r.retry_at <= %s)
          AND NOT EXISTS (
              SELECT 1 FROM leases l WHERE l.run_id = r.id AND l.expires_at > %s)
        ORDER BY (r.status = 'running') DESC, r.created_at, r.id
        LIMIT %s
        """,
        (now, now, limit),
    ).fetchall()
    return [row[0] for row in rows]


def start_run(
    conn: psycopg.Connection,
    run_id: UUID,
    fencing_token: int,
    now: datetime,
    max_stalls: int = MAX_STALLS,
) -> RunState:
    """Current state of a leased run, ready to be driven.

    A pending run gets `RunStarted`. A run claimed `max_stalls` times in a row
    without a new event (it keeps killing its worker) becomes dead. A run still
    waiting for its retry time is returned untouched.
    """
    try:
        state = load_state(conn, run_id)
        if state.status not in (RunStatus.PENDING, RunStatus.RUNNING):
            return state
        if state.retry_at is not None and state.retry_at > now:
            return state

        with conn.transaction():
            leases.check(conn, run_id, fencing_token, now)
            row = conn.execute(
                "UPDATE runs SET claimed_seq = last_seq, stalls = CASE "
                "WHEN claimed_seq = last_seq THEN stalls + 1 ELSE 0 END "
                "WHERE id = %s RETURNING stalls",
                (run_id,),
            ).fetchone()
        stalls = row[0] if row else 0

        events: list[EventBase] = []
        if state.status is RunStatus.PENDING:
            events.append(RunStarted(run_id=str(run_id)))
        if stalls >= max_stalls:
            events.append(
                RunDead(
                    run_id=str(run_id),
                    error_class="NoProgress",
                    error_message=f"Claimed {stalls} times without progress",
                )
            )
        for event in events:
            state = apply(state, event)
            record_event(conn, run_id, event, state, now, fencing_token=fencing_token)
    except InvalidEventError as exc:
        raise BrokenRunError(run_id) from exc
    return state


def bury_broken_run(
    conn: psycopg.Connection,
    run_id: UUID,
    reason: str,
    fencing_token: int,
    now: datetime,
) -> None:
    """Move a run whose history cannot be read to the dead letter queue.

    No event can be appended to such a history, so only `runs` changes.
    """
    with conn.transaction():
        leases.check(conn, run_id, fencing_token, now)
        conn.execute(
            "UPDATE runs SET status = %s, retry_at = NULL, updated_at = %s "
            "WHERE id = %s",
            (RunStatus.DEAD.value, now, run_id),
        )
        dead_letters.add(conn, run_id, "BrokenHistory", reason, now)
    metrics.runs_finished.add(1, {"status": "dead"})


def requeue(conn: psycopg.Connection, run_id: UUID, now: datetime) -> None:
    """Give a dead run another chance (`replay dlq requeue`)."""
    with conn.transaction():
        # The lock makes two requeues of one run happen one after the other.
        row = conn.execute(
            "SELECT status FROM runs WHERE id = %s FOR UPDATE", (run_id,)
        ).fetchone()
        if row is None:
            raise RunNotFoundError(str(run_id))
        if row[0] != RunStatus.DEAD.value:
            raise NotDeadError(f"Run {run_id} is {row[0]}, not dead")
        event = RunRequeued(run_id=str(run_id))
        try:
            state = apply(load_state(conn, run_id), event)
        except InvalidEventError:
            # Broken history, perhaps repaired by now: let a worker look again.
            conn.execute(
                "UPDATE runs SET status = %s, updated_at = %s WHERE id = %s",
                (RunStatus.PENDING.value, now, run_id),
            )
            _reset_stalls(conn, run_id)
            dead_letters.close(conn, run_id, now)
            enqueue_run(conn, run_id, now)
            return
        record_event(conn, run_id, event, state, now)


def decide_approval(
    conn: psycopg.Connection,
    run_id: UUID,
    tool_call_id: str,
    decision: ApprovalChoice,
    decided_by: str,
    now: datetime,
    comment: str = "",
) -> None:
    """Record a human's (or the timeout's) answer and wake the run up.

    `tool_call_id` names the question being answered, so an answer meant for an
    earlier question cannot approve a later one by accident.
    """
    with conn.transaction():
        # The lock lets only one of two simultaneous answers through.
        row = conn.execute(
            "SELECT status, traceparent FROM runs WHERE id = %s FOR UPDATE",
            (run_id,),
        ).fetchone()
        if row is None:
            raise RunNotFoundError(str(run_id))
        if row[0] != RunStatus.WAITING_APPROVAL.value:
            raise ApprovalError(f"Run {run_id} is {row[0]}, not waiting for approval")
        waiting = approvals.pending(conn, run_id)
        if not waiting or waiting[0].tool_call_id != tool_call_id:
            raise ApprovalError(f"Run {run_id} is not asking about {tool_call_id}")
        expires = waiting[0].expires_at
        if expires is not None and expires <= now and decided_by != "timeout":
            raise ApprovalError("The question has expired")
        try:
            event = ApprovalDecided(
                run_id=str(run_id),
                step_no=waiting[0].step_no,
                tool_call_id=tool_call_id,
                decision=decision,
                decided_by=decided_by,
                comment=comment,
            )
            state = apply(load_state(conn, run_id), event)
        except (InvalidEventError, ValidationError) as exc:
            raise ApprovalError(str(exc)) from exc
        attributes: tracing.Attributes = {
            "replay.run_id": str(run_id),
            "replay.approval.decision": decision,
        }
        with tracing.span("approval.decided", attributes, traceparent=row[1]):
            record_event(conn, run_id, event, state, now)


def expire_approvals(conn: psycopg.Connection, now: datetime) -> list[UUID]:
    """Unanswered questions past their time are answered "no"."""
    expired = []
    for question in approvals.overdue(conn, now):
        try:
            decide_approval(
                conn,
                question.run_id,
                question.tool_call_id,
                "reject",
                "timeout",
                now,
                "nobody answered in time",
            )
        except ApprovalError:
            continue  # someone answered just now
        expired.append(question.run_id)
    return expired


def _reset_stalls(conn: psycopg.Connection, run_id: UUID | str) -> None:
    conn.execute(
        "UPDATE runs SET claimed_seq = 0, stalls = 0 WHERE id = %s", (run_id,)
    )
