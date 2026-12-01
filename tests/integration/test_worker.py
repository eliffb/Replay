"""The worker against a real Postgres (needs Docker)."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import psycopg
import pytest

from mock_llm.server import create_app
from replay.clock import FakeClock
from replay.core.fold import fold
from replay.llm.mock import MockClient
from replay.state_machine import RunStatus
from replay.store.runs import claim_run, create_run, get_run, load_events, load_state
from replay.tools.builtin import default_registry
from replay.worker.runner import Worker, WorkerAlreadyRunningError

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def conn(fresh_database_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(fresh_database_url, autocommit=True) as connection:
        yield connection


@pytest.fixture
async def worker(conn: psycopg.Connection, tmp_path: Path) -> AsyncIterator[Worker]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as http:
        yield Worker(
            conn,
            MockClient(http),
            default_registry(tmp_path, {}),
            FakeClock(NOW),
            snapshot_every=4,
        )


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


def test_skip_locked_passes_over_a_locked_run(
    conn: psycopg.Connection, fresh_database_url: str
) -> None:
    first, second = _new_run(conn, 1), _new_run(conn, 2)

    with psycopg.connect(fresh_database_url, autocommit=True) as other:
        # Hold a lock on the oldest run, as a claim in progress would.
        with conn.transaction():
            conn.execute("SELECT 1 FROM runs WHERE id = %s FOR UPDATE", (first,))

            assert claim_run(other, NOW) == second


async def test_second_worker_is_refused(
    worker: Worker, fresh_database_url: str, tmp_path: Path
) -> None:
    await worker.lock()

    with psycopg.connect(fresh_database_url, autocommit=True) as other:
        async with httpx.AsyncClient() as http:
            second = Worker(
                other,
                MockClient(http),
                default_registry(tmp_path, {}),
                FakeClock(NOW),
            )
            with pytest.raises(WorkerAlreadyRunningError):
                await second.lock(attempts=2, delay=0.01)
