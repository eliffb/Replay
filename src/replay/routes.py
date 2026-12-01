from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from replay.clock import SystemClock
from replay.config import DATABASE_URL
from replay.idgen import SystemIdGen
from replay.state_machine import RunStatus
from replay.store import runs
from replay.worker.agent_loop import AgentConfig

router = APIRouter()
id_gen = SystemIdGen()
clock = SystemClock()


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
        with psycopg.connect(DATABASE_URL) as conn:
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
        with psycopg.connect(DATABASE_URL) as conn:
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
        with psycopg.connect(DATABASE_URL) as conn:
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