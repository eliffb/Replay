"""Publisher process: outbox rows to Redis, plus the orphan sweeper.

    uv run replay publisher [--once]

Redis being down only delays messages: rows stay in the outbox until a
publish succeeds (I7).
"""

import argparse
import logging
import time
from collections.abc import Callable
from datetime import timedelta

import psycopg
from redis import Redis
from redis.exceptions import RedisError

from replay.clock import Clock, SystemClock
from replay.logging import setup_logging
from replay.obs import metrics
from replay.obs.setup import setup_telemetry
from replay.queue.streams import xadd_all
from replay.settings import database_url, redis_url
from replay.store import health
from replay.store.outbox import publish_batch, sweep_orphans
from replay.store.runs import expire_approvals

logger = logging.getLogger(__name__)


class Publisher:
    def __init__(
        self,
        conn: psycopg.Connection,
        redis: Redis,
        clock: Clock,
        sweep_grace: timedelta = timedelta(seconds=60),
    ) -> None:
        # `conn` must be in autocommit mode; transactions are explicit.
        self._conn = conn
        self._redis = redis
        self._clock = clock
        self._sweep_grace = sweep_grace

    def publish_once(self) -> int:
        """Publish one batch. Raises RedisError if Redis is unreachable."""
        return publish_batch(
            self._conn, lambda batch: xadd_all(self._redis, batch), self._clock.now()
        )

    def sweep_once(self) -> int:
        for run_id in expire_approvals(self._conn, self._clock.now()):
            logger.warning("Nobody answered for run %s in time; rejected", run_id)
        run_ids = sweep_orphans(self._conn, self._clock.now(), self._sweep_grace)
        for run_id in run_ids:
            logger.warning("Run %s has no owner; announcing it again", run_id)
        return len(run_ids)

    def sample_health(self) -> None:
        """Set the gauges that describe the whole system."""
        now = health.read(self._conn, self._clock.now())
        metrics.outbox_pending.set(now.outbox_pending)
        metrics.outbox_lag.set(now.outbox_lag_seconds)
        metrics.dlq_depth.set(now.dlq_depth)
        metrics.approvals_pending.set(now.approvals_pending)
        for status, count in now.runs.items():
            metrics.runs_current.set(count, {"status": status})

    def drain(self) -> int:
        """Publish until the outbox is empty."""
        total = 0
        while sent := self.publish_once():
            total += sent
        return total

    def serve(
        self,
        should_stop: Callable[[], bool],
        poll_seconds: float = 0.2,
        sweep_seconds: float = 15.0,
        sample_seconds: float = 5.0,
    ) -> None:
        next_sweep = next_sample = 0.0
        delay = poll_seconds
        while not should_stop():
            # Postgres only, so the numbers keep coming while Redis is down.
            if time.monotonic() >= next_sample:
                self.sample_health()
                next_sample = time.monotonic() + sample_seconds
            try:
                if time.monotonic() >= next_sweep:
                    self.sweep_once()
                    next_sweep = time.monotonic() + sweep_seconds
                sent = self.publish_once()
                delay = poll_seconds
            except RedisError as exc:
                # The rows stay in the outbox; back off and try again.
                delay = min(max(delay * 2, 1.0), 30.0)
                logger.warning("Redis unavailable (%s); retrying in %.0fs", exc, delay)
                sent = 0
            if not sent:
                time.sleep(delay)


def run_publisher(once: bool = False) -> None:
    from replay.worker.main import install_stop_handlers

    stop = install_stop_handlers()
    setup_telemetry("replay-publisher")
    redis = Redis.from_url(redis_url())
    try:
        with psycopg.connect(database_url(), autocommit=True) as conn:
            publisher = Publisher(conn, redis, SystemClock())
            if once:
                publisher.sweep_once()
                logger.info("Published %d messages", publisher.drain())
                publisher.sample_health()
                return
            logger.info("Publisher started")
            publisher.serve(stop.is_set)
    finally:
        redis.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="publish and exit")
    args = parser.parse_args()
    setup_logging()
    run_publisher(once=args.once)


if __name__ == "__main__":
    main()
