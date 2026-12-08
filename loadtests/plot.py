"""Draw the README charts from the CSV files: medians over the repetitions.

    uv run python loadtests/plot.py
"""

import csv
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # no window, just files

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.figure import Figure

HERE = Path(__file__).parent
IMAGES = HERE.parent / "docs" / "images"
BEFORE, SLOTS, AFTER = "#257de0", "#f47230", "#c22f6b"
INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"

Rows = list[dict[str, str]]


def read(name: str) -> Rows:
    with (HERE / "results" / name).open(encoding="utf-8") as file:
        return list(csv.DictReader(file))


def median(rows: Rows, column: str, **match: object) -> float:
    values = [
        float(row[column])
        for row in rows
        if all(row[key] == str(value) for key, value in match.items())
    ]
    if not values:
        raise SystemExit(f"No result for {match}")
    return statistics.median(values)


def figure(title: str, ylabel: str) -> tuple[Figure, Axes]:
    fig, ax = plt.subplots(figsize=(7.2, 4), dpi=160)
    ax.set_title(title, color=INK, loc="left", fontsize=11)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.tick_params(colors=MUTED, length=0)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    return fig, ax


def label(
    ax: Axes, x: float, y: float, text: str, above: int = 7, right: int = 0
) -> None:
    ax.annotate(
        text,
        (x, y),
        textcoords="offset points",
        xytext=(right, above),
        ha="center",
        fontsize=8,
        color=INK,
    )


def throughput(matrix: Rows, sweep: Rows, pooled: Rows) -> None:
    fig, ax = figure("Runs finished per second, 200 runs at once", "runs / s")
    processes = [1, 2, 4]
    slots = sorted({int(row["concurrency"]) for row in sweep})
    series = [
        (
            "before: more processes, one run each",
            BEFORE,
            processes,
            [
                median(matrix, "runs_per_s", label="before", workers=n, vus=200)
                for n in processes
            ],
            -13,
        ),
        (
            "one process, more slots",
            SLOTS,
            slots,
            [median(sweep, "runs_per_s", concurrency=n) for n in slots],
            -13,
        ),
        (
            "one process, more slots, pooled API",
            AFTER,
            slots,
            [median(pooled, "runs_per_s", concurrency=n) for n in slots],
            7,
        ),
    ]
    for name, color, xs, ys, side in series:
        ax.plot(xs, ys, color=color, linewidth=2, marker="o", markersize=6, label=name)
        for x, y in zip(xs, ys, strict=True):
            if color == BEFORE and x == 4:
                # Three points nearly coincide here: this one goes to the left.
                label(ax, x, y, f"{y:.1f}", above=0, right=-17)
            else:
                label(ax, x, y, f"{y:.1f}", above=side)
    ticks = sorted(set(processes) | set(slots))
    ax.set_xscale("log", base=2)
    ax.set_xticks(ticks, [str(t) for t in ticks])
    ax.minorticks_off()
    ax.set_ylim(bottom=0, top=14)
    ax.set_xlabel("runs in progress at the same time (processes × slots)", color=MUTED)
    ax.legend(frameon=False, fontsize=8, labelcolor=INK, loc="lower right")
    fig.tight_layout()
    fig.savefig(IMAGES / "bench-throughput.png")


def latency(matrix: Rows, after: Rows) -> None:
    fig, ax = figure("p95 time from created to finished, 4 worker processes", "seconds")
    loads = [10, 50, 200]
    width = 0.36
    for offset, rows, name, color, tag in (
        (-width / 2, matrix, "before", BEFORE, "before"),
        (width / 2, after, "after: 8 slots each, pooled API", AFTER, "after"),
    ):
        xs = [i + offset for i in range(len(loads))]
        ys = [median(rows, "p95_s", label=tag, workers=4, vus=v) for v in loads]
        ax.bar(xs, ys, width=width - 0.03, color=color, label=name)
        for x, y in zip(xs, ys, strict=True):
            label(ax, x, y, f"{y:.1f}", above=3)
    ax.set_xticks(range(len(loads)), [str(v) for v in loads])
    ax.set_xlabel("runs at once", color=MUTED)
    ax.legend(frameon=False, fontsize=8, labelcolor=INK)
    fig.tight_layout()
    fig.savefig(IMAGES / "bench-latency.png")


def main() -> None:
    matrix, after = read("matrix.csv"), read("after.csv")
    IMAGES.mkdir(exist_ok=True)
    throughput(matrix, read("sweep.csv"), read("sweep-pool.csv"))
    latency(matrix, after)
    print(f"Wrote {IMAGES / 'bench-throughput.png'} and bench-latency.png")


if __name__ == "__main__":
    main()
