"""Outbox, publisher, Redis Streams consumers (I7, I8). Needs Docker."""

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from redis import Redis
from redis import asyncio as aioredis
from redis.exceptions import RedisError

from replay.clock import FakeClock, SystemClock
from replay.llm.mock import MockClient
from replay.llm.types import LLMRequest, LLMResponse
from replay.queue import streams
from replay.queue.publisher import Publisher
from replay.state_machine import RunStatus
from replay.store import leases
from replay.store.runs import create_run, load_events, load_state
from replay.worker.runner import Worker, serve_all

NOW = datetime(2026, 1, 1, tzinfo=UTC)
MakeWorker = Callable[..., Worker]
GRACE = timedelta(seconds=60)


def _new_run(conn: psycopg.Connection, number: int, now: datetime = NOW) -> UUID:
    run_id = UUID(int=number)
    create_run(conn, run_id, {"model": "single_tool"}, {"prompt": "go"}, now)
    return run_id


def _unpublished(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT payload ->> 'run_id' FROM outbox WHERE published_at IS NULL ORDER BY id"
    ).fetchall()
    return [row[0] for row in rows]


def _stream(redis_url: str) -> list[str]:
    with Redis.from_url(redis_url, decode_responses=True) as client:
        return [fields["run_id"] for _id, fields in client.xrange(streams.STREAM)]


def _types(conn: psycopg.Connection, run_id: UUID) -> list[str]:
    return [event.event_type for event in load_events(conn, run_id)]


async def _serve_until_idle(
    workers: list[Worker], redis_url: str, **options: int
) -> None:
    """Run consumers until every message has been delivered and acknowledged."""
    stop = asyncio.Event()
    clients = [aioredis.Redis.from_url(redis_url) for _ in workers]
    tasks = [
        asyncio.create_task(worker.serve(client, stop.is_set, block_ms=50, **options))
        for worker, client in zip(workers, clients, strict=True)
    ]
    try:
        with Redis.from_url(redis_url, decode_responses=True) as probe:
            deadline = time.monotonic() + 30
            while True:
                groups = (
                    probe.xinfo_groups(streams.STREAM)
                    if probe.exists(streams.STREAM)
                    else []
                )
                if groups and groups[0]["lag"] == 0 and groups[0]["pending"] == 0:
                    break
                assert time.monotonic() < deadline, "consumers did not catch up"
                await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.gather(*tasks)
        for client in clients:
            await client.aclose()


# The outbox ------------------------------------------------------------------


def test_run_and_its_message_are_written_together(conn: psycopg.Connection) -> None:
    run_id = _new_run(conn, 1)
    assert _unpublished(conn) == [str(run_id)]

    with pytest.raises(psycopg.errors.UniqueViolation):
        _new_run(conn, 1)  # the second insert fails...
    assert _unpublished(conn) == [str(run_id)]  # ...and queues nothing


def test_publisher_sends_then_marks(conn: psycopg.Connection, redis_url: str) -> None:
    run_id = _new_run(conn, 1)
    with Redis.from_url(redis_url) as redis:
        publisher = Publisher(conn, redis, FakeClock(NOW))

        assert publisher.publish_once() == 1
        assert publisher.publish_once() == 0

    assert _unpublished(conn) == []
    assert _stream(redis_url) == [str(run_id)]


def test_i7_redis_down_loses_nothing(conn: psycopg.Connection, redis_url: str) -> None:
    first = _new_run(conn, 1)
    # Nothing listens on port 1: Redis is down.
    with Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5) as down:
        with pytest.raises(RedisError):
            Publisher(conn, down, FakeClock(NOW)).publish_once()
    second = _new_run(conn, 2)  # runs can still be created meanwhile
    assert _unpublished(conn) == [str(first), str(second)]

    with Redis.from_url(redis_url) as redis:  # Redis is back
        assert Publisher(conn, redis, FakeClock(NOW)).drain() == 2

    assert _unpublished(conn) == []
    assert _stream(redis_url) == [str(first), str(second)]


def test_publisher_killed_after_sending_loses_nothing(
    fresh_database_url: str, conn: psycopg.Connection, redis_url: str
) -> None:
    run_id = _new_run(conn, 1, SystemClock().now())

    def publish(crash_at: str) -> int:
        env = {
            **os.environ,
            "DATABASE_URL": fresh_database_url,
            "REDIS_URL": redis_url,
            "REPLAY_CRASH_AT": crash_at,
        }
        command = [sys.executable, "-m", "replay.queue.publisher", "--once"]
        return subprocess.run(command, env=env, timeout=60).returncode

    # Killed between XADD and marking the row: sent, but not marked.
    assert publish("after:XADD") == 137
    assert _stream(redis_url) == [str(run_id)]
    assert _unpublished(conn) == [str(run_id)]

    # The restart sends it again: at-least-once, never zero times.
    assert publish("") == 0
    assert _stream(redis_url) == [str(run_id), str(run_id)]
    assert _unpublished(conn) == []


# Consumers -------------------------------------------------------------------


