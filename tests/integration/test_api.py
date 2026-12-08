"""The HTTP API against a real Postgres (needs Docker)."""

import importlib

import psycopg
import pytest
from fastapi.testclient import TestClient


def test_create_and_read_a_run(
    fresh_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_NAME", "Replay")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", fresh_database_url)
    main = importlib.import_module("replay.main")
    routes = importlib.import_module("replay.routes")
    monkeypatch.setattr(routes, "DATABASE_URL", fresh_database_url)
    client = TestClient(main.app)

    body = {"agent_def": {"model": "single_tool"}, "input": {"prompt": "hi"}}
    created = client.post("/runs", json=body)

    assert created.status_code == 201
    run_id = created.json()["id"]
    assert client.get(f"/runs/{run_id}").json()["status"] == "pending"
    events = client.get(f"/runs/{run_id}/events").json()
    assert [event["type"] for event in events] == ["RunCreated"]
    invalid = client.post("/runs", json={"agent_def": {}, "input": {}})
    assert invalid.status_code == 422


def test_requests_share_connections_and_survive_losing_one(
    fresh_database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_NAME", "Replay")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", fresh_database_url)
    monkeypatch.setenv("REPLAY_API_POOL", "1")
    routes = importlib.import_module("replay.routes")
    monkeypatch.setattr(routes, "DATABASE_URL", fresh_database_url)

    def backend() -> int:
        with routes.connection() as conn:
            return int(conn.info.backend_pid)

    try:
        first = backend()
        assert {backend() for _ in range(10)} == {first}

        # Postgres drops the connection, as it would when it restarts.
        with psycopg.connect(fresh_database_url, autocommit=True) as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", (first,))
        assert backend() != first
    finally:
        routes.close_pool()
