import threading
from contextlib import AbstractContextManager
from dataclasses import asdict
from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

from replay.clock import SystemClock
from replay.config import DATABASE_URL
from replay.events import ApprovalChoice
from replay.idgen import SystemIdGen
from replay.settings import env
from replay.state_machine import RunStatus
from replay.store import approvals, runs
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
    with _pool_lock:
        if _pool is None or _pool.conninfo != DATABASE_URL:
            close_pool()
            _pool = ConnectionPool(
                DATABASE_URL,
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


@router.post("/runs", status_code=201)
def create_run(request: CreateRunRequest) -> dict[str, str]:
    if DATABASE_URL is None:
        raise HTTPException(status_code=500, detail="DATABASE_URL is not configured")

    run_id = id_gen.new_id()
    now = clock.now()

    try:
        with connection() as conn:
            runs.create_run(
                conn,
                run_id,
                request.agent_def.model_dump(mode="json"),
                request.input.model_dump(mode="json"),
                now,
            )

        return {"id": str(run_id), "status": RunStatus.PENDING.value}

    except psycopg.Error as exc:
        raise HTTPException(
            status_code=500,
            detail="Could not create run",
        ) from exc


@router.get("/runs/{run_id}")
def get_run(run_id: UUID) -> dict[str, object]:
    if DATABASE_URL is None:
        raise HTTPException(status_code=500, detail="DATABASE_URL is not configured")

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
    if DATABASE_URL is None:
        raise HTTPException(status_code=500, detail="DATABASE_URL is not configured")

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


# No authentication yet: whoever can reach the API can approve. Local use only.
@router.post("/runs/{run_id}/approvals")
def post_approval(run_id: UUID, answer: ApprovalAnswer) -> dict[str, str]:
    with connection() as conn:
        try:
            runs.decide_approval(
                conn,
                run_id,
                answer.tool_call_id,
                answer.decision,
                answer.decided_by,
                clock.now(),
                answer.comment,
            )
        except RunNotFoundError:
            raise HTTPException(status_code=404, detail="Run not found") from None
        except runs.ApprovalError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"id": str(run_id), "status": RunStatus.RUNNING.value}
