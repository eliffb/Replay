"""The chaos test's checks must notice what they claim to check."""

from collections.abc import Callable

import psycopg

from chaos.checks import Effects, check_all
from replay.clock import SystemClock
from replay.store.runs import create_run
from replay.tools.builtin import ledger_entries
from replay.worker.runner import Worker

RUN = "00000000-0000-0000-0000-000000000001"


def _failed(conn: psycopg.Connection, effects: Effects) -> list[str]:
    return [c.name.split()[0] for c in check_all(conn, effects, [RUN]) if not c.ok]


async def test_each_broken_invariant_is_reported(
    conn: psycopg.Connection,
    make_worker: Callable[..., Worker],
    tmp_path: object,
) -> None:
    agent: dict[str, object] = {
        "model": "payment",
        "allowed_tools": ["fake_payment"],
        "approval_risks": [],
    }
    create_run(conn, RUN, agent, {"prompt": "pay"}, SystemClock().now())
    await make_worker().run_once()
    conn.execute("UPDATE outbox SET published_at = now()")
    ledger = tmp_path / "payments.log"  # type: ignore[operator]
    effects = {"fake_payment": ledger_entries(ledger)}
    assert len(effects["fake_payment"]) == 1
    assert _failed(conn, effects) == []

    twice = {"fake_payment": effects["fake_payment"] * 2}
    assert _failed(conn, twice) == ["I2"]
    assert _failed(conn, {"fake_payment": []}) == ["I2"]
    stray = {"fake_payment": [*effects["fake_payment"], ("nobody", "charged 1")]}
    assert _failed(conn, stray) == ["I2"]

    lost = check_all(conn, effects, [RUN, "never-stored"])
    assert not lost[0].ok

    conn.execute("UPDATE runs SET status = 'running'")
    assert _failed(conn, effects) == ["I5", "I1"]
    conn.execute("UPDATE runs SET status = 'dead'")
    assert _failed(conn, effects) == ["no", "I1"]
    conn.execute("UPDATE runs SET status = 'succeeded', last_seq = last_seq + 1")
    assert _failed(conn, effects) == ["I1"]
    conn.execute("UPDATE runs SET last_seq = last_seq - 1")

    conn.execute("UPDATE outbox SET published_at = NULL")
    assert _failed(conn, effects) == ["I7"]


def test_the_outbox_check_ignores_messages_not_due_yet(
    conn: psycopg.Connection,
) -> None:
    conn.execute(
        "INSERT INTO outbox (topic, payload, created_at, available_at) "
        "VALUES ('runs', '{}', now(), now() + interval '1 hour')"
    )
    assert [c for c in check_all(conn, {}, []) if not c.ok] == []
