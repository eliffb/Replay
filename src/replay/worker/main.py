"""Start a worker:  uv run replay worker  (or python -m replay.worker.main).

Without --once it consumes the Redis queue; with --once it works through
what Postgres has and exits, no Redis needed.

One process works on several runs at once (--concurrency): a run spends most
of its time waiting for a model or a tool.
"""

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from types import FrameType

import httpx
import psycopg
from redis import asyncio as aioredis

from replay.clock import SystemClock
from replay.idgen import SystemIdGen
from replay.llm.client import LLMClient
from replay.llm.factory import (
    build_client,
    http_base_url,
    provider_name,
    request_timeout,
)
from replay.llm.ratelimit import RateLimitedClient, TokenBucket
from replay.logging import setup_logging
from replay.obs import metrics
from replay.obs.setup import setup_telemetry
from replay.settings import database_url, env, redis_url
from replay.tools.builtin import default_registry
from replay.tools.mcp import load_config, register_mcp_tools
from replay.worker.runner import Worker, serve_all

logger = logging.getLogger(__name__)

# Runs one process works on at once; each costs two Postgres connections.
DEFAULT_CONCURRENCY = 8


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


async def run_worker(once: bool = False, concurrency: int | None = None) -> None:
    if concurrency is None:
        concurrency = int(env("REPLAY_CONCURRENCY", str(DEFAULT_CONCURRENCY)))
    if concurrency < 1:
        raise SystemExit("The concurrency must be at least 1")
    slots = 1 if once else concurrency
    # The database calls run in threads: enough for every slot and its heartbeat.
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=2 * slots + 4)
    )
    stop = install_stop_handlers()
    setup_telemetry("replay-worker")
    metrics.prices()  # a broken price file should stop the start, not a run
    metrics.start_from_zero()
    try:  # a typo in the settings should stop the start, not a run
        provider = provider_name()
        seconds = request_timeout()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if provider == "mock":
        logger.info("Model service: the mock server")
    else:
        logger.info("Model service: %s (a request may take %gs)", provider, seconds)
    tools = default_registry(Path(env("REPLAY_SANDBOX", ".sandbox")), {})

    mcp_config = env("REPLAY_MCP_CONFIG", "")
    if mcp_config:
        await register_mcp_tools(tools, load_config(Path(mcp_config)))

    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    lease_ttl = timedelta(seconds=float(env("REPLAY_LEASE_SECONDS", "30")))

    # LLM calls per second over all workers; 0 means no limit.
    rate = float(env("REPLAY_LLM_RATE", "0"))
    burst = int(env("REPLAY_LLM_BURST", "5"))

    with contextlib.ExitStack() as connections:

        def connect() -> psycopg.Connection:
            return connections.enter_context(
                psycopg.connect(database_url(), autocommit=True)
            )

        async with httpx.AsyncClient(base_url=http_base_url(provider)) as http:
            llm: LLMClient = build_client(provider, http, SystemIdGen())
            limiter_redis = aioredis.Redis.from_url(redis_url())
            if rate > 0:
                bucket = TokenBucket(limiter_redis, "replay:llm-rate", rate, burst)
                llm = RateLimitedClient(llm, bucket)
            # A slot is a whole worker with its own connections and its own
            # name, so leases tell the slots of one process apart.
            workers = [
                Worker(
                    connect(),
                    connect(),
                    llm,
                    tools,
                    SystemClock(),
                    worker_id if slots == 1 else f"{worker_id}-{slot}",
                    lease_ttl=lease_ttl,
                )
                for slot in range(slots)
            ]
            logger.info("Worker %s started, %d runs at once", worker_id, slots)
            try:
                if once:
                    await workers[0].drain(stop.is_set)
                    return
                redis = aioredis.Redis.from_url(redis_url())
                try:
                    # How long a dead consumer's message stays with it.
                    idle = float(env("REPLAY_CLAIM_IDLE_SECONDS", "60"))
                    await serve_all(
                        workers, redis, stop.is_set, claim_idle_ms=int(idle * 1000)
                    )
                finally:
                    await redis.aclose()
            finally:
                await limiter_redis.aclose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="exit when idle")
    parser.add_argument("--concurrency", type=int, help="runs at once")
    args = parser.parse_args()
    setup_logging()
    asyncio.run(run_worker(once=args.once, concurrency=args.concurrency))


if __name__ == "__main__":
    main()
