"""A single worker: claim a run from Postgres and drive it to the end."""

import asyncio
import logging
from collections.abc import Callable
from uuid import UUID

import psycopg
from pydantic import ValidationError

from replay.clock import Clock
from replay.core.fold import InvalidEventError, RunState, apply
from replay.events import EventBase, RunFailed
from replay.faults import crash_point
from replay.llm.client import LLMClient
from replay.state_machine import RunStatus
from replay.store.runs import (
    SNAPSHOT_EVERY,
    BrokenRunError,
    claim_run,
    get_run,
    load_state,
    record_event,
)
from replay.tools.registry import ToolRegistry
from replay.worker.agent_loop import AgentConfig, drive

logger = logging.getLogger(__name__)

# Any constant works; it only has to be the same for every worker.
_WORKER_LOCK_KEY = 7_265_001


class WorkerAlreadyRunningError(Exception):
    pass


class PostgresSink:
    def __init__(
        self,
        conn: psycopg.Connection,
        run_id: UUID,
        clock: Clock,
        snapshot_every: int,
    ) -> None:
        self._conn = conn
        self._run_id = run_id
        self._clock = clock
        self._snapshot_every = snapshot_every

    async def append(self, event: EventBase, state: RunState) -> None:
        crash_point(f"before:{event.event_type}")
        # The driver is synchronous; keep the event loop free.
        await asyncio.to_thread(
            record_event,
            self._conn,
            self._run_id,
            event,
            state,
            self._clock.now(),
            self._snapshot_every,
        )
        crash_point(f"after:{event.event_type}")


class Worker:
    def __init__(
        self,
        conn: psycopg.Connection,
        llm: LLMClient,
        tools: ToolRegistry,
        clock: Clock,
        snapshot_every: int = SNAPSHOT_EVERY,
    ) -> None:
        # `conn` must be in autocommit mode; transactions are explicit.
        self._conn = conn
        self._llm = llm
        self._tools = tools
        self._clock = clock
        self._snapshot_every = snapshot_every
        self._broken: set[UUID] = set()

    async def lock(self, attempts: int = 20, delay: float = 0.5) -> None:
        """Refuse to run next to another worker.

        A Postgres advisory lock belongs to the connection, so it is released
        automatically when a worker dies. We retry briefly because the server
        may need a moment to notice that.
        """
        for _ in range(attempts):
            row = self._conn.execute(
                "SELECT pg_try_advisory_lock(%s)", (_WORKER_LOCK_KEY,)
            ).fetchone()
            if row is not None and row[0]:
                return
            await asyncio.sleep(delay)
        raise WorkerAlreadyRunningError("Another worker holds the lock")

    async def run_once(
        self, should_stop: Callable[[], bool] = lambda: False
    ) -> UUID | None:
        """Work on one run. Returns its id, or None if there is nothing to do."""
        try:
            run_id = await asyncio.to_thread(
                claim_run, self._conn, self._clock.now(), self._broken
            )
        except BrokenRunError as exc:
            # Expected for damaged data: the reason is enough, no traceback.
            logger.error("Skipping run %s: %s", exc.run_id, exc.__cause__)
            self._broken.add(exc.run_id)
            return exc.run_id
        if run_id is None:
            return None

        logger.info("Working on run %s", run_id)
        try:
            await self._execute(run_id, should_stop)
        except InvalidEventError as exc:
            # The history itself is unreadable: nothing safe to append.
            logger.error("Skipping run %s: %s", run_id, exc)
            self._broken.add(run_id)
        except psycopg.DataError:
            logger.exception("Run %s produced data Postgres rejects", run_id)
            await self._fail(run_id, "UnstorableEvent", "An event cannot be stored")
        except psycopg.Error:
            raise  # Database trouble: stop; a restart resumes the run.
        except Exception:
            logger.exception("Run %s crashed the engine", run_id)
            await self._fail(run_id, "InternalError", "Unexpected engine error")
        return run_id

    async def _execute(self, run_id: UUID, should_stop: Callable[[], bool]) -> None:
        row = await asyncio.to_thread(get_run, self._conn, run_id)
        state = await asyncio.to_thread(load_state, self._conn, run_id)
        try:
            config = AgentConfig.model_validate(row.agent_def)
        except ValidationError as exc:
            await self._fail(run_id, "InvalidRunDefinition", str(exc))
            return
        if not state.messages:
            await self._fail(
                run_id, "InvalidRunDefinition", "input.prompt must be a string"
            )
            return

        sink = PostgresSink(self._conn, run_id, self._clock, self._snapshot_every)
        state = await drive(state, config, self._llm, self._tools, sink, should_stop)
        logger.info("Run %s is %s", run_id, state.status.value)

    async def _fail(self, run_id: UUID, error_class: str, message: str) -> None:
        state = await asyncio.to_thread(load_state, self._conn, run_id)
        if state.status is not RunStatus.RUNNING:
            return
        event = RunFailed(
            run_id=str(run_id), error_class=error_class, error_message=message
        )
        sink = PostgresSink(self._conn, run_id, self._clock, self._snapshot_every)
        await sink.append(event, apply(state, event))

    async def serve(
        self,
        should_stop: Callable[[], bool],
        once: bool = False,
        poll_seconds: float = 1.0,
    ) -> None:
        """Process runs until asked to stop (or, with `once`, until idle)."""
        await self.lock()
        while not should_stop():
            if await self.run_once(should_stop) is None:
                if once:
                    return
                await asyncio.sleep(poll_seconds)
