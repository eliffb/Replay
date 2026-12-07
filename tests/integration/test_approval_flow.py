"""Week 6, I6: a waiting run survives every worker; the answer resumes it."""

import asyncio
import importlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient

from replay.clock import FakeClock
from replay.state_machine import RunStatus
from replay.store import approvals, tool_executions
from replay.store.outbox import sweep_orphans
from replay.store.runs import (
    ApprovalError,
    create_run,
    decide_approval,
    expire_approvals,
    find_runnable,
    load_events,
    load_state,
)
from replay.worker.runner import Outcome, Worker

NOW = datetime(2026, 1, 1, tzinfo=UTC)
RUN = UUID(int=1)
MakeWorker = Callable[..., Worker]


def _payment_run(conn: psycopg.Connection, **agent: object) -> None:
    definition = {"model": "payment", "allowed_tools": ["fake_payment"], **agent}
    create_run(conn, RUN, definition, {"prompt": "pay"}, NOW)


async def test_i6_waiting_run_survives_restarts_and_resumes(
    conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    _payment_run(conn)
    clock = FakeClock(NOW)

    assert await make_worker("first", clock).work_on(RUN) is Outcome.WAITING
    [question] = approvals.pending(conn)
    assert (question.tool, question.risk) == ("fake_payment", "destructive")
    assert question.arguments == {"amount": "42"}
    # Nothing was claimed, and no machinery will start it on its own.
    assert tool_executions.statuses(conn, RUN) == []
    later = NOW + timedelta(hours=1)
    assert find_runnable(conn, later) == []
    assert sweep_orphans(conn, later, timedelta(seconds=60)) == []

    # A brand new worker (nothing in memory) leaves it waiting too.
    clock.advance(timedelta(hours=1))
    second = make_worker("second", clock)
    assert await second.work_on(RUN) is Outcome.WAITING

    decide_approval(conn, RUN, question.tool_call_id, "approve", "elif", clock.now())

    assert approvals.pending(conn) == []
    assert await second.work_on(RUN) is Outcome.WORKED
    assert load_state(conn, RUN).status is RunStatus.SUCCEEDED
    assert tool_executions.statuses(conn, RUN) == [("fake_payment", "SUCCEEDED", 1)]


async def test_only_one_answer_counts(
    conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    _payment_run(conn)
    await make_worker().work_on(RUN)
    call = approvals.pending(conn)[0].tool_call_id

    with pytest.raises(ApprovalError):  # not the call that is waiting
        decide_approval(conn, RUN, "another-call", "approve", "elif", NOW)
    decide_approval(conn, RUN, call, "reject", "elif", NOW)
    with pytest.raises(ApprovalError):  # already answered
        decide_approval(conn, RUN, call, "approve", "mallory", NOW)


async def test_silence_means_no(
    conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    _payment_run(conn, approval_timeout_seconds=60)
    clock = FakeClock(NOW)
    worker = make_worker("w", clock)
    await worker.work_on(RUN)
    call = approvals.pending(conn)[0].tool_call_id

    assert expire_approvals(conn, NOW + timedelta(seconds=59)) == []
    late = NOW + timedelta(seconds=61)
    with pytest.raises(ApprovalError):  # too late to say yes
        decide_approval(conn, RUN, call, "approve", "elif", late)
    assert expire_approvals(conn, late) == [RUN]

    clock.advance(timedelta(seconds=61))
    assert await worker.work_on(RUN) is Outcome.WORKED
    denied = [e for e in load_events(conn, RUN) if e.event_type == "ToolDenied"]
    assert len(denied) == 1
    assert tool_executions.statuses(conn, RUN) == []  # never started


def test_answering_through_the_api(
    fresh_database_url: str,
    conn: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    make_worker: MakeWorker,
) -> None:
    monkeypatch.setenv("APP_NAME", "Replay")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", fresh_database_url)
    main = importlib.import_module("replay.main")
    routes = importlib.import_module("replay.routes")
    monkeypatch.setattr(routes, "DATABASE_URL", fresh_database_url)
    # The API stamps answers with the real clock, so the question must not
    # have expired by then.
    _payment_run(conn, approval_timeout_seconds=10**9)
    asyncio.run(make_worker().work_on(RUN))
    client = TestClient(main.app)

    [question] = client.get(f"/runs/{RUN}/approvals").json()
    answer = {
        "tool_call_id": question["tool_call_id"],
        "decision": "approve",
        "decided_by": "elif",
    }

    assert client.post(f"/runs/{RUN}/approvals", json=answer).status_code == 200
    assert client.post(f"/runs/{RUN}/approvals", json=answer).status_code == 409
    assert client.get(f"/runs/{UUID(int=9)}/approvals").status_code == 404
    bad = {**answer, "decision": "maybe"}
    assert client.post(f"/runs/{RUN}/approvals", json=bad).status_code == 422
    assert load_state(conn, RUN).status is RunStatus.RUNNING
