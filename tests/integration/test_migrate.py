import psycopg
import pytest

from replay.migrate import MigrationError, apply_migrations


def test_applying_twice_does_nothing(fresh_database_url: str) -> None:
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        assert apply_migrations(conn) == []


@pytest.mark.parametrize(
    "filename", ["0001_init.sql", "0002_events_append_only.sql"]
)
def test_unrecorded_existing_schema_is_explained(
    fresh_database_url: str, filename: str
) -> None:
    with psycopg.connect(fresh_database_url, autocommit=True) as conn:
        conn.execute(
            "DELETE FROM schema_migrations WHERE filename = %s", (filename,)
        )

        with pytest.raises(MigrationError) as caught:
            apply_migrations(conn)

    assert caught.value.filename == filename
    assert "INSERT INTO schema_migrations" in str(caught.value)
