"""Run load tests against the throwaway stack in compose.yaml.

    docker build -t replay-bench:current .
    uv run python loadtests/bench.py matrix --label current
    uv run python loadtests/bench.py open --label current --rate 20
    uv run python loadtests/bench.py down

Every measurement starts from an empty database, warms up first and counts only
what comes after. Results are appended to loadtests/results/<name>.csv.
"""

import argparse
import csv
import itertools
import json
import os
import platform
import statistics
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import psycopg

HERE = Path(__file__).parent
RESULTS = HERE / "results"
DSN = "postgresql://replay:replay_bench@127.0.0.1:55432/replay"
WARMUP_RUNS = 30


@dataclass
class Result:
    label: str
    mode: str
    workers: int
    concurrency: int  # run slots per worker
    vus: int  # closed: runs at once
    rate: float  # open: runs per second offered
    rep: int
    runs: int
    succeeded: int
    runs_per_s: float
    p50_s: float
    p95_s: float
    p99_s: float
    error_rate: float
    http_failed: float
    http_p95_ms: float
    dropped: int
    cpu_postgres: float
    cpu_api: float
    cpu_worker: float
    cpu_publisher: float
    cpu_mock_llm: float
    cpu_k6: float


def compose(*args: str, env: dict[str, str]) -> str:
    done = subprocess.run(
        ["docker", "compose", "-f", str(HERE / "compose.yaml"), *args],
        env=os.environ | env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode:
        raise SystemExit(f"docker compose {' '.join(args)} failed:\n{done.stderr}")
    return done.stdout


def fresh_stack(workers: int, env: dict[str, str]) -> None:
    compose("down", "-v", "--remove-orphans", env=env)
    compose("up", "-d", "--wait", "postgres", "redis", env=env)
    compose("run", "--rm", "-T", "migrate", env=env)
    with psycopg.connect(DSN, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION pg_stat_statements")
    compose(
        "up", "-d", "--wait", "--scale", f"worker={workers}",
        "mock-llm", "api", "publisher", "worker",
        env=env,
    )  # fmt: skip


def k6(env: dict[str, str], **settings: object) -> dict[str, float]:
    flags = [x for k, v in settings.items() for x in ("-e", f"{k.upper()}={v}")]
    command = ["run", "--rm", "-T", "k6", "run", "--quiet", *flags, "/load.js"]
    out = compose(*command, env=env)
    line = next(x for x in out.splitlines() if x.startswith("SUMMARY "))
    summary: dict[str, float] = json.loads(line.removeprefix("SUMMARY "))
    return summary


class CpuSampler:
    """`docker stats` while the load runs. 100% is one core."""

    def __init__(self) -> None:
        self._samples: list[dict[str, float]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self) -> None:
        shape = "{{.Name}} {{.CPUPerc}}"
        while not self._stop.is_set():
            out = subprocess.run(
                ["docker", "stats", "--no-stream", "--format", shape],
                capture_output=True,
                text=True,
            ).stdout
            total: dict[str, float] = {}
            for line in out.splitlines():
                name, percent = line.rsplit(" ", 1)
                if not name.startswith("replay-bench-"):
                    continue
                rest = name.removeprefix("replay-bench-")
                service = "k6" if rest.startswith("k6") else rest.rsplit("-", 1)[0]
                total[service] = total.get(service, 0) + float(percent.rstrip("%"))
            self._samples.append(total)

    def __enter__(self) -> "CpuSampler":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()

    def mean(self, service: str) -> float:
        seen = [s[service] for s in self._samples if service in s]
        return round(statistics.mean(seen), 1) if seen else 0.0


def wait_until_all_ended(conn: psycopg.Connection, timeout: float = 600) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = conn.execute(
            "SELECT count(*) FROM runs WHERE status IN ('pending', 'running')"
        ).fetchone()
        if row and row[0] == 0:
            return
        time.sleep(0.5)
    print("warning: some runs did not end in time")


def measure(
    label: str,
    mode: str,
    workers: int,
    concurrency: int,
    rep: int,
    args: argparse.Namespace,
    vus: int = 0,
    rate: float = 0,
) -> Result:
    env = {
        "BENCH_TAG": args.tag or label,
        "REPLAY_CONCURRENCY": str(concurrency),
    }
    fresh_stack(workers, env)
    with psycopg.connect(DSN, autocommit=True) as conn:
        k6(env, mode="closed", vus=10, iterations=WARMUP_RUNS)
        wait_until_all_ended(conn)
        since = conn.execute("SELECT clock_timestamp()").fetchone()
        assert since is not None
        conn.execute("SELECT pg_stat_statements_reset()")

        with CpuSampler() as cpu:
            if mode == "closed":
                summary = k6(env, mode=mode, vus=vus, iterations=args.runs)
            else:
                summary = k6(env, mode=mode, rate=int(rate), duration=args.duration)
            wait_until_all_ended(conn)

        row = conn.execute(
            """
            WITH r AS (
                SELECT status, created_at, updated_at,
                       extract(epoch FROM updated_at - created_at) AS seconds
                FROM runs WHERE created_at > %s)
            SELECT count(*),
                   count(*) FILTER (WHERE status = 'succeeded'),
                   count(*) FILTER (WHERE status = 'succeeded')
                     / extract(epoch FROM max(updated_at) - min(created_at)),
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY seconds),
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds),
                   percentile_cont(0.99) WITHIN GROUP (ORDER BY seconds)
            FROM r
            """,
            since,
        ).fetchone()
        assert row is not None
        runs, succeeded, per_s, p50, p95, p99 = row
        if args.profile:
            name = f"{label}-{mode}-w{workers}-c{concurrency}"
            write_profile(conn, env, name, runs)

    return Result(
        label=label,
        mode=mode,
        workers=workers,
        concurrency=concurrency,
        vus=vus,
        rate=rate,
        rep=rep,
        runs=runs,
        succeeded=succeeded,
        runs_per_s=round(float(per_s), 2),
        p50_s=round(float(p50), 3),
        p95_s=round(float(p95), 3),
        p99_s=round(float(p99), 3),
        error_rate=round(1 - succeeded / runs, 4),
        http_failed=round(summary["http_failed"], 4),
        http_p95_ms=round(summary["http_p95_ms"], 1),
        dropped=int(summary["dropped"]),
        cpu_postgres=cpu.mean("postgres"),
        cpu_api=cpu.mean("api"),
        cpu_worker=cpu.mean("worker"),
        cpu_publisher=cpu.mean("publisher"),
        cpu_mock_llm=cpu.mean("mock-llm"),
        cpu_k6=cpu.mean("k6"),
    )


def write_profile(
    conn: psycopg.Connection, env: dict[str, str], name: str, runs: int
) -> None:
    """Where did the database and Redis spend their time?"""
    lines = [f"{runs} runs\n", "pg_stat_statements, by total time"]
    lines.append(f"{'total ms':>10} {'calls':>8} {'per run':>8} {'mean ms':>8}  query")
    for total, calls, mean, query in conn.execute(
        "SELECT total_exec_time, calls, mean_exec_time, query "
        "FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 15"
    ).fetchall():
        short = " ".join(query.split())[:100]
        lines.append(
            f"{total:10.0f} {calls:8} {calls / runs:8.1f} {mean:8.3f}  {short}"
        )
    stats = conn.execute(
        "SELECT xact_commit, sessions FROM pg_stat_database "
        "WHERE datname = current_database()"
    ).fetchone()
    assert stats is not None
    lines.append(f"\ncommits {stats[0]}, sessions opened {stats[1]} (incl. warm-up)")
    for title, command in [
        ("redis INFO commandstats", ["info", "commandstats"]),
        ("redis SLOWLOG GET 5", ["slowlog", "get", "5"]),
    ]:
        out = compose("exec", "-T", "redis", "redis-cli", *command, env=env)
        lines.append(f"\n{title}\n{out.strip()}")
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"profile-{name}.txt").write_text("\n".join(lines), encoding="utf-8")


def save(name: str, result: Result) -> None:
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{name}.csv"
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(asdict(result)))
        if new:
            writer.writeheader()
        writer.writerow(asdict(result))
    print(
        f"{result.label} {result.mode} workers={result.workers} "
        f"vus={result.vus} rate={result.rate} rep={result.rep}: "
        f"{result.runs_per_s} run/s, p50 {result.p50_s}s, p95 {result.p95_s}s, "
        f"p99 {result.p99_s}s, errors {result.error_rate}",
        flush=True,
    )