async def test_end_to_end_through_redis(
    conn: psycopg.Connection, redis_url: str, make_worker: MakeWorker
) -> None:
    run_ids = [_new_run(conn, number) for number in (1, 2, 3)]
    with Redis.from_url(redis_url) as redis:
        Publisher(conn, redis, FakeClock(NOW)).drain()

    await _serve_until_idle([make_worker("w1"), make_worker("w2")], redis_url)

    for run_id in run_ids:
        assert load_state(conn, run_id).status is RunStatus.SUCCEEDED


class CountingLLM:
    """Counts real calls, and answers slowly so the workers overlap."""

    def __init__(self, inner: MockClient) -> None:
        self._inner = inner
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        await asyncio.sleep(0.2)
        return await self._inner.complete(request)


async def test_i8_same_message_three_times_runs_once(
    conn: psycopg.Connection,
    redis_url: str,
    make_worker: MakeWorker,
    mock_llm: MockClient,
) -> None:
    run_id = _new_run(conn, 1)
    with Redis.from_url(redis_url) as redis:
        streams.xadd_all(redis, [{"run_id": str(run_id)}] * 3)
    llm = CountingLLM(mock_llm)

    # Two workers compete for the three copies.
    workers = [make_worker("w1", llm=llm), make_worker("w2", llm=llm)]
    await _serve_until_idle(workers, redis_url)

    assert llm.calls == 2  # one per step: no step was executed twice
    types = _types(conn, run_id)
    assert types.count("RunStarted") == 1
    assert types.count("LlmRequested") == 2
    assert types.count("ToolResulted") == 1
    assert types[-1] == "RunSucceeded"


async def test_message_of_a_dead_consumer_is_claimed(
    conn: psycopg.Connection, redis_url: str, make_worker: MakeWorker
) -> None:
    run_id = _new_run(conn, 1)
    async with aioredis.Redis.from_url(redis_url) as redis:
        await streams.ensure_group(redis)
        await redis.xadd(streams.STREAM, {"run_id": str(run_id)})
        # A consumer takes the message and dies without acknowledging it.
        taken = await streams.read_new(redis, "dead", block_ms=100)
        assert [m.run_id for m in taken] == [run_id]

    await _serve_until_idle([make_worker("w1")], redis_url, claim_idle_ms=0)

    assert load_state(conn, run_id).status is RunStatus.SUCCEEDED


async def test_unreadable_message_is_dropped(
    conn: psycopg.Connection, redis_url: str, make_worker: MakeWorker
) -> None:
    with Redis.from_url(redis_url) as redis:
        streams.xadd_all(
            redis, [{"run_id": "not-a-uuid"}, {"run_id": str(UUID(int=9))}]
        )

    await _serve_until_idle([make_worker("w1")], redis_url)  # does not get stuck


class OverlapLLM:
    """Remembers how many calls were in flight at the same time."""

    def __init__(self, inner: MockClient) -> None:
        self._inner = inner
        self._now = 0
        self.peak = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self._now += 1
        self.peak = max(self.peak, self._now)
        try:
            await asyncio.sleep(0.2)
            return await self._inner.complete(request)
        finally:
            self._now -= 1


async def test_slots_of_one_process_work_side_by_side(
    conn: psycopg.Connection,
    redis_url: str,
    make_worker: MakeWorker,
    mock_llm: MockClient,
) -> None:
    run_ids = [_new_run(conn, number) for number in range(1, 5)]
    with Redis.from_url(redis_url) as redis:
        Publisher(conn, redis, FakeClock(NOW)).drain()
    llm = OverlapLLM(mock_llm)
    workers = [make_worker(f"w-{slot}", llm=llm) for slot in range(4)]

    def all_ended() -> bool:
        states = [load_state(conn, run_id) for run_id in run_ids]
        return all(s.status is RunStatus.SUCCEEDED for s in states)

    stop = asyncio.Event()
    async with aioredis.Redis.from_url(redis_url) as client:
        serving = asyncio.create_task(
            serve_all(workers, client, stop.is_set, block_ms=50)
        )
        try:
            async with asyncio.timeout(30):
                while not all_ended():
                    await asyncio.sleep(0.05)
        finally:
            stop.set()
            await serving

    assert llm.peak == 4
    for run_id in run_ids:
        assert _types(conn, run_id).count("LlmRequested") == 2


# The sweeper -----------------------------------------------------------------


def test_sweeper_announces_only_orphans_and_not_too_often(
    conn: psycopg.Connection, redis_url: str
) -> None:
    orphan, leased, finished = (_new_run(conn, n) for n in (1, 2, 3))
    conn.execute("UPDATE runs SET status = 'succeeded' WHERE id = %s", (finished,))
    clock = FakeClock(NOW)
    with Redis.from_url(redis_url) as redis:
        publisher = Publisher(conn, redis, clock, sweep_grace=GRACE)
        publisher.drain()  # the messages go out... and are lost, say.

        later = NOW + GRACE * 2
        clock.advance(later - NOW)
        assert leases.acquire(conn, leased, "busy", later, GRACE * 10) is not None

        assert publisher.sweep_once() == 1
        assert _unpublished(conn) == [str(orphan)]
        assert publisher.sweep_once() == 0  # already queued

        publisher.drain()
        assert publisher.sweep_once() == 0  # announced less than GRACE ago
        clock.advance(GRACE + timedelta(seconds=1))
        assert publisher.sweep_once() == 1
