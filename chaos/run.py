"""Break things while runs are flowing, then check the invariants.

    uv run python chaos/run.py                 # everything, about 5 minutes
    uv run python chaos/run.py --only redis    # one fault
    uv run python chaos/run.py --keep          # leave the stack up afterwards

Exit code 0 only if every check passed.
"""

import argparse
import itertools
import random
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import psycopg

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))

from chaos.checks import Effects, check_all  # noqa: E402
from replay.sdk import ApiError, ReplayClient  # noqa: E402

DSN = "postgresql://replay:replay_chaos@127.0.0.1:55433/replay"
API = "http://127.0.0.1:18000"
TOXIPROXY = "http://127.0.0.1:18474"
LEDGERS = {"fake_payment": "payments.log", "fake_email": "emails.log"}
_RETRY = {"max_attempts": 12, "retry_base_seconds": 1, "retry_max_seconds": 10}
AGENTS = [
    {
        "model": "chaos_payment",
        "allowed_tools": ["fake_payment"],
        "approval_risks": [],
        **_RETRY,
    },
    {"model": "chaos_email", "allowed_tools": ["fake_email"], **_RETRY},
    {"model": "chaos_echo", **_RETRY},
]

_started = time.monotonic()
_report: list[str] = []


def say(message: str) -> None:
    seconds = int(time.monotonic() - _started)
    line = f"[{seconds // 60:02}:{seconds % 60:02}] {message}"
    _report.append(line)
    print(line, flush=True)


