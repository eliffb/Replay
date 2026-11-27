from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import UUID

import psycopg
import pytest

from replay.events import StepStarted
from replay.store.events import RunNotFoundError, append_event

NOW = datetime(2026, 1, 1, tzinfo=UTC)
WRITERS = 50


def _write_one(database_url: str, run_id: UUID, step_no: int) -> int:
    with psycopg.connect(database_url) as conn:
        return append_event(
            conn,
            run_id,
            StepStarted(run_id=str(run_id), step_no=step_no),
            NOW,
        )


def test_i1_fifty_parallel_writers_produce_gapless_seq(
    database_url: str, run_id: UUID
) -> None:
    with ThreadPoolExecutor(max_workers=WRITERS) as pool:
        returned = list(
            pool.map(
                lambda n: _write_one(database_url, run_id, n),
                range(1, WRITERS + 1),
            )
        )

    with psycopg.connect(database_url) as conn:
        stored = [
            row[0]
            for row in conn.execute(
                "SELECT seq FROM events WHERE run_id = %s ORDER BY seq",
                (run_id,),
            )
        ]
        last_seq = conn.execute(
            "SELECT last_seq FROM runs WHERE id = %s", (run_id,)
        ).fetchone()

    expected = list(range(1, WRITERS + 1))
    assert stored == expected
    assert sorted(returned) == expected
    assert last_seq == (WRITERS,)


def test_i1_events_cannot_be_updated(database_url: str, run_id: UUID) -> None:
    _write_one(database_url, run_id, 1)

    with psycopg.connect(database_url) as conn:
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute(
                "UPDATE events SET type = 'Tampered' WHERE run_id = %s",
                (run_id,),
            )


def test_i1_events_cannot_be_deleted(database_url: str, run_id: UUID) -> None:
    _write_one(database_url, run_id, 1)

    with psycopg.connect(database_url) as conn:
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute("DELETE FROM events WHERE run_id = %s", (run_id,))


def test_append_to_unknown_run_raises(database_url: str) -> None:
    missing = UUID(int=0)
    with psycopg.connect(database_url) as conn:
        with pytest.raises(RunNotFoundError):
            append_event(
                conn,
                missing,
                StepStarted(run_id=str(missing), step_no=1),
                NOW,
            )
