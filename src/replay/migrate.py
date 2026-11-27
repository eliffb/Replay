from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def apply_migrations(
    conn: psycopg.Connection,
    directory: Path = MIGRATIONS_DIR,
) -> list[str]:
    """Apply not-yet-applied *.sql files in name order; return applied names."""
    applied: list[str] = []

    with conn.transaction():
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(filename text PRIMARY KEY)"
        )

    for path in sorted(directory.glob("*.sql")):
        with conn.transaction():
            done = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE filename = %s",
                (path.name,),
            ).fetchone()
            if done is not None:
                continue
            conn.execute(path.read_text(encoding="utf-8").encode())
            conn.execute(
                "INSERT INTO schema_migrations (filename) VALUES (%s)",
                (path.name,),
            )
            applied.append(path.name)

    return applied


if __name__ == "__main__":
    from replay.config import DATABASE_URL

    with psycopg.connect(DATABASE_URL) as connection:
        names = apply_migrations(connection)
    print(f"Applied: {names or 'nothing to do'}")
