"""A worker: take a run under a lease and drive it as far as it goes.

Any number of workers may run side by side. Who works on a run is decided
only by the lease in Postgres; every write carries the lease's fencing token,
so a worker that lost its lease (paused, slow, cut off) cannot write (I3).
"""

import asyncio
import contextlib
import enum
import logging
import random
from collections.abc import Callable, Sequence
from datetime import timedelta
from uuid import UUID

import psycopg
from pydantic import ValidationError
from redis import asyncio as aioredis
from redis.exceptions import RedisError

from replay.clock import Clock
from replay.core.fold import InvalidEventError, RunState, apply
from replay.events import EventBase, RunFailed
from replay.faults import crash_point
from replay.llm.client import LLMClient
from replay.obs import metrics, tracing
from replay.queue import streams
from replay.retry import RetryPolicy
from replay.state_machine import RunStatus
from replay.store import tool_executions
from replay.store.events import RunNotFoundError
from replay.store.leases import Lease, LeaseLostError, acquire, release, renew
from replay.store.runs import (
    MAX_STALLS,
    SNAPSHOT_EVERY,
    BrokenRunError,
    bury_broken_run,
    find_runnable,
    get_run,
    load_state,
    record_event,
    start_run,
    trace_context,
)
from replay.tools.claims import Claim, ToolIntent
from replay.tools.registry import ToolRegistry
from replay.worker.agent_loop import AgentConfig, drive

logger = logging.getLogger(__name__)

StopCheck = Callable[[], bool]


class Outcome(enum.Enum):
    WORKED = "worked"  # the run reached its end
    STOPPED = "stopped"  # asked to stop; the run is still unfinished
    DONE = "done"  # the run had already ended; nothing to do
    BUSY = "busy"  # another worker holds the lease
    LOST = "lost"  # our lease ran out while working; another worker took over
    WAITING = "waiting"  # for a retry time or for a human
    BROKEN = "broken"  # unreadable history: moved to the dead letter queue
    MISSING = "missing"  # no such run


async def serve_all(
    workers: Sequence["Worker"],
    redis: aioredis.Redis,
    should_stop: StopCheck,
    block_ms: int = 1000,
    claim_idle_ms: int = 60_000,
) -> None:
    """Consume with several workers side by side, one run each. They are as
    independent as separate processes, so each needs its own connections.
    If one of them fails, all are cancelled."""
    async with asyncio.TaskGroup() as group:
        for worker in workers:
            group.create_task(
                worker.serve(redis, should_stop, block_ms, claim_idle_ms)
            )


class PostgresSink:
    def __init__(
        self,
        conn: psycopg.Connection,
        lease: Lease,
        clock: Clock,
        snapshot_every: int,
    ) -> None:
        self._conn = conn
        self._lease = lease
        self._clock = clock
        self._snapshot_every = snapshot_every

    async def append(self, event: EventBase, state: RunState) -> None:
        crash_point(f"before:{event.event_type}")
        # The driver is synchronous; keep the event loop free.
        await asyncio.to_thread(
            record_event,
            self._conn,
            self._lease.run_id,
            event,
            state,
            self._clock.now(),
            self._snapshot_every,
            self._lease.token,
        )
        crash_point(f"after:{event.event_type}")

    async def claim_tool(self, intent: ToolIntent, rerun: bool = False) -> Claim:
        claim = await asyncio.to_thread(
            tool_executions.claim,
            self._conn,
            intent,
            self._clock.now(),
            self._lease.token,
            rerun,
        )
        crash_point("after:ToolClaim")
        return claim

    async def mark_tool_unknown(self, intent: ToolIntent) -> None:
        await asyncio.to_thread(
            tool_executions.mark_unknown,
            self._conn,
            intent,
            self._clock.now(),
            self._lease.token,
        )


