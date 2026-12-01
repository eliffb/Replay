"""Start a worker:  uv run replay worker  (or python -m replay.worker.main)."""

import argparse
import asyncio
import logging
import signal
import threading
from pathlib import Path
from types import FrameType

import httpx
import psycopg

from replay.clock import SystemClock
from replay.idgen import SystemIdGen
from replay.llm.client import LLMClient
from replay.llm.gemini import GeminiClient
from replay.llm.mock import MockClient
from replay.logging import setup_logging
from replay.settings import database_url, env
from replay.tools.builtin import default_registry
from replay.worker.runner import Worker

logger = logging.getLogger(__name__)


def _install_stop_handlers() -> threading.Event:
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
    stop = _install_stop_handlers()
    provider = env("LLM_PROVIDER", "mock")
    base_url = (
        "" if provider == "gemini" else env("LLM_BASE_URL", "http://localhost:8001")
    )
    tools = default_registry(Path(env("REPLAY_SANDBOX", ".sandbox")), {})

    with psycopg.connect(database_url(), autocommit=True) as conn:
        async with httpx.AsyncClient(base_url=base_url) as http:
            llm: LLMClient
            if provider == "gemini":
                llm = GeminiClient(env("GEMINI_API_KEY", ""), http, SystemIdGen())
            else:
                llm = MockClient(http)
            worker = Worker(conn, llm, tools, SystemClock())
            await worker.serve(stop.is_set, once=once)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="exit when idle")
    args = parser.parse_args()
    setup_logging()
    asyncio.run(run_worker(once=args.once))


if __name__ == "__main__":
    main()