def write_environment() -> None:
    def docker(*args: str) -> str:
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True
        ).stdout.strip()

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "environment.txt").write_text(
        "\n".join(
            [
                f"host: {platform.system()} {platform.release()}",
                "docker VM: "
                + docker("info", "--format", "{{.NCPU}} CPU, {{.MemTotal}} bytes RAM"),
                "docker: " + docker("version", "--format", "{{.Server.Version}}"),
                "images: postgres:16, redis:7, grafana/k6:1.0.0, python:3.12-slim",
                "mock LLM latency: log-normal, median 50 ms, sigma 0.5",
                "run: 4 model calls, 3 tool calls",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["matrix", "open", "down"])
    parser.add_argument("--label", default="current", help="name in the results")
    parser.add_argument("--tag", help="image tag, if not the label")
    parser.add_argument("--out", default="matrix", help="CSV file name")
    parser.add_argument("--workers", default="1,2,4")
    parser.add_argument("--vus", default="10,50,200")
    parser.add_argument("--concurrency", default="1", help="slots per worker")
    parser.add_argument("--runs", type=int, default=300)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--rate", default="10")
    parser.add_argument("--duration", default="30s")
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()

    if args.command == "down":
        compose("down", "-v", "--remove-orphans", env={})
        return
    write_environment()
    workers = [int(x) for x in args.workers.split(",")]
    slots = [int(x) for x in args.concurrency.split(",")]
    if args.command == "matrix":
        loads: list[tuple[str, dict[str, float]]] = [
            ("closed", {"vus": int(x)}) for x in args.vus.split(",")
        ]
    else:
        loads = [("open", {"rate": float(x)}) for x in args.rate.split(",")]
    # Repetitions outermost: whatever else the machine does is spread evenly.
    for rep, count, concurrency, (mode, load) in itertools.product(
        range(1, args.reps + 1), workers, slots, loads
    ):
        vus, rate = int(load.get("vus", 0)), load.get("rate", 0)
        result = measure(args.label, mode, count, concurrency, rep, args, vus, rate)
        save(args.out, result)


if __name__ == "__main__":
    main()
