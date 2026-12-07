"""Week 5 against a real Postgres and Redis: retries, DLQ, tool claims."""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from redis import asyncio as aioredis

from replay.clock import FakeClock
from replay.llm.client import LLMClient
from replay.llm.errors import LLMServerError
from replay.llm.mock import MockClient
from replay.llm.ratelimit import TokenBucket
from replay.llm.types import LLMRequest, LLMResponse
from replay.state_machine import RunStatus
from replay.store import dead_letters, leases, tool_executions
from replay.store.outbox import publish_batch, sweep_orphans
from replay.store.runs import (
    NotDeadError,
    create_run,
    find_runnable,
    get_run,
    load_events,
    load_state,
    requeue,
    start_run,
)
from replay.tools.claims import ToolIntent
from replay.tools.registry import (
    RetryableToolError,
    SideEffect,
    Tool,
    ToolArguments,
    ToolContext,
    ToolRegistry,
)
from replay.worker.agent_loop import AgentConfig, drive
from replay.worker.runner import Outcome, PostgresSink, Worker

NOW = datetime(2026, 1, 1, tzinfo=UTC)
TTL = timedelta(seconds=30)
RUN = UUID(int=1)
MakeWorker = Callable[..., Worker]


class FlakyLLM:
    """Fails the first `failures` calls with a 500."""

    def __init__(self, inner: LLMClient, failures: int) -> None:
        self.inner = inner
        self.failures = failures

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if self.failures > 0:
            self.failures -= 1
            raise LLMServerError("500")
        return await self.inner.complete(request)


def _create(conn: psycopg.Connection, **agent: object) -> None:
    create_run(
        conn, RUN, {"model": "single_tool", **agent}, {"prompt": "go"}, NOW
    )


def _sent(conn: psycopg.Connection, now: datetime) -> int:
    """Publish what is due and say how many messages that was."""
    sent: list[dict[str, str]] = []

    def send(batch: Sequence[dict[str, str]]) -> None:
        sent.extend(batch)

    publish_batch(conn, send, now)
    return len(sent)


async def test_a_retry_waits_for_its_time(
    conn: psycopg.Connection, make_worker: MakeWorker, mock_llm: MockClient
) -> None:
    _create(conn, retry_base_seconds=100, retry_max_seconds=100)
    assert _sent(conn, NOW) == 1
    clock = FakeClock(NOW)
    worker = make_worker("w", clock, FlakyLLM(mock_llm, 1))

    assert await worker.work_on(RUN) is Outcome.WAITING
    state = load_state(conn, RUN)
    assert state.retry_at is not None and state.retry_at > NOW
    seen = get_run(conn, RUN).last_seq

    # Too early: nothing is published, offered, swept or written.
    assert _sent(conn, NOW) == 0
    assert find_runnable(conn, NOW) == []
    assert sweep_orphans(conn, NOW, timedelta(0)) == []
    assert await worker.work_on(RUN) is Outcome.WAITING
    assert get_run(conn, RUN).last_seq == seen

    clock.advance(timedelta(seconds=101))
    assert _sent(conn, clock.now()) == 1
    assert await worker.work_on(RUN) is Outcome.WORKED
    assert load_state(conn, RUN).status is RunStatus.SUCCEEDED


async def test_t6_dead_after_the_budget_then_requeued(
    conn: psycopg.Connection, make_worker: MakeWorker, mock_llm: MockClient
) -> None:
    _create(conn, max_attempts=3, retry_base_seconds=1, retry_max_seconds=1)
    clock = FakeClock(NOW)
    worker = make_worker("w", clock, FlakyLLM(mock_llm, 3))

    outcomes = []
    for _ in range(3):
        outcomes.append(await worker.work_on(RUN))
        clock.advance(timedelta(seconds=2))

    assert outcomes == [Outcome.WAITING, Outcome.WAITING, Outcome.WORKED]
    assert get_run(conn, RUN).status == "dead"
    [letter] = dead_letters.open_letters(conn)
    assert (letter.run_id, letter.error_class) == (RUN, "LLMServerError")
    assert find_runnable(conn, clock.now()) == []
    assert await worker.work_on(RUN) is Outcome.DONE

    requeue(conn, RUN, clock.now())

    assert dead_letters.open_letters(conn) == []
    assert await worker.work_on(RUN) is Outcome.WORKED
    assert load_state(conn, RUN).status is RunStatus.SUCCEEDED
    with pytest.raises(NotDeadError):
        requeue(conn, RUN, clock.now())


