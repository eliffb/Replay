"""Every metric of the engine, in one place.

Labels must have few possible values. A run id, a user name or anything the
model makes up is never a label: each new value is a new time series.
"""

from dataclasses import dataclass
from pathlib import Path

import yaml
from opentelemetry import metrics
from pydantic import BaseModel, ConfigDict, Field

from replay.events import (
    ApprovalRequested,
    EventBase,
    RetryScheduled,
    RunDead,
    RunFailed,
    RunStarted,
    RunSucceeded,
    ToolDenied,
)
from replay.llm.types import Usage
from replay.settings import env

# Bucket bounds in seconds. The SDK's defaults are meant for milliseconds.
_FAST = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60]
_SLOW = [0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 300, 900, 3600, 21600, 86400]
# Model names come from whoever creates runs, so their number is capped.
_MAX_MODELS = 20
_models: set[str] = set()

meter = metrics.get_meter("replay")

runs_started = meter.create_counter("replay.runs.started")
runs_finished = meter.create_counter("replay.runs.finished")
run_duration = meter.create_histogram(
    "replay.run.duration", unit="s", explicit_bucket_boundaries_advisory=_SLOW
)
step_duration = meter.create_histogram(
    "replay.step.duration", unit="s", explicit_bucket_boundaries_advisory=_FAST
)
llm_duration = meter.create_histogram(
    "replay.llm.duration", unit="s", explicit_bucket_boundaries_advisory=_FAST
)
llm_tokens = meter.create_counter("replay.llm.tokens")
llm_cost = meter.create_counter("replay.llm.cost", unit="USD")
tool_duration = meter.create_histogram(
    "replay.tool.duration", unit="s", explicit_bucket_boundaries_advisory=_FAST
)
tool_denied = meter.create_counter("replay.tool.denied")
retries = meter.create_counter("replay.retries")
approvals_requested = meter.create_counter("replay.approvals.requested")
lease_takeovers = meter.create_counter("replay.lease.takeovers")
lease_lost = meter.create_counter("replay.lease.lost")

# Current state of Postgres, sampled by the publisher.
outbox_pending = meter.create_gauge("replay.outbox.pending")
outbox_lag = meter.create_gauge("replay.outbox.lag", unit="s")
dlq_depth = meter.create_gauge("replay.dlq.depth")
approvals_pending = meter.create_gauge("replay.approvals.pending")
runs_current = meter.create_gauge("replay.runs.current")


def model_label(model: str) -> str:
    if model not in _models:
        if len(_models) >= _MAX_MODELS:
            return "other"
        _models.add(model)
    return model


def observe_event(event: EventBase, run_seconds: float) -> None:
    """Count what an event says. Call after it is committed."""
    if isinstance(event, RunStarted):
        runs_started.add(1)
    elif isinstance(event, RunSucceeded | RunFailed | RunDead):
        status = {
            RunSucceeded: "succeeded",
            RunFailed: "failed",
            RunDead: "dead",
        }[type(event)]
        runs_finished.add(1, {"status": status})
        run_duration.record(run_seconds, {"status": status})
    elif isinstance(event, RetryScheduled):
        retries.add(1, {"target": event.target, "error": event.error_class})
    elif isinstance(event, ToolDenied):
        # `decided_by` may be a person's name.
        by = event.decided_by
        tool_denied.add(1, {"by": by if by in ("policy", "timeout") else "human"})
    elif isinstance(event, ApprovalRequested):
        approvals_requested.add(1, {"kind": event.kind})


def start_from_zero() -> None:
    """Export the worker's main counters before anything happens.

    A graph of increases cannot see the first step of a series that appears
    already at 1.
    """
    runs_started.add(0)
    for status in ("succeeded", "failed", "dead"):
        runs_finished.add(0, {"status": status})
    lease_takeovers.add(0)
    lease_lost.add(0)


# --- Estimated cost ----------------------------------------------------------


class Price(BaseModel):
    """US dollars per million tokens."""

    model_config = ConfigDict(extra="forbid")

    input: float = Field(ge=0)
    output: float = Field(ge=0)


@dataclass(frozen=True)
class Prices:
    by_model: dict[str, Price]

    def cost(self, model: str, usage: Usage) -> float | None:
        price = self.by_model.get(model) or self.by_model.get("*")
        if price is None:
            return None
        return (
            usage.input_tokens * price.input + usage.output_tokens * price.output
        ) / 1_000_000


def load_prices(path: Path) -> Prices:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return Prices({str(name): Price.model_validate(p) for name, p in data.items()})


_prices: Prices | None = None


def prices() -> Prices:
    """From the file in REPLAY_PRICES; without it no cost is estimated."""
    global _prices
    if _prices is None:
        path = env("REPLAY_PRICES", "")
        _prices = load_prices(Path(path)) if path else Prices({})
    return _prices
