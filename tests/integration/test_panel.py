"""The web panel against a real Postgres (needs Docker)."""

import importlib
from collections.abc import Callable

import psycopg
import pytest
from fastapi.testclient import TestClient

from replay.clock import SystemClock
from replay.store.runs import create_run
from replay.worker.runner import Worker

ONE = "00000000-0000-0000-0000-000000000001"
TWO = "00000000-0000-0000-0000-000000000002"
MISSING = "00000000-0000-0000-0000-000000000009"
HOSTILE = "<script>alert(1)</script> sk-abcdefghijklmnopqrstuvwx"


async def test_pages_escape_and_redact_what_runs_say(
    fresh_database_url: str,
    conn: psycopg.Connection,
    make_worker: Callable[..., Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", fresh_database_url)
    for run_id, model in ((ONE, "single_tool"), (TWO, "max_steps")):
        agent: dict[str, object] = {"model": model, "max_steps": 3}
        create_run(conn, run_id, agent, {"prompt": HOSTILE}, SystemClock().now())
    worker = make_worker(clock=SystemClock())
    await worker.run_once()
    await worker.run_once()
    client = TestClient(importlib.import_module("replay.main").app)

    listing = client.get("/panel")
    assert listing.status_code == 200 and ONE in listing.text
    assert "default-src 'none'" in listing.headers["content-security-policy"]

    page = client.get(f"/panel/runs/{ONE}")
    assert page.status_code == 200
    assert "RunSucceeded" in page.text and "call echo" in page.text
    assert "<script>" not in page.text and "&lt;script&gt;" in page.text
    assert "sk-abcdefghijklmnop" not in page.text and "[redacted]" in page.text

    difference = client.get(f"/panel/diff?old={ONE}&new={TWO}")
    assert difference.status_code == 200
    assert 'class="old"' in difference.text and 'class="new"' in difference.text
    assert "<script>" not in difference.text

    assert client.get(f"/panel/runs/{MISSING}").status_code == 404
    assert client.get(f"/panel/diff?old={ONE}&new={MISSING}").status_code == 404


async def test_a_takeover_is_listed_first_and_explained(
    fresh_database_url: str,
    conn: psycopg.Connection,
    make_worker: Callable[..., Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", fresh_database_url)
    for run_id in (ONE, TWO):
        agent: dict[str, object] = {"model": "single_tool", "max_steps": 3}
        create_run(conn, run_id, agent, {"prompt": "hi"}, SystemClock().now())
    worker = make_worker(clock=SystemClock())
    await worker.run_once()
    await worker.run_once()
    conn.execute(
        "UPDATE leases SET taken_over_from = 'dead-worker' WHERE run_id = %s", (ONE,)
    )
    conn.commit()
    client = TestClient(importlib.import_module("replay.main").app)

    listing = client.get("/panel").text
    assert listing.count("a second worker took over</span>") == 1
    assert listing.index(ONE) < listing.index(TWO)

    page = client.get(f"/panel/runs/{ONE}").text
    assert "dead-worker" in page
    assert "<code>echo</code> recorded as done 1 time" in page
    assert "took over" not in client.get(f"/panel/runs/{TWO}").text.split("<h1>")[1]
