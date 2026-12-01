from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


class MigrationError(Exception):
    def __init__(self, filename: str, cause: psycopg.Error) -> None:
        message = f"Migration {filename} failed: {cause}"
        if isinstance(
            cause, psycopg.errors.DuplicateTable | psycopg.errors.DuplicateObject
        ):
            message += (
                "\nThe database already has this object, probably created by hand. "
                "If the whole file is already applied, record it and migrate again:\n"
                "  INSERT INTO schema_migrations (filename) "
                f"VALUES ('{filename}');"
            )
        super().__init__(message)
        self.filename = filename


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
        try:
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
        except psycopg.Error as exc:
            raise MigrationError(path.name, exc) from exc

    return applied


if __name__ == "__main__":
    from replay.config import DATABASE_URL

    with psycopg.connect(DATABASE_URL) as connection:
        names = apply_migrations(connection)
    print(f"Applied: {names or 'nothing to do'}")