def docker(*args: str) -> str:
    done = subprocess.run(
        ["docker", "compose", "-f", str(HERE / "compose.yaml"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode:
        raise SystemExit(f"docker compose {' '.join(args)} failed:\n{done.stderr}")
    return done.stdout


def count(query: str) -> int | None:
    """None while the database cannot be reached."""
    try:
        with psycopg.connect(DSN, connect_timeout=2) as conn:
            row = conn.execute(query.encode()).fetchone()
        return int(row[0]) if row else 0
    except psycopg.Error:
        return None


def calls_in_the_window() -> int:
    """Wait until some tool is between its side effect and its record."""
    query = (
        "SELECT count(*) FROM tool_executions "
        "WHERE status = 'RUNNING' AND tool IN ('fake_payment', 'fake_email')"
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if found := count(query):
            return found
        time.sleep(0.05)
    return 0


class Load:
    """New runs through the SDK at a steady rate, whatever breaks."""

    def __init__(self, rate: float, seed: int) -> None:
        self.accepted: list[str] = []
        self.refused = 0
        self._interval = 1 / rate
        self._rng = random.Random(seed)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._send, daemon=True)

    def _send(self) -> None:
        with ReplayClient(API, timeout=10) as client:
            while not self._stop.wait(self._interval):
                try:
                    agent = self._rng.choice(AGENTS)
                    self.accepted.append(client.start_run("go", agent))
                except (ApiError, httpx.HTTPError):
                    self.refused += 1  # the caller was told: not a lost run

    def __enter__(self) -> "Load":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()


# The faults -----------------------------------------------------------------


def kill_one_worker() -> None:
    in_window = calls_in_the_window()
    say(f"kill -9 one of two workers ({in_window} tool calls not yet recorded)")
    subprocess.run(["docker", "kill", "replay-chaos-worker-1"], capture_output=True)
    time.sleep(8)
    docker("start", "worker")
    say("the worker is back")


def kill_all_workers() -> None:
    in_window = calls_in_the_window()
    say(f"kill -9 every worker ({in_window} tool calls not yet recorded)")
    docker("kill", "worker")
    time.sleep(8)
    docker("start", "worker")
    say("the workers are back")


def outage(service: str, seconds: float) -> Callable[[], None]:
    def fault() -> None:
        say(f"kill {service} for {seconds:.0f}s")
        docker("kill", service)
        time.sleep(seconds)
        docker("start", service)
        say(f"{service} is back")

    return fault


def latency(proxy: str, milliseconds: int, seconds: float) -> Callable[[], None]:
    def fault() -> None:
        say(f"add {milliseconds} ms to {proxy} for {seconds:.0f}s")
        toxics = f"{TOXIPROXY}/proxies/{proxy}/toxics"
        toxic = {
            "name": "slow",
            "type": "latency",
            "attributes": {"latency": milliseconds},
        }
        httpx.post(toxics, json=toxic).raise_for_status()
        time.sleep(seconds)
        httpx.delete(f"{toxics}/slow").raise_for_status()
        say(f"{proxy} is fast again")

    return fault


FAULTS: dict[str, Callable[[], None]] = {
    "worker": kill_one_worker,
    "all-workers": kill_all_workers,
    "redis": outage("redis", 10),
    "postgres": outage("postgres", 8),
    "llm": outage("mock-llm", 10),
    "slow-llm": latency("llm", 3000, 10),
    "slow-database": latency("postgres", 100, 15),
}


def read_effects() -> Effects:
    effects: dict[str, list[tuple[str, str]]] = {}
    for tool, name in LEDGERS.items():
        text = docker(
            "exec", "-T", "worker", "sh", "-c",
            f"cat /sandbox/{name} 2>/dev/null || true",
        )  # fmt: skip
        effects[tool] = [
            (key, rest)
            for key, _, rest in (line.partition("\t") for line in text.splitlines())
        ]
    return effects


def wait_until_settled(timeout: float) -> None:
    deadline = time.monotonic() + timeout
    for turn in itertools.count():
        left = count(
            "SELECT count(*) FROM runs WHERE status IN ('pending', 'running')"
        )
        if left == 0 or time.monotonic() > deadline:
            return
        if turn % 20 == 0:
            say(f"waiting: {left} runs not finished")
        time.sleep(0.5)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=list(FAULTS), action="append")
    parser.add_argument("--rate", type=float, default=2.0, help="new runs per second")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--report", type=Path, help="also write the output here")
    args = parser.parse_args()

    say("starting a fresh stack")
    docker("down", "-v", "--remove-orphans")
    if not args.no_build:
        docker("build", "api")
    docker("up", "-d", "--wait", "postgres", "redis", "toxiproxy")
    docker("run", "--rm", "-T", "migrate")
    docker("up", "-d", "--wait", "mock-llm", "api", "publisher", "worker")

    with Load(args.rate, args.seed) as load:
        say(f"load: {args.rate:g} new runs a second")
        time.sleep(8)
        for name in args.only or FAULTS:
            FAULTS[name]()
            time.sleep(10)
    say(f"load stopped: {len(load.accepted)} accepted, {load.refused} refused")
    wait_until_settled(timeout=300)

    docker("up", "-d", "--wait", "worker")  # the ledgers are read through one
    effects = read_effects()
    say(
        "side effects that happened: "
        + ", ".join(f"{len(done)} {tool}" for tool, done in effects.items())
    )
    with psycopg.connect(DSN, autocommit=True) as conn:
        checks = check_all(conn, effects, load.accepted)
        statuses = conn.execute(
            "SELECT status, count(*) FROM runs GROUP BY 1 ORDER BY 1"
        ).fetchall()
        takeovers = conn.execute(
            "SELECT count(*) FROM leases WHERE taken_over_from IS NOT NULL"
        ).fetchone()
        retries = conn.execute(
            "SELECT count(*) FROM events WHERE type = 'RetryScheduled'"
        ).fetchone()
    assert takeovers is not None and retries is not None

    say("runs: " + ", ".join(f"{n} {status}" for status, n in statuses))
    say(f"runs taken over from a dead worker: {takeovers[0]}, retries: {retries[0]}")
    for check in checks:
        say(f"{'PASS' if check.ok else 'FAIL'}  {check.name}")
        for problem in check.problems[:5]:
            say(f"        {problem}")

    if args.report:
        args.report.write_text(chr(10).join(_report) + chr(10), encoding="utf-8")
    if not args.keep:
        docker("down", "-v", "--remove-orphans")
    sys.exit(0 if all(check.ok for check in checks) else 1)


if __name__ == "__main__":
    main()
