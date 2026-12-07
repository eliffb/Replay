"""The worker against a real Postgres (needs Docker)."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest

from replay.clock import FakeClock
from replay.core.fold import fold
from replay.state_machine import RunStatus
from replay.store import dead_letters, leases
from replay.store.runs import (
    create_run,
    find_runnable,
    get_run,
    load_events,
    load_state,
)
from replay.worker.runner import Outcome, Worker

NOW = datetime(2026, 1, 1, tzinfo=UTC)
MakeWorker = Callable[..., Worker]
TTL = timedelta(seconds=30)


@pytest.fixture
def worker(make_worker: MakeWorker) -> Worker:
    return make_worker()


def _new_run(
    conn: psycopg.Connection, number: int, agent_def: dict[str, object] | None = None
) -> UUID:
    run_id = UUID(int=number)
    definition = agent_def or {"model": "single_tool"}
    create_run(conn, run_id, definition, {"prompt": "go"}, NOW)
    return run_id


async def test_worker_finishes_a_run_and_tables_match_events(
    conn: psycopg.Connection, worker: Worker
) -> None:
    run_id = _new_run(conn, 1)

    assert await worker.run_once() == run_id
    assert await worker.run_once() is None

    history = load_events(conn, run_id)
    row = get_run(conn, run_id)
    assert fold(history).status is RunStatus.SUCCEEDED
    assert row.status == "succeeded"
    assert row.last_seq == len(history)
    steps = conn.execute(
        "SELECT step_no, status FROM steps WHERE run_id = %s ORDER BY step_no",
        (run_id,),
    ).fetchall()
    assert steps == [(1, "completed"), (2, "completed")]


async def test_snapshot_plus_tail_equals_full_fold(
    conn: psycopg.Connection, worker: Worker
) -> None:
    run_id = _new_run(conn, 1)
    await worker.run_once()

    count = conn.execute(
        "SELECT count(*) FROM snapshots WHERE run_id = %s", (run_id,)
    ).fetchone()
    assert count is not None and count[0] >= 2
    assert load_state(conn, run_id) == fold(load_events(conn, run_id))


async def test_invalid_definition_fails_only_that_run(
    conn: psycopg.Connection, worker: Worker
) -> None:
    bad = _new_run(conn, 1, {"nonsense": True})
    good = _new_run(conn, 2)

    assert await worker.run_once() == bad
    assert await worker.run_once() == good

    assert load_state(conn, bad).error_class == "InvalidRunDefinition"
    assert load_state(conn, good).status is RunStatus.SUCCEEDED


async def test_unreadable_history_does_not_block_other_runs(
    conn: psycopg.Connection, worker: Worker
) -> None:
    broken = _new_run(conn, 1)
    conn.execute(
        "INSERT INTO events (run_id, seq, type, payload, created_at) "
        "VALUES (%s, 2, 'Junk', '{}', %s)",
        (broken, NOW),
    )
    good = _new_run(conn, 2)

    assert await worker.run_once() == broken
    assert await worker.run_once() == good

    assert load_state(conn, good).status is RunStatus.SUCCEEDED
    # The broken one is not retried forever: it waits in the dead letter queue.
    assert get_run(conn, broken).status == "dead"
    assert [d.run_id for d in dead_letters.open_letters(conn)] == [broken]


async def test_finished_run_is_left_alone(
    conn: psycopg.Connection, worker: Worker
) -> None:
    run_id = _new_run(conn, 1)
    await worker.run_once()
    before = get_run(conn, run_id).last_seq

    assert await worker.work_on(run_id) is Outcome.DONE
    assert get_run(conn, run_id).last_seq == before


async def test_unknown_run_is_reported_missing(worker: Worker) -> None:
    assert await worker.work_on(UUID(int=404)) is Outcome.MISSING


def test_leased_runs_are_not_offered(conn: psycopg.Connection) -> None:
    first, second = _new_run(conn, 1), _new_run(conn, 2)
    assert leases.acquire(conn, first, "other", NOW, TTL) is not None

    assert find_runnable(conn, NOW) == [second]
    # Once the lease runs out, the run is offered again.
    assert find_runnable(conn, NOW + TTL) == [first, second]


async def test_two_workers_on_one_run_execute_it_once(
    conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    run_id = _new_run(conn, 1)
    clock = FakeClock(NOW)
    first, second = make_worker("w1", clock), make_worker("w2", clock)

    outcomes = await asyncio.gather(first.work_on(run_id), second.work_on(run_id))

    # One does the work; the other finds it leased (or, if it was late, done).
    assert outcomes.count(Outcome.WORKED) == 1
    assert set(outcomes) <= {Outcome.WORKED, Outcome.BUSY, Outcome.DONE}
    types = [event.event_type for event in load_events(conn, run_id)]
    assert types.count("RunStarted") == 1
    assert types.count("LlmRequested") == 2
    assert types[-1] == "RunSucceeded"