class Worker:
    def __init__(
        self,
        conn: psycopg.Connection,
        lease_conn: psycopg.Connection,
        llm: LLMClient,
        tools: ToolRegistry,
        clock: Clock,
        worker_id: str,
        *,
        lease_ttl: timedelta = timedelta(seconds=30),
        heartbeat_seconds: float | None = None,
        snapshot_every: int = SNAPSHOT_EVERY,
        max_stalls: int = MAX_STALLS,
        rng: random.Random | None = None,
    ) -> None:
        # Both connections must be in autocommit mode; transactions are
        # explicit. The heartbeat has its own connection so that it never
        # lands inside a transaction of the run.
        self._conn = conn
        self._lease_conn = lease_conn
        self._llm = llm
        self._tools = tools
        self._clock = clock
        self._worker_id = worker_id
        self._lease_ttl = lease_ttl
        self._heartbeat_seconds = (
            heartbeat_seconds
            if heartbeat_seconds is not None
            else lease_ttl.total_seconds() / 3
        )
        self._snapshot_every = snapshot_every
        self._max_stalls = max_stalls
        self._retry = RetryPolicy(clock, rng or random.Random())

    # One run ---------------------------------------------------------------

    async def work_on(
        self,
        run_id: UUID,
        should_stop: StopCheck = lambda: False,
        traceparent: str | None = None,
    ) -> Outcome:
        """Lease the run, drive it, release it. Safe to call for any run id,
        any number of times, from any number of workers.

        `traceparent` is the one the queue message carried, if any.
        """
        try:
            lease = await asyncio.to_thread(
                acquire,
                self._lease_conn,
                run_id,
                self._worker_id,
                self._clock.now(),
                self._lease_ttl,
            )
        except RunNotFoundError:
            return Outcome.MISSING
        if lease is None:
            return Outcome.BUSY

        lost = asyncio.Event()
        heartbeat = asyncio.create_task(self._heartbeat(lease, lost))
        try:
            traceparent = tracing.join(
                await asyncio.to_thread(trace_context, self._lease_conn, run_id),
                traceparent,
            )
            attributes: tracing.Attributes = {
                "replay.run_id": str(run_id),
                "replay.worker_id": self._worker_id,
                "replay.fencing_token": lease.token,
            }
            with tracing.span("run.work", attributes, traceparent) as span:
                self._announce(lease)
                outcome = await self._run_leased(
                    lease, lambda: should_stop() or lost.is_set()
                )
                span.set_attribute("replay.outcome", outcome.value)
                return outcome
        except LeaseLostError:
            metrics.lease_lost.add(1)
            logger.warning("Lost the lease on run %s; another worker owns it", run_id)
            return Outcome.LOST
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            try:
                await asyncio.to_thread(
                    release, self._lease_conn, lease, self._clock.now()
                )
            except psycopg.Error:
                logger.warning("Could not release run %s; it will expire", run_id)

    def _announce(self, lease: Lease) -> None:
        """A span that ends at once: it is sent even if we die later."""
        attributes: tracing.Attributes = {
            "replay.worker_id": self._worker_id,
            "replay.fencing_token": lease.token,
        }
        name = "lease.acquire"
        if lease.taken_over_from is not None:
            name = "lease.takeover"
            attributes["replay.previous_worker_id"] = lease.taken_over_from
            metrics.lease_takeovers.add(1)
            logger.warning(
                "Taking over run %s from %s", lease.run_id, lease.taken_over_from
            )
        with tracing.span(name, attributes):
            pass

    async def _heartbeat(self, lease: Lease, lost: asyncio.Event) -> None:
        """Extend the lease while we work. It only runs if the event loop is
        free, so blocking calls must go through `asyncio.to_thread`."""
        while True:
            await asyncio.sleep(self._heartbeat_seconds)
            try:
                alive = await asyncio.to_thread(
                    renew, self._lease_conn, lease, self._clock.now(), self._lease_ttl
                )
            except psycopg.Error:
                logger.warning("Heartbeat for run %s failed", lease.run_id)
                continue  # Retry; if this goes on, the lease runs out.
            if not alive:
                lost.set()
                return

    async def _run_leased(self, lease: Lease, should_stop: StopCheck) -> Outcome:
        run_id = lease.run_id
        try:
            state = await asyncio.to_thread(
                start_run,
                self._conn,
                run_id,
                lease.token,
                self._clock.now(),
                self._max_stalls,
            )
        except BrokenRunError as exc:
            return await self._bury(lease, str(exc.__cause__))
        if state.status is RunStatus.WAITING_APPROVAL:
            return Outcome.WAITING
        if state.status is not RunStatus.RUNNING:
            return Outcome.DONE
        if state.retry_at is not None and state.retry_at > self._clock.now():
            return Outcome.WAITING  # its own message arrives when it is due

        logger.info("Working on run %s", run_id)
        try:
            state = await self._execute(lease, state, should_stop)
        except LeaseLostError:
            raise
        except InvalidEventError as exc:
            return await self._bury(lease, str(exc))
        except psycopg.DataError:
            logger.exception("Run %s produced data Postgres rejects", run_id)
            await self._fail(lease, "UnstorableEvent", "An event cannot be stored")
            return Outcome.WORKED
        except psycopg.Error:
            raise  # Database trouble: stop; the run continues after a restart.
        except Exception:
            logger.exception("Run %s crashed the engine", run_id)
            await self._fail(lease, "InternalError", "Unexpected engine error")
            return Outcome.WORKED
        if state.status is RunStatus.WAITING_APPROVAL:
            return Outcome.WAITING
        if state.status is RunStatus.RUNNING:
            if should_stop() or state.retry_at is None:
                return Outcome.STOPPED
            return Outcome.WAITING
        return Outcome.WORKED

    async def _bury(self, lease: Lease, reason: str) -> Outcome:
        # Expected for damaged data: the reason is enough, no traceback.
        logger.error("Run %s is unreadable; moved to the DLQ: %s", lease.run_id, reason)
        await asyncio.to_thread(
            bury_broken_run,
            self._conn,
            lease.run_id,
            reason,
            lease.token,
            self._clock.now(),
        )
        return Outcome.BROKEN

    async def _execute(
        self, lease: Lease, state: RunState, should_stop: StopCheck
    ) -> RunState:
        row = await asyncio.to_thread(get_run, self._conn, lease.run_id)
        try:
            config = AgentConfig.model_validate(row.agent_def)
        except ValidationError as exc:
            return await self._fail(lease, "InvalidRunDefinition", str(exc))
        if not state.messages:
            return await self._fail(
                lease, "InvalidRunDefinition", "input.prompt must be a string"
            )

        sink = PostgresSink(self._conn, lease, self._clock, self._snapshot_every)
        state = await drive(
            state, config, self._llm, self._tools, sink, should_stop, self._retry
        )
        logger.info("Run %s is %s", lease.run_id, state.status.value)
        return state

    async def _fail(self, lease: Lease, error_class: str, message: str) -> RunState:
        state = await asyncio.to_thread(load_state, self._conn, lease.run_id)
        if state.status is not RunStatus.RUNNING:
            return state
        event = RunFailed(
            run_id=str(lease.run_id), error_class=error_class, error_message=message
        )
        state = apply(state, event)
        sink = PostgresSink(self._conn, lease, self._clock, self._snapshot_every)
        await sink.append(event, state)
        return state

    # Without a queue: look in Postgres --------------------------------------

    async def run_once(self, should_stop: StopCheck = lambda: False) -> UUID | None:
        """Work on one run found in Postgres. None if there is nothing to do."""
        candidates = await asyncio.to_thread(
            find_runnable, self._conn, self._clock.now()
        )
        for run_id in candidates:
            if await self.work_on(run_id, should_stop) is not Outcome.BUSY:
                return run_id
        return None

    async def drain(self, should_stop: StopCheck) -> None:
        """Work until Postgres has no unowned, unfinished run (`--once`)."""
        while not should_stop():
            if await self.run_once(should_stop) is None:
                return

    # With the queue: Redis Streams -------------------------------------------

    async def serve(
        self,
        redis: aioredis.Redis,
        should_stop: StopCheck,
        block_ms: int = 1000,
        claim_idle_ms: int = 60_000,
    ) -> None:
        """Consume run messages until asked to stop.

        A message is acknowledged once handling it needs nothing more from
        us. If we die first, it stays pending and another worker claims it
        after `claim_idle_ms`. The publisher's sweeper covers everything else.
        """
        delay = 1.0
        group_ready = False
        while not should_stop():
            try:
                if not group_ready:
                    await streams.ensure_group(redis)
                    group_ready = True
                messages = await streams.claim_stale(
                    redis, self._worker_id, claim_idle_ms
                ) or await streams.read_new(redis, self._worker_id, block_ms)
            except RedisError as exc:
                # Postgres still has everything; just wait for Redis.
                logger.warning("Redis unavailable (%s); retrying in %.0fs", exc, delay)
                group_ready = False
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)
                continue
            delay = 1.0
            for message in messages:
                await self._handle(redis, message, should_stop)

    async def _handle(
        self, redis: aioredis.Redis, message: streams.Message, should_stop: StopCheck
    ) -> None:
        if message.run_id is None:
            logger.warning("Dropping unreadable message %s", message.id)
            outcome = Outcome.MISSING
        else:
            outcome = await self.work_on(
                message.run_id, should_stop, message.traceparent
            )
        if outcome is Outcome.STOPPED:
            return  # Leave it pending: another worker picks it up.
        try:
            await streams.ack(redis, message)
        except RedisError:
            logger.warning("Could not acknowledge %s; it may come again", message.id)
