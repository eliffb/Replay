import logging
import threading
from contextlib import AbstractContextManager
from dataclasses import asdict
from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException, Query, Request
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

from replay.clock import SystemClock
from replay.core.fold import InvalidEventError
from replay.events import ApprovalChoice
from replay.idgen import SystemIdGen
from replay.settings import database_url, env
from replay.state_machine import RunStatus
from replay.store import approvals, dead_letters, runs, tool_executions
from replay.store.events import RunNotFoundError
from replay.worker.agent_loop import AgentConfig

router = APIRouter()
id_gen = SystemIdGen()
clock = SystemClock()

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def connection() -> AbstractContextManager[psycopg.Connection]:
    """A pooled, autocommit connection. Opening one per request costs a new
    Postgres process and a password check; under load that was the bottleneck.
    """
    global _pool
    url = database_url()
    with _pool_lock:
        if _pool is None or _pool.conninfo != url:
            close_pool()
            _pool = ConnectionPool(
                url,
                min_size=1,
                max_size=int(env("REPLAY_API_POOL", "10")),
                kwargs={"autocommit": True},
                # Replace a connection that died, e.g. when Postgres restarted.
                check=ConnectionPool.check_connection,
                timeout=5,
                open=True,
            )
        return _pool.connection()


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1)


class CreateRunRequest(BaseModel):
    agent_def: AgentConfig
    input: RunInput


logger = logging.getLogger(__name__)


def actor(request: Request) -> str | None:
    """Who the token says is calling; None when the API is not protected."""
    user: str | None = getattr(request.state, "user", None)
    return user


@router.post("/runs", status_code=201)
def create_run(body: CreateRunRequest, request: Request) -> dict[str, str]:
    run_id = id_gen.new_id()
    now = clock.now()

    try:
        with connection() as conn:
            runs.create_run(
                conn,
                run_id,
                body.agent_def.model_dump(mode="json"),
                body.input.model_dump(mode="json"),
                now,
            )
        logger.info("Run %s created by %s", run_id, actor(request) or "-")

        return {"id": str(run_id), "status": RunStatus.PENDING.value}

    except psycopg.Error as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not create run",
        ) from exc


_LIMIT = Query(default=20, ge=1, le=500)


@router.get("/runs")
def list_runs(limit: int = _LIMIT) -> list[dict[str, object]]:
    """Newest first."""
    with connection() as conn:
        return [asdict(row) for row in runs.list_runs(conn, limit)]


@router.get("/runs/{run_id}/state")
def get_state(run_id: UUID) -> dict[str, object]:
    """The state rebuilt from the events, and the tool calls."""
    with connection() as conn:
        try:
            runs.get_run(conn, run_id)
            state = runs.load_state(conn, run_id)
        except RunNotFoundError:
            raise HTTPException(status_code=404, detail="Run not found") from None
        except InvalidEventError as exc:
            raise HTTPException(
                status_code=409, detail=f"Unreadable history: {exc}"
            ) from None
        calls = tool_executions.statuses(conn, run_id)
    return {
        "status": state.status.value,
        "step_no": state.step_no,
        "total_tokens": state.total_tokens,
        "output": state.output,
        "error_class": state.error_class,
        "error_message": state.error_message,
        "attempts": state.attempts,
        "retry_at": state.retry_at,
        "tool_calls": [
            {"tool": tool, "status": status, "attempt": attempt}
            for tool, status, attempt in calls
        ],
    }


@router.get("/approvals")
def list_approvals(limit: int = _LIMIT) -> list[dict[str, object]]:
    """Every open question, oldest first."""
    with connection() as conn:
        return [asdict(q) for q in approvals.pending(conn, limit=limit)]


@router.get("/dlq")
def list_dead_letters(limit: int = _LIMIT) -> list[dict[str, object]]:
    with connection() as conn:
        return [asdict(x) for x in dead_letters.open_letters(conn, limit)]


@router.post("/runs/{run_id}/requeue")
def requeue_run(run_id: UUID, request: Request) -> dict[str, str]:
    logger.info("Requeue of %s asked by %s", run_id, actor(request) or "-")
    with connection() as conn:
        try:
            runs.requeue(conn, run_id, clock.now())
        except RunNotFoundError:
            raise HTTPException(status_code=404, detail="Run not found") from None
        except runs.NotDeadError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"id": str(run_id)}


@router.get("/runs/{run_id}")
def get_run(run_id: UUID) -> dict[str, object]:
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, status, agent_def, input,
                           last_seq, created_at, updated_at
                    FROM runs
                    WHERE id = %s
                    """,
                    (run_id,),
                )
                row = cur.fetchone()

        if row is None:
            raise HTTPException(status_code=404, detail="Run not found")

        return {
            "id": str(row[0]),
            "status": row[1],
            "agent_def": row[2],
            "input": row[3],
            "last_seq": row[4],
            "created_at": row[5],
            "updated_at": row[6],
        }

    except psycopg.Error as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not retrieve run",
        ) from exc


@router.get("/runs/{run_id}/events")
def get_run_events(run_id: UUID) -> list[dict[str, object]]:
    try:
        with connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM runs WHERE id = %s",
                    (run_id,),
                )
                run_exists = cur.fetchone()

                if run_exists is None:
                    raise HTTPException(
                        status_code=404,
                        detail="Run not found",
                    )

                cur.execute(
                    """
                    SELECT seq, type, schema_version, payload, created_at
                    FROM events
                    WHERE run_id = %s
                    ORDER BY seq ASC
                    """,
                    (run_id,),
                )
                rows = cur.fetchall()

        return [
            {
                "seq": row[0],
                "type": row[1],
                "schema_version": row[2],
                "payload": row[3],
                "created_at": row[4],
            }
            for row in rows
        ]

    except psycopg.Error as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not retrieve run events",
        ) from exc


class ApprovalAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_call_id: str = Field(min_length=1)
    decision: ApprovalChoice
    decided_by: str = Field(min_length=1, max_length=100)
    comment: str = Field(default="", max_length=2000)


@router.get("/runs/{run_id}/approvals")
def get_approvals(run_id: UUID) -> list[dict[str, object]]:
    """The open question of a run, if it is waiting."""
    with connection() as conn:
        try:
            runs.get_run(conn, run_id)
        except RunNotFoundError:
            raise HTTPException(status_code=404, detail="Run not found") from None
        return [asdict(question) for question in approvals.pending(conn, run_id)]


@router.post("/runs/{run_id}/approvals")
def post_approval(
    run_id: UUID, answer: ApprovalAnswer, request: Request
) -> dict[str, str]:
    # With named tokens the record says who really answered, whatever the
    # client wrote in `decided_by`.
    decided_by = actor(request) or answer.decided_by
    with connection() as conn:
        try:
            runs.decide_approval(
                conn,
                run_id,
                answer.tool_call_id,
                answer.decision,
                decided_by,
                clock.now(),
                answer.comment,
            )
        except RunNotFoundError:
            raise HTTPException(status_code=404, detail="Run not found") from None
        except runs.ApprovalError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
    logger.info("Approval of %s: %s by %s", run_id, answer.decision, decided_by)
    return {"id": str(run_id), "status": RunStatus.RUNNING.value}
