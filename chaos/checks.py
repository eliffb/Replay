"""What must still be true after the chaos, read from Postgres and from the
files that stand for the outside world."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import psycopg

from replay.core.fold import InvalidEventError
from replay.store.runs import load_state

# (idempotency key, text) per side effect that really happened, per tool.
Effects = Mapping[str, list[tuple[str, str]]]


@dataclass(frozen=True)
class Check:
    name: str
    problems: list[str]

    @property
    def ok(self) -> bool:
        return not self.problems


def _rows(conn: psycopg.Connection, query: str) -> list[tuple[object, ...]]:
    return conn.execute(query.encode()).fetchall()


def check_all(
    conn: psycopg.Connection, effects: Effects, accepted: Iterable[str]
) -> list[Check]:
    """`accepted`: run ids the API said yes to."""
    stored = {str(r[0]): str(r[1]) for r in _rows(conn, "SELECT id, status FROM runs")}

    missing = [f"{run} is gone" for run in accepted if run not in stored]

    unsettled = [
        f"{run} is still {status}"
        for run, status in stored.items()
        if status in ("pending", "running")
    ]
    asked = {
        str(r[0])
        for r in _rows(
            conn,
            "SELECT run_id FROM approvals "
            "WHERE decision IS NULL AND kind = 'unknown_outcome'",
        )
    }
    unsettled += [
        f"{run} waits for approval without a question about an unknown outcome"
        for run, status in stored.items()
        if status == "waiting_approval" and run not in asked
    ]

    given_up = [
        f"{run} is {status}"
        for run, status in stored.items()
        if status in ("failed", "dead")
    ]

    broken = [
        f"{r[0]}: events are not numbered 1..{r[1]}"
        for r in _rows(
            conn,
            "SELECT r.id, r.last_seq FROM runs r LEFT JOIN events e "
            "ON e.run_id = r.id GROUP BY r.id, r.last_seq "
            "HAVING count(e.seq) <> r.last_seq OR max(e.seq) <> r.last_seq",
        )
    ]
    for run, status in stored.items():
        try:
            told = load_state(conn, run).status.value
        except InvalidEventError as exc:
            broken.append(f"{run}: {exc}")
            continue
        if told != status:
            broken.append(f"{run}: the events say {told}, the table says {status}")

    calls = {
        str(r[0]): (str(r[1]), str(r[2]), str(r[3]))  # key: run, tool, status
        for r in _rows(
            conn,
            "SELECT idempotency_key, run_id, tool, status FROM tool_executions",
        )
    }
    happened = Counter(key for entries in effects.values() for key, _ in entries)
    twice = [
        f"call {key[:12]} happened {count} times"
        for key, count in happened.items()
        if count > 1
    ]
    per_run = Counter(
        calls[key][0] for key in happened.elements() if key in calls
    )
    twice += [
        f"{run} had {count} side effects"
        for run, count in per_run.items()
        if count > 1
    ]

    unexplained = [
        f"effect {key[:12]} has no recorded call"
        for key in happened
        if key not in calls
    ]
    unexplained += [
        f"{run}: {tool} is recorded as done but nothing happened"
        for key, (run, tool, status) in calls.items()
        if tool in effects and status == "SUCCEEDED" and not happened[key]
    ]

    queued = _rows(
        conn,
        "SELECT id FROM outbox WHERE published_at IS NULL "
        "AND (available_at IS NULL OR available_at <= now())",
    )
    unsent = [f"outbox row {r[0]} was never sent" for r in queued]

    return [
        Check("I5  no accepted run is lost", missing),
        Check("I5  every run ended or asks a person", unsettled),
        Check("    no run was given up", given_up),
        Check("I1  histories are whole and match the state", broken),
        Check("I2  no side effect happened twice", twice),
        Check("I2  records and effects agree", unexplained),
        Check("I7  nothing is stuck in the outbox", unsent),
    ]
