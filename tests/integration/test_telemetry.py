"""Week 8: one run is one trace; metrics count it without leaking content."""

import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from redis import Redis
from redis import asyncio as aioredis
from redis.exceptions import ConnectionError as RedisConnectionError

from replay.clock import FakeClock
from replay.llm.client import LLMClient
from replay.llm.errors import LLMBadRequestError
from replay.llm.types import LLMRequest, LLMResponse, ToolCall, Usage
from replay.logging import JsonFormatter
from replay.obs import metrics as replay_metrics
from replay.obs import tracing
from replay.queue.publisher import Publisher
from replay.store import approvals, health, leases
from replay.store.outbox import publish_batch
from replay.store.runs import create_run, decide_approval
from replay.worker.runner import Outcome, Worker

NOW = datetime(2026, 1, 1, tzinfo=UTC)
RUN = UUID(int=1)
TTL = timedelta(seconds=30)
MakeWorker = Callable[..., Worker]


@dataclass
class Telemetry:
    exporter: InMemorySpanExporter
    reader: InMemoryMetricReader

    def spans(self, name: str = "") -> list[ReadableSpan]:
        # Ours only: FastAPI (the in-process mock LLM) traces itself too.
        return [
            span
            for span in self.exporter.get_finished_spans()
            if span.instrumentation_scope is not None
            and span.instrumentation_scope.name == "replay"
            and span.name.startswith(name)
        ]

    def points(self, name: str) -> list[tuple[dict[str, Any], float]]:
        """(labels, value) of a metric; for a histogram the value is its count."""
        data = self.reader.get_metrics_data()
        found = []
        for resource in data.resource_metrics if data else []:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    if metric.name != name:
                        continue
                    for point in metric.data.data_points:
                        value = getattr(point, "value", None)
                        if value is None:
                            value = point.count  # type: ignore[union-attr]
                        found.append((dict(point.attributes or {}), value))
        return found

    def total(self, name: str, **labels: str) -> float:
        return sum(
            value
            for attributes, value in self.points(name)
            if labels.items() <= attributes.items()
        )


@pytest.fixture(scope="module")
def providers() -> Telemetry:
    # OpenTelemetry lets a process set its providers only once.
    exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(tracer_provider)
    reader = InMemoryMetricReader()
    metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
    return Telemetry(exporter, reader)


@pytest.fixture
def telemetry(providers: Telemetry) -> Iterator[Telemetry]:
    providers.exporter.clear()
    yield providers
    providers.exporter.clear()


def _create(conn: psycopg.Connection, model: str, *tools: str) -> None:
    definition: dict[str, object] = {"model": model, "allowed_tools": list(tools)}
    create_run(conn, RUN, definition, {"prompt": "the-private-prompt"}, NOW)


def _attribute(span: ReadableSpan, name: str) -> object:
    return (span.attributes or {}).get(name)


