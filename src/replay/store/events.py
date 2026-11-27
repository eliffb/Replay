from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from replay.events import EventBase


class RunNotFoundError(Exception):
    pass


def append_event(
    conn: psycopg.Connection,
    run_id: UUID | str,
    event: EventBase,
    now: datetime,
) -> int:
    """Append one event to a run's log and return its seq.

    Runs inside the caller's transaction. The runs row is locked with
    FOR UPDATE, so writers to the same run are serialized (ADR-001) and
    seq is gap-free and monotonic.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT last_seq FROM runs WHERE id = %s FOR UPDATE",
            (run_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise RunNotFoundError(str(run_id))

        seq: int = row[0] + 1

        cur.execute(
            """
            INSERT INTO events (
                run_id, seq, type, schema_version, payload, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                run_id,
                seq,
                event.event_type,
                event.schema_version,
                Jsonb(event.model_dump(mode="json")),
                now,
            ),
        )
        cur.execute(
            "UPDATE runs SET last_seq = %s, updated_at = %s WHERE id = %s",
            (seq, now, run_id),
        )

    return seq
