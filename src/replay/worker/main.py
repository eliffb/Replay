"""Start a worker:  uv run replay worker  (or python -m replay.worker.main).

Without --once it consumes the Redis queue; with --once it works through
what Postgres has and exits, no Redis needed.
"""

import argparse
import asyncio
import logging
import os
import signal
import socket
import threading
from datetime import timedelta
from pathlib import Path
from types import FrameType

import httpx
import psycopg
from redis import asyncio as aioredis

from replay.clock import SystemClock
from replay.idgen import SystemIdGen
from replay.llm.client import LLMClient
from replay.llm.gemini import GeminiClient
from replay.llm.mock import MockClient
from replay.llm.ratelimit import RateLimitedClient, TokenBucket
from replay.logging import setup_logging
from replay.obs import metrics
from replay.obs.setup import setup_telemetry
from replay.settings import database_url, env, redis_url
from replay.tools.builtin import default_registry
from replay.tools.mcp import load_config, register_mcp_tools
from replay.worker.runner import Worker

logger = logging.getLogger(__name__)


def install_stop_handlers() -> threading.Event:
    """First signal: finish the current action, then exit. Second: exit now."""
    stop = threading.Event()

    def handle(signum: int, frame: FrameType | None) -> None:
        if stop.is_set():
            raise SystemExit(130)
        logger.info("Stopping after the current action")
        stop.set()

    signal.signal(signal.SIGINT, handle)
    signal.signal(signal.SIGTERM, handle)
    return stop


async def run_worker(once: bool = False) -> None:
    stop = install_stop_handlers()
    setup_telemetry("replay-worker")
    metrics.prices()  # a broken price file should stop the start, not a run
    metrics.start_from_zero()
    provider = env("LLM_PROVIDER", "mock")
    base_url = (
        "" if provider == "gemini" else env("LLM_BASE_URL", "http://localhost:8001")
    )
    tools = default_registry(Path(env("REPLAY_SANDBOX", ".sandbox")), {})

    mcp_config = env("REPLAY_MCP_CONFIG", "")
    if mcp_config:
        await register_mcp_tools(tools, load_config(Path(mcp_config)))

    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    lease_ttl = timedelta(seconds=float(env("REPLAY_LEASE_SECONDS", "30")))

    # LLM calls per second over all workers; 0 means no limit.
    rate = float(env("REPLAY_LLM_RATE", "0"))
    burst = int(env("REPLAY_LLM_BURST", "5"))

    with (
        psycopg.connect(database_url(), autocommit=True) as conn,
        psycopg.connect(database_url(), autocommit=True) as lease_conn,
    ):
        async with httpx.AsyncClient(base_url=base_url) as http:
            llm: LLMClient
            if provider == "gemini":
                llm = GeminiClient(env("GEMINI_API_KEY", ""), http, SystemIdGen())
            else:
                llm = MockClient(http)
            limiter_redis = aioredis.Redis.from_url(redis_url())
            if rate > 0:
                bucket = TokenBucket(limiter_redis, "replay:llm-rate", rate, burst)
                llm = RateLimitedClient(llm, bucket)
            worker = Worker(
                conn,
                lease_conn,
                llm,
                tools,
                SystemClock(),
                worker_id,
                lease_ttl=lease_ttl,
            )
            logger.info("Worker %s started", worker_id)
            try:
                if once:
                    await worker.drain(stop.is_set)
                    return
                redis = aioredis.Redis.from_url(redis_url())
                try:
                    await worker.serve(redis, stop.is_set)
                finally:
                    await redis.aclose()
            finally:
                await limiter_redis.aclose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="exit when idle")
    args = parser.parse_args()
    setup_logging()
    asyncio.run(run_worker(once=args.once))


if __name__ == "__main__":
    main()
