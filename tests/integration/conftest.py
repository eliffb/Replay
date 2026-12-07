from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4  # noqa: TID251 - test fixtures only

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from redis import Redis
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from mock_llm.server import create_app
from replay.clock import Clock, FakeClock
from replay.llm.client import LLMClient
from replay.llm.mock import MockClient
from replay.migrate import apply_migrations
from replay.tools.builtin import default_registry
from replay.tools.registry import ToolRegistry
from replay.worker.runner import Worker

NOW = datetime(2026, 1, 1, tzinfo=UTC)
MakeWorker = Callable[..., Worker]


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    with PostgresContainer("postgres:16") as postgres:
        url = (
            f"postgresql://{postgres.username}:{postgres.password}"
            f"@{postgres.get_container_host_ip()}:{postgres.get_exposed_port(5432)}"
            f"/{postgres.dbname}"
        )
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
        yield url


@pytest.fixture(scope="session")
def redis_server() -> Iterator[str]:
    with RedisContainer("redis:7") as redis:
        yield (
            f"redis://{redis.get_container_host_ip()}:{redis.get_exposed_port(6379)}/0"
        )


@pytest.fixture
def redis_url(redis_server: str) -> str:
    """The shared Redis, emptied for each test."""
    with Redis.from_url(redis_server) as client:
        client.flushdb()
    return redis_server


@pytest.fixture
def conn(fresh_database_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(fresh_database_url, autocommit=True) as connection:
        yield connection


@pytest.fixture
def fresh_database_url(database_url: str) -> str:
    """An empty, migrated database: workers claim any pending run they see."""
    name = f"test_{uuid4().hex}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = f"{database_url.rsplit('/', 1)[0]}/{name}"
    with psycopg.connect(url) as conn:
        apply_migrations(conn)
    return url


@pytest.fixture
def run_id(database_url: str) -> UUID:
    new_id = uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with psycopg.connect(database_url) as conn:
        conn.execute(
            "INSERT INTO runs (id, status, agent_def, input, last_seq, "
            "created_at, updated_at) VALUES (%s, 'pending', %s, %s, 0, %s, %s)",
            (new_id, Jsonb({}), Jsonb({}), now, now),
        )
    return new_id


@pytest.fixture
async def mock_llm() -> AsyncIterator[MockClient]:
    """The mock LLM server, in process."""
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as http:
        yield MockClient(http)


@pytest.fixture
def make_worker(
    fresh_database_url: str, mock_llm: MockClient, tmp_path: Path
) -> Iterator[MakeWorker]:
    """Build workers on the fresh database, each with its own connections."""
    connections: list[psycopg.Connection] = []

    def make(
        worker_id: str = "w1",
        clock: Clock | None = None,
        llm: LLMClient | None = None,
        tools: ToolRegistry | None = None,
        **options: object,
    ) -> Worker:
        conn, lease_conn = (
            psycopg.connect(fresh_database_url, autocommit=True) for _ in range(2)
        )
        connections.extend([conn, lease_conn])
        return Worker(
            conn,
            lease_conn,
            llm or mock_llm,
            tools or default_registry(tmp_path, {}),
            clock or FakeClock(NOW),
            worker_id,
            snapshot_every=4,
            **options,  # type: ignore[arg-type]
        )

    yield make
    for connection in connections:
        connection.close()