async def test_a_run_is_one_trace_across_two_workers(
    telemetry: Telemetry, conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    before = telemetry.total("replay.runs.finished", status="succeeded")
    _create(conn, "payment", "fake_payment")

    assert await make_worker("first").work_on(RUN) is Outcome.WAITING
    call = approvals.pending(conn)[0].tool_call_id
    decide_approval(conn, RUN, call, "approve", "elif", NOW)
    assert await make_worker("second").work_on(RUN) is Outcome.WORKED

    spans = telemetry.spans()
    by_id = {span.context.span_id: span for span in spans if span.context}

    def parent(span: ReadableSpan) -> str:
        assert span.parent is not None
        return by_id[span.parent.span_id].name

    assert {span.context.trace_id for span in spans if span.context} == {
        telemetry.spans("run.create")[0].context.trace_id  # type: ignore[union-attr]
    }
    works = telemetry.spans("run.work")
    assert [_attribute(s, "replay.worker_id") for s in works] == ["first", "second"]
    assert [_attribute(s, "replay.outcome") for s in works] == ["waiting", "worked"]
    assert {parent(s) for s in works} == {"run.create"}
    assert parent(telemetry.spans("approval.decided")[0]) == "run.create"
    # Step 1 is split: asked by one worker, finished by the other.
    steps = telemetry.spans("step 1")
    assert [_attribute(s, "replay.step.outcome") for s in steps] == [
        "waiting_approval",
        "completed",
    ]
    assert [_attribute(s, "replay.step.resumed") for s in steps] == [False, True]
    assert {parent(s) for s in steps} == {"run.work"}
    assert parent(telemetry.spans("execute_tool fake_payment")[0]) == "step 1"
    chats = telemetry.spans("chat payment")
    assert [parent(s) for s in chats] == ["step 1", "step 2"]
    # A normal hand-over is not a takeover.
    assert telemetry.spans("lease.takeover") == []
    assert telemetry.total("replay.runs.finished", status="succeeded") == before + 1


async def test_a_takeover_shows_who_was_replaced(
    telemetry: Telemetry, conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    before = telemetry.total("replay.lease.takeovers")
    _create(conn, "single_tool", "echo")
    # A worker that took the run and was never heard of again.
    assert leases.acquire(conn, RUN, "dies", NOW, TTL) is not None

    rescuer = make_worker("rescuer", FakeClock(NOW + TTL))
    assert await rescuer.work_on(RUN) is Outcome.WORKED

    [takeover] = telemetry.spans("lease.takeover")
    assert _attribute(takeover, "replay.previous_worker_id") == "dies"
    assert _attribute(takeover, "replay.worker_id") == "rescuer"
    assert telemetry.total("replay.lease.takeovers") == before + 1


async def test_the_trace_travels_through_the_queue(
    telemetry: Telemetry,
    conn: psycopg.Connection,
    make_worker: MakeWorker,
    redis_url: str,
) -> None:
    _create(conn, "single_tool", "echo")
    waited = timedelta(seconds=10)
    with Redis.from_url(redis_url) as redis:
        Publisher(conn, redis, FakeClock(NOW + waited)).publish_once()

    queue = aioredis.Redis.from_url(redis_url)
    try:
        await make_worker().serve(
            queue, lambda: bool(telemetry.spans("run.work")), block_ms=100
        )
    finally:
        await queue.aclose()

    [created] = telemetry.spans("run.create")
    [published] = telemetry.spans("outbox.publish")
    [work] = telemetry.spans("run.work")
    assert created.context and published.context and published.parent
    assert published.parent.span_id == created.context.span_id
    assert work.parent is not None
    assert work.parent.span_id == published.context.span_id
    # The span is as long as the message waited in the outbox.
    assert published.start_time is not None and published.end_time is not None
    assert published.end_time - published.start_time == waited.seconds * 10**9


def test_a_failed_publish_is_visible(
    telemetry: Telemetry, conn: psycopg.Connection
) -> None:
    _create(conn, "single_tool")

    def send(messages: object) -> None:
        raise RedisConnectionError("the-private-address")

    with pytest.raises(RedisConnectionError):
        publish_batch(conn, send, NOW)

    [published] = telemetry.spans("outbox.publish")
    assert published.status.description == "ConnectionError"
    assert health.read(conn, NOW).outbox_pending == 1  # still to be sent


async def test_a_message_cannot_move_a_run_to_another_trace(
    telemetry: Telemetry, conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    _create(conn, "single_tool", "echo")
    foreign = f"00-{'1' * 32}-{'2' * 16}-01"

    await make_worker().work_on(RUN, traceparent=foreign)

    [created] = telemetry.spans("run.create")
    [work] = telemetry.spans("run.work")
    assert created.context is not None and work.parent is not None
    assert work.parent.span_id == created.context.span_id


class Failing(LLMClient):
    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise LLMBadRequestError("the-private-error")


class Inventing(LLMClient):
    """Asks for a tool that does not exist, once."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        usage = Usage(input_tokens=1000, output_tokens=500)
        if len(request.messages) > 1:
            return LLMResponse(stop_reason="end_turn", content="done", usage=usage)
        return LLMResponse(
            stop_reason="tool_use",
            tool_calls=[
                ToolCall(
                    id="c1",
                    name="made_up_by_the_model",
                    arguments={"password": "the-private-argument"},
                )
            ],
            usage=usage,
        )


def _everything_exported(telemetry: Telemetry) -> str:
    spans = [json.loads(span.to_json()) for span in telemetry.spans()]
    data = telemetry.reader.get_metrics_data()
    return json.dumps(spans) + (data.to_json() if data else "")


async def test_no_content_reaches_spans_or_metrics(
    telemetry: Telemetry, conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    _create(conn, "single_tool", "made_up_by_the_model")
    await make_worker(llm=Inventing()).work_on(RUN)
    other = UUID(int=2)
    create_run(conn, other, {"model": "x"}, {"prompt": "the-private-prompt"}, NOW)
    await make_worker(llm=Failing()).work_on(other)

    exported = _everything_exported(telemetry)
    assert "the-private" not in exported
    assert "LLMBadRequestError" in exported  # the kind of failure is kept
    [chat] = telemetry.spans("chat x")
    assert chat.status.description == "LLMBadRequestError"


async def test_labels_stay_few(
    telemetry: Telemetry, conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    _create(conn, "single_tool", "made_up_by_the_model")
    await make_worker(llm=Inventing()).work_on(RUN)

    data = telemetry.reader.get_metrics_data()
    assert data is not None
    exported = data.to_json()
    assert str(RUN) not in exported
    # The name the model invented was refused before it could become a label.
    assert "made_up_by_the_model" not in exported
    assert telemetry.total("replay.tool.denied", by="policy") >= 1
    assert telemetry.spans("execute_tool") == []


async def test_tokens_and_cost_are_counted(
    telemetry: Telemetry,
    conn: psycopg.Connection,
    make_worker: MakeWorker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    price = replay_metrics.Price(input=2.0, output=10.0)
    monkeypatch.setattr(
        replay_metrics, "_prices", replay_metrics.Prices({"priced": price})
    )
    tokens = telemetry.total("replay.llm.tokens", model="priced", direction="input")
    cost = telemetry.total("replay.llm.cost", model="priced")
    _create(conn, "priced")

    await make_worker(llm=Inventing()).work_on(RUN)

    # Two calls of 1000 in and 500 out.
    assert (
        telemetry.total("replay.llm.tokens", model="priced", direction="input")
        == tokens + 2000
    )
    assert telemetry.total("replay.llm.cost", model="priced") == pytest.approx(
        cost + 2 * (1000 * 2.0 + 500 * 10.0) / 1_000_000
    )
    assert telemetry.total("replay.step.duration", outcome="completed") >= 1


def test_the_example_price_file_loads() -> None:
    prices = replay_metrics.load_prices(Path("examples/prices.yaml"))

    usage = Usage(input_tokens=1_000_000, output_tokens=0)
    assert prices.cost("anything", usage) is not None
    assert replay_metrics.Prices({}).cost("anything", usage) is None


async def test_a_run_created_without_telemetry_gets_a_trace(
    telemetry: Telemetry, conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    _create(conn, "payment", "fake_payment")
    conn.execute("UPDATE runs SET traceparent = NULL")
    telemetry.exporter.clear()

    await make_worker("first").work_on(RUN)
    await make_worker("second").work_on(RUN)

    row = conn.execute("SELECT traceparent FROM runs").fetchone()
    assert row is not None and row[0] is not None
    traces = {s.context.trace_id for s in telemetry.spans("run.work") if s.context}
    assert traces == {int(row[0].split("-")[1], 16)}


def test_log_lines_name_their_trace(telemetry: Telemetry) -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "hi", None, None)

    with tracing.span("outer"):
        inside = json.loads(JsonFormatter().format(record))
        traceparent = tracing.current_traceparent()
    outside = json.loads(JsonFormatter().format(record))

    assert traceparent is not None
    assert inside["trace_id"] == traceparent.split("-")[1]
    assert "trace_id" not in outside


def test_health_numbers(conn: psycopg.Connection) -> None:
    _create(conn, "single_tool")
    later = NOW + timedelta(seconds=90)
    # A retry that is not due yet is not late.
    conn.execute(
        "INSERT INTO outbox (topic, payload, created_at, available_at) "
        "VALUES ('runs', '{}', %s, %s)",
        (NOW, later + TTL),
    )

    now = health.read(conn, later)

    assert (now.outbox_pending, now.outbox_lag_seconds) == (1, 90.0)
    assert (now.dlq_depth, now.approvals_pending) == (0, 0)
    assert now.runs == {"pending": 1, "running": 0, "waiting_approval": 0}
