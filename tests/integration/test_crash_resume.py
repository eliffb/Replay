"""Week 3 acceptance: kill the worker mid-run, restart it, the run finishes.

Real worker processes, a real HTTP mock server and a real Postgres.
"""

import os
import random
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
from replay.store import approvals
from replay.store.runs import (
    create_run,
    decide_approval,
    load_events,
    load_state,
)
from replay.tools.builtin import ledger_entries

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


# The scenarios that use a tool with side effects must be allowed to.
PERMISSIONS: dict[str, dict[str, object]] = {
    "payment": {"allowed_tools": ["fake_payment"], "approval_risks": []},
    "email": {"allowed_tools": ["fake_email"]},
}


def _agent(model: str) -> dict[str, object]:
    return {"model": model, **PERMISSIONS.get(model, {})}


def _create(url: str, model: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        create_run(
            conn, RUN_ID, _agent(model), {"prompt": "go"}, SystemClock().now()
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


# --- Week 5, I2: a side effect is never seen twice ---------------------------

# Where a worker can die around a tool call.
TOOL_POINTS = [
    "after:ToolRequested",
    "after:ToolClaim",
    "after:side-effect",
    "before:ToolResulted",
    "after:ToolResulted",
]


@pytest.mark.parametrize("crash_at", TOOL_POINTS)
def test_t7_payment_happens_exactly_once(
    crash_at: str,
    fresh_database_url: str,
    start_worker: StartWorker,
    tmp_path: Path,
) -> None:
    _create(fresh_database_url, "payment")

    assert start_worker(crash_at).wait(timeout=60) == 137
    _lease_runs_out(fresh_database_url)
    assert start_worker(None).wait(timeout=60) == 0

    assert _history(fresh_database_url)[0] is RunStatus.SUCCEEDED
    assert len(ledger_entries(tmp_path / "payments.log")) == 1


@pytest.mark.parametrize(
    ("crash_at", "status", "sent"),
    [
        # Never claimed: certainly not sent, so it is safe to send.
        ("after:ToolRequested", RunStatus.SUCCEEDED, 1),
        # Claimed: nobody can tell. Both of these must ask a human.
        ("after:ToolClaim", RunStatus.WAITING_APPROVAL, 0),
        ("after:side-effect", RunStatus.WAITING_APPROVAL, 1),
        ("after:ToolResulted", RunStatus.SUCCEEDED, 1),
    ],
)
def test_t7_unknown_email_is_never_resent_blindly(
    crash_at: str,
    status: RunStatus,
    sent: int,
    fresh_database_url: str,
    start_worker: StartWorker,
    tmp_path: Path,
) -> None:
    _create(fresh_database_url, "email")

    assert start_worker(crash_at).wait(timeout=60) == 137
    _lease_runs_out(fresh_database_url)
    assert start_worker(None).wait(timeout=60) == 0
    assert start_worker(None).wait(timeout=60) == 0  # and stays that way

    assert _history(fresh_database_url)[0] is status
    assert len(ledger_entries(tmp_path / "emails.log")) == sent


@pytest.mark.parametrize(
    "crash_at", ["before:ApprovalRequested", "after:ApprovalRequested"]
)
def test_i6_killed_while_asking_then_approved(
    crash_at: str,
    fresh_database_url: str,
    start_worker: StartWorker,
    tmp_path: Path,
) -> None:
    definition: dict[str, object] = {
        "model": "payment",
        "allowed_tools": ["fake_payment"],
    }
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        create_run(conn, RUN_ID, definition, {"prompt": "go"}, SystemClock().now())

    assert start_worker(crash_at).wait(timeout=60) == 137
    _lease_runs_out(fresh_database_url)
    assert start_worker(None).wait(timeout=60) == 0
    assert start_worker(None).wait(timeout=60) == 0  # restarts change nothing
    assert _history(fresh_database_url)[0] is RunStatus.WAITING_APPROVAL
    assert ledger_entries(tmp_path / "payments.log") == []

    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        [question] = approvals.pending(conn)
        decide_approval(
            conn,
            RUN_ID,
            question.tool_call_id,
            "approve",
            "elif",
            SystemClock().now(),
        )
    assert start_worker(None).wait(timeout=60) == 0

    assert _history(fresh_database_url)[0] is RunStatus.SUCCEEDED
    assert len(ledger_entries(tmp_path / "payments.log")) == 1


ALL_POINTS = [
    "before:StepStarted",
    "after:StepStarted",
    "after:LlmRequested",
    "before:LlmResponded",
    "after:LlmResponded",
    *TOOL_POINTS,
    *TOOL_POINTS,  # twice as likely: this is where it matters
    "after:StepCompleted",
    "before:RunSucceeded",
]


@pytest.mark.chaos
def test_i2_hundred_kills_no_double_side_effect(
    fresh_database_url: str, start_worker: StartWorker, tmp_path: Path
) -> None:
    """uv run pytest -m chaos -s   (a few minutes)"""
    rng = random.Random(int(os.environ.get("CHAOS_SEED", "1")))
    wanted = int(os.environ.get("CHAOS_KILLS", "100"))
    kills = 0
    results: dict[tuple[str, str, int], int] = {}
    number = 0

    while kills < wanted:
        number += 1
        run_id = UUID(int=number)
        model = rng.choice(["payment", "email"])
        ledger = tmp_path / f"{model}s.log"
        before = len(ledger_entries(ledger))
        with psycopg.connect(fresh_database_url, autocommit=True) as conn:
            create_run(
                conn,
                run_id,
                _agent(model),
                {"prompt": "go"},
                SystemClock().now(),
            )

        status = RunStatus.PENDING
        for _ in range(40):
            crash_at = rng.choice(ALL_POINTS) if kills < wanted else None
            code = start_worker(crash_at).wait(timeout=60)
            assert code in (0, 137)
            if code == 137:
                kills += 1
                _lease_runs_out(fresh_database_url)
            with psycopg.connect(fresh_database_url, autocommit=True) as conn:
                status = load_state(conn, run_id).status
            if status not in (RunStatus.PENDING, RunStatus.RUNNING):
                break

        effects = len(ledger_entries(ledger)) - before
        key = (model, status.value, effects)
        results[key] = results.get(key, 0) + 1
        assert effects <= 1, f"run {number}: the side effect happened {effects} times"
        # I5: every run ends somewhere; success means the effect really happened.
        assert status in (
            RunStatus.SUCCEEDED,
            RunStatus.WAITING_APPROVAL,
            RunStatus.DEAD,
        )
        if status is RunStatus.SUCCEEDED:
            assert effects == 1

    print(f"\n{kills} kills over {number} runs")
    for (model, status_name, effects), count in sorted(results.items()):
        print(f"  {model:<8} {status_name:<17} effects={effects}  runs={count}")
