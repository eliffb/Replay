"""Settings of the worker and the CLI, from the environment or a .env file."""

import os

from dotenv import load_dotenv

# The local database started by `docker compose --profile core up`.
DEV_DATABASE_URL = "postgresql://replay:replay_dev@localhost:5432/replay"
# The local Redis started by `docker compose --profile queue up`.
DEV_REDIS_URL = "redis://localhost:6379/0"


def env(name: str, default: str) -> str:
    """A setting. NAME_FILE names a file that holds the value (a Docker secret).

    A secret in a file does not show up in `docker inspect` or in the list of
    a process's environment variables.
    """
    load_dotenv()
    path = os.environ.get(f"{name}_FILE")
    if path:
        try:
            with open(path, encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError as exc:
            raise ValueError(f"{name}_FILE is {path!r}, which cannot be read") from exc
    return os.environ.get(name, default)


def database_url() -> str:
    return env("DATABASE_URL", DEV_DATABASE_URL)


def redis_url() -> str:
    return env("REDIS_URL", DEV_REDIS_URL)
