"""Leases and fencing tokens (I3): a worker that lost its lease cannot write.

Time is a FakeClock, so "the lease ran out" is a single `advance` call. A
worker whose heartbeat never fires behaves like a process frozen with SIGSTOP
(or a long GC pause): it wakes up later, believing it still owns the run.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest

from replay.clock import FakeClock
from replay.core.fold import fold
from replay.events import RunStarted
from replay.llm.mock import MockClient
from replay.llm.types import LLMRequest, LLMResponse
from replay.state_machine import RunStatus
from replay.store import leases
from replay.store.leases import LeaseLostError
from replay.store.runs import create_run, get_run, load_events, load_state, record_event
from replay.worker.runner import Outcome, Worker

NOW = datetime(2026, 1, 1, tzinfo=UTC)
MakeWorker = Callable[..., Worker]
TTL = timedelta(seconds=30)
RUN_ID = UUID(int=1)


@pytest.fixture
def run_id(conn: psycopg.Connection) -> UUID:
    create_run(conn, RUN_ID, {"model": "single_tool"}, {"prompt": "go"}, NOW)
    return RUN_ID


def test_only_one_holder_at_a_time(conn: psycopg.Connection, run_id: UUID) -> None:
    first = leases.acquire(conn, run_id, "a", NOW, TTL)

    assert first is not None and first.token == 1
    assert leases.acquire(conn, run_id, "b", NOW + TTL / 2, TTL) is None


def test_every_acquisition_gets_a_larger_token(
    conn: psycopg.Connection, run_id: UUID
) -> None:
    first = leases.acquire(conn, run_id, "a", NOW, TTL)
    assert first is not None
    leases.release(conn, first, NOW)
    second = leases.acquire(conn, run_id, "b", NOW, TTL)
    assert second is not None
    # Expiry without release works the same way.
    third = leases.acquire(conn, run_id, "c", NOW + TTL, TTL)

    assert third is not None
    assert (first.token, second.token, third.token) == (1, 2, 3)


def test_heartbeat_extends_until_expiry(conn: psycopg.Connection, run_id: UUID) -> None:
    lease = leases.acquire(conn, run_id, "a", NOW, TTL)
    assert lease is not None

    assert leases.renew(conn, lease, NOW + TTL / 2, TTL)
    # Renewed at +15 s, so still ours at +40 s...
    assert leases.acquire(conn, run_id, "b", NOW + timedelta(seconds=40), TTL) is None
    # ...but a heartbeat that comes too late cannot revive it.
    assert not leases.renew(conn, lease, NOW + timedelta(seconds=45), TTL)


def test_write_with_expired_lease_is_rejected(
    conn: psycopg.Connection, run_id: UUID
) -> None:
    lease = leases.acquire(conn, run_id, "a", NOW, TTL)
    assert lease is not None
    event = RunStarted(run_id=str(run_id))
    state = load_state(conn, run_id)

    with pytest.raises(LeaseLostError):
        record_event(conn, run_id, event, state, NOW + TTL, fencing_token=lease.token)
    assert get_run(conn, run_id).last_seq == 1


def test_write_with_old_token_is_rejected(
    conn: psycopg.Connection, run_id: UUID
) -> None:
    old = leases.acquire(conn, run_id, "a", NOW, TTL)
    later = NOW + TTL
    new = leases.acquire(conn, run_id, "b", later, TTL)
    assert old is not None and new is not None
    event = RunStarted(run_id=str(run_id))
    state = load_state(conn, run_id)

    with pytest.raises(LeaseLostError):
        record_event(conn, run_id, event, state, later, fencing_token=old.token)
    record_event(conn, run_id, event, state, later, fencing_token=new.token)
    assert get_run(conn, run_id).last_seq == 2


class FrozenLLM:
    """Hangs inside its first call until released: the frozen moment."""

    def __init__(self, inner: MockClient) -> None:
        self._inner = inner
        self.inside = asyncio.Event()
        self.wake_up = asyncio.Event()

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.inside.set()
        await self.wake_up.wait()
        return await self._inner.complete(request)


async def test_i3_zombie_worker_cannot_write_after_takeover(
    conn: psycopg.Connection,
    run_id: UUID,
    make_worker: MakeWorker,
    mock_llm: MockClient,
) -> None:
    clock = FakeClock(NOW)
    frozen = FrozenLLM(mock_llm)
    # No heartbeat during the test: the worker is frozen.
    zombie = make_worker("zombie", clock, frozen, lease_ttl=TTL, heartbeat_seconds=3600)
    rescuer = make_worker("rescuer", clock, lease_ttl=TTL)

    zombie_task = asyncio.create_task(zombie.work_on(run_id))
    await asyncio.wait_for(frozen.inside.wait(), timeout=10)
    seen_by_zombie = get_run(conn, run_id).last_seq

    # The lease runs out while the zombie is frozen; another worker takes over.
    clock.advance(TTL + timedelta(seconds=1))
    assert await rescuer.work_on(run_id) is Outcome.WORKED
    rescued = load_events(conn, run_id)

    # The zombie wakes up with an answer in hand and tries to record it.
    frozen.wake_up.set()
    assert await asyncio.wait_for(zombie_task, timeout=10) is Outcome.LOST

    final = load_events(conn, run_id)
    assert final == rescued  # not a single write from the zombie got through
    assert fold(final).status is RunStatus.SUCCEEDED
    assert seen_by_zombie == 4  # RunCreated, RunStarted, StepStarted, LlmRequested
    types = [event.event_type for event in final]
    assert types.count("LlmRequested") == 2  # the rescuer reused the first one
    assert types.count("RunStarted") == 1
