"""Settings of the worker and the CLI, from the environment or a .env file."""

import os

from dotenv import load_dotenv

# The local database started by `docker compose --profile core up`.
DEV_DATABASE_URL = "postgresql://replay:replay_dev@localhost:5432/replay"
# The local Redis started by `docker compose --profile queue up`.
DEV_REDIS_URL = "redis://localhost:6379/0"


def env(name: str, default: str) -> str:
    load_dotenv()
    return os.environ.get(name, default)


def database_url() -> str:
    return env("DATABASE_URL", DEV_DATABASE_URL)


def redis_url() -> str:
    return env("REDIS_URL", DEV_REDIS_URL)
