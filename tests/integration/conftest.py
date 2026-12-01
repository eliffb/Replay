from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4  # noqa: TID251 - test fixtures only

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from testcontainers.community.postgres import PostgresContainer

from replay.migrate import apply_migrations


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