def test_a_run_that_never_progresses_is_given_up(
    conn: psycopg.Connection,
) -> None:
    _create(conn)
    now = NOW
    # Every claim is followed by the worker dying before it records anything.
    for _ in range(10):
        lease = leases.acquire(conn, RUN, "dies", now, TTL)
        assert lease is not None
        state = start_run(conn, RUN, lease.token, now, max_stalls=3)
        if state.status is not RunStatus.RUNNING:
            break
        now += TTL + timedelta(seconds=1)

    assert get_run(conn, RUN).status == "dead"
    types = [event.event_type for event in load_events(conn, RUN)]
    assert types == ["RunCreated", "RunStarted", "RunDead"]
    assert dead_letters.open_letters(conn)[0].error_class == "NoProgress"


async def test_tool_calls_are_recorded(
    conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    _create(conn)

    assert await make_worker().work_on(RUN) is Outcome.WORKED

    assert tool_executions.statuses(conn, RUN) == [("echo", "SUCCEEDED", 1)]


async def test_a_refused_call_stays_safe_to_repeat_after_dying(
    conn: psycopg.Connection, mock_llm: MockClient
) -> None:
    async def refuse(arguments: ToolArguments, context: ToolContext) -> str:
        raise RetryableToolError("503")

    tools = ToolRegistry()
    tools.register(
        Tool(
            name="echo",  # the name the scenario asks for
            description="always busy",
            parameters={"type": "object"},
            handler=refuse,
            side_effect=SideEffect.WRITE,
            idempotent=False,
            reconcile=None,
        )
    )
    _create(conn)
    lease = leases.acquire(conn, RUN, "w", NOW, TTL)
    assert lease is not None
    state = start_run(conn, RUN, lease.token, NOW)
    sink = PostgresSink(conn, lease, FakeClock(NOW), 4)
    config = AgentConfig(
        model="single_tool", max_attempts=2, allowed_tools=["echo"]
    )
    while state.status is RunStatus.RUNNING:
        state = await drive(state, config, mock_llm, tools, sink)

    assert state.status is RunStatus.DEAD
    assert tool_executions.statuses(conn, RUN) == [("echo", "FAILED", 2)]


def test_claim_states(conn: psycopg.Connection) -> None:
    _create(conn)
    intent = ToolIntent("key", str(RUN), 1, "c1", "echo", "v", {"text": "x"})

    assert tool_executions.claim(conn, intent, NOW).status == "run"
    # Somebody claimed it and never reported back.
    assert tool_executions.claim(conn, intent, NOW).status == "unknown"
    assert tool_executions.statuses(conn, RUN) == [("echo", "UNKNOWN", 1)]
    assert tool_executions.claim(conn, intent, NOW, rerun=True).status == "run"
    tool_executions.finish(conn, "key", "result", False, NOW)
    again = tool_executions.claim(conn, intent, NOW)
    assert (again.status, again.content) == ("done", "result")


def test_a_zombie_cannot_even_start_a_tool(conn: psycopg.Connection) -> None:
    _create(conn)
    old = leases.acquire(conn, RUN, "zombie", NOW, TTL)
    later = NOW + TTL + timedelta(seconds=1)
    assert old is not None
    assert leases.acquire(conn, RUN, "rescuer", later, TTL) is not None
    intent = ToolIntent("key", str(RUN), 1, "c1", "echo", "v", {})

    with pytest.raises(leases.LeaseLostError):
        tool_executions.claim(conn, intent, later, old.token)

    assert tool_executions.statuses(conn, RUN) == []


async def test_rate_limit_bucket(redis_url: str) -> None:
    redis = aioredis.Redis.from_url(redis_url)
    try:
        # Almost no refill: after the burst of two the bucket is empty.
        bucket = TokenBucket(redis, "test:bucket", rate=0.001, burst=2)
        assert await bucket.take() == 0
        assert await bucket.take() == 0
        assert 900 < await bucket.take() <= 1000
    finally:
        await redis.aclose()
