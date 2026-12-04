"""Week 3 acceptance: kill the worker mid-run, restart it, the run finishes.

Real worker processes, a real HTTP mock server and a real Postgres.
"""

import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
import uvicorn

from mock_llm.server import create_app
from replay.clock import SystemClock
from replay.state_machine import RunStatus
from replay.store.runs import create_run, load_events, load_state

RUN_ID = UUID(int=1)
STEP_WITH_TOOL = [
    "StepStarted",
    "LlmRequested",
    "LlmResponded",
    "ToolRequested",
    "ToolResulted",
    "StepCompleted",
]
EXPECTED = [
    "RunCreated",
    "RunStarted",
    *STEP_WITH_TOOL,
    "StepStarted",
    "LlmRequested",
    "LlmResponded",
    "StepCompleted",
    "RunSucceeded",
]

Worker = subprocess.Popen[bytes]
StartWorker = Callable[[str | None], Worker]


def _wait_for(condition: Callable[[], bool], seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.05)


@pytest.fixture(scope="module")
def mock_url() -> Iterator[str]:
    server = uvicorn.Server(
        uvicorn.Config(create_app(), host="127.0.0.1", port=0, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    _wait_for(lambda: server.started)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def start_worker(fresh_database_url: str, mock_url: str, tmp_path: Path) -> StartWorker:
    def start(crash_at: str | None) -> Worker:
        env = {
            **os.environ,
            "DATABASE_URL": fresh_database_url,
            "LLM_PROVIDER": "mock",
            "LLM_BASE_URL": mock_url,
            "REPLAY_SANDBOX": str(tmp_path),
            "NO_PROXY": "127.0.0.1",
            "REPLAY_CRASH_AT": crash_at or "",
        }
        return subprocess.Popen(
            [sys.executable, "-m", "replay.worker.main", "--once"], env=env
        )

    return start


def _create(url: str, model: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        create_run(
            conn, RUN_ID, {"model": model}, {"prompt": "go"}, SystemClock().now()
        )


def _lease_runs_out(url: str) -> None:
    """The killed worker cannot release its lease; let it expire, as time would."""
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("UPDATE leases SET expires_at = '-infinity'")


def _history(url: str) -> tuple[RunStatus, list[str], list[int]]:
    with psycopg.connect(url, autocommit=True) as conn:
        types: list[str] = [e.event_type for e in load_events(conn, RUN_ID)]
        seqs = [
            row[0]
            for row in conn.execute(
                "SELECT seq FROM events WHERE run_id = %s ORDER BY seq", (RUN_ID,)
            )
        ]
        return load_state(conn, RUN_ID).status, types, seqs


@pytest.mark.parametrize(
    "crash_at",
    [
        "before:StepStarted",
        "after:StepStarted",
        "after:LlmRequested",
        "before:LlmResponded",
        "after:LlmResponded",
        "after:ToolRequested",
        "before:ToolResulted",
        "after:ToolResulted",
        "after:StepCompleted",
        "before:RunSucceeded",
    ],
)
def test_crash_at_named_point_then_restart(
    crash_at: str, fresh_database_url: str, start_worker: StartWorker
) -> None:
    _create(fresh_database_url, "single_tool")

    assert start_worker(crash_at).wait(timeout=60) == 137
    assert _history(fresh_database_url)[0] is RunStatus.RUNNING

    # While the dead worker's lease is live, nobody may take the run over.
    assert start_worker(None).wait(timeout=60) == 0
    assert _history(fresh_database_url)[0] is RunStatus.RUNNING

    _lease_runs_out(fresh_database_url)
    assert start_worker(None).wait(timeout=60) == 0

    status, types, seqs = _history(fresh_database_url)
    assert status is RunStatus.SUCCEEDED
    assert types == EXPECTED  # nothing missing, nothing recorded twice
    assert seqs == list(range(1, len(EXPECTED) + 1))


def test_kill_during_a_slow_llm_call_then_restart(
    fresh_database_url: str, start_worker: StartWorker
) -> None:
    _create(fresh_database_url, "slow")
    process = start_worker(None)
    try:
        # Wait until the second LLM call is in flight, then kill -9.
        _wait_for(lambda: _history(fresh_database_url)[1].count("LlmRequested") == 2)
    finally:
        process.kill()
        process.wait(timeout=10)

    _lease_runs_out(fresh_database_url)
    assert start_worker(None).wait(timeout=60) == 0

    status, types, seqs = _history(fresh_database_url)
    assert status is RunStatus.SUCCEEDED
    assert types.count("StepStarted") == 3
    assert types.count("LlmRequested") == 3
    assert types.count("ToolResulted") == 2
    assert seqs == list(range(1, len(types) + 1))
