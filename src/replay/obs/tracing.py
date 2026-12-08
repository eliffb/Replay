"""One run is one trace, across processes and days.

The context of the trace is a W3C `traceparent` string stored in
`runs.traceparent`. Whoever works on the run later continues from it:

    run.create
      outbox.publish (one per queue message; lasts while it waited)
        run.work (one per time a worker takes the run)
          lease.acquire / lease.takeover
          step 1
            chat <model>
            execute_tool <name>

The message carries a copy of the context, so that the worker's span hangs
below the publisher's. Without a message (`worker --once`) `run.work` hangs
below `run.create`.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Span, SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.util.types import AttributeValue

from replay.llm.types import LLMResponse
from replay.obs import metrics

tracer = trace.get_tracer("replay")
_propagator = TraceContextTextMapPropagator()
Attributes = dict[str, AttributeValue]


def current_traceparent() -> str | None:
    """The current span as a string, or None when telemetry is off."""
    carrier: dict[str, str] = {}
    _propagator.inject(carrier)
    return carrier.get("traceparent")


def context_from(traceparent: str | None) -> Context | None:
    if traceparent is None:
        return None
    return _propagator.extract({"traceparent": traceparent})


def join(run_traceparent: str | None, received: str | None) -> str | None:
    """The parent for work on a run: what the message said, if it belongs to
    the run's own trace. Postgres decides which trace that is."""
    if run_traceparent is None or received is None:
        return run_traceparent
    same = received.split("-")[1:2] == run_traceparent.split("-")[1:2]
    return received if same else run_traceparent


def _nanoseconds(moment: datetime) -> int:
    return int(moment.timestamp() * 1_000_000_000)


@contextmanager
def publishing(
    messages: list[tuple[dict[str, str], datetime]], now: datetime
) -> Iterator[list[dict[str, str]]]:
    """A span per message that has a trace, from the moment it was due until
    now. Yields the messages to send, each naming its publish span."""
    spans: list[Span] = []
    outgoing: list[dict[str, str]] = []
    for fields, due in messages:
        parent = fields.get("traceparent")
        if parent is None:
            outgoing.append(fields)
            continue
        current = tracer.start_span(
            "outbox.publish",
            context=context_from(parent),
            kind=SpanKind.PRODUCER,
            attributes={"replay.run_id": fields["run_id"]},
            start_time=_nanoseconds(due),
        )
        carrier: dict[str, str] = {}
        _propagator.inject(carrier, context=trace.set_span_in_context(current))
        outgoing.append({**fields, **carrier})
        spans.append(current)
    try:
        yield outgoing
    except BaseException as exc:
        for current in spans:
            current.set_status(Status(StatusCode.ERROR, type(exc).__name__))
        raise
    finally:
        for current in spans:
            current.end(end_time=_nanoseconds(now))


@contextmanager
def span(
    name: str,
    attributes: Attributes | None = None,
    traceparent: str | None = None,
    kind: SpanKind = SpanKind.INTERNAL,
) -> Iterator[Span]:
    """A span, child of the current one or of `traceparent`.

    A failure is marked with the exception's type only: its message may hold
    arguments or secrets.
    """
    with tracer.start_as_current_span(
        name,
        context=context_from(traceparent),
        kind=kind,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as current:
        try:
            yield current
        except BaseException as exc:
            current.set_attribute("error.type", type(exc).__name__)
            current.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise


class LlmCall:
    def __init__(self, current: Span, model: str) -> None:
        self._span = current
        self._model = model

    def responded(self, response: LLMResponse) -> None:
        usage = response.usage
        self._span.set_attributes(
            {
                "gen_ai.usage.input_tokens": usage.input_tokens,
                "gen_ai.usage.output_tokens": usage.output_tokens,
                "gen_ai.response.finish_reasons": [response.stop_reason],
            }
        )
        label = metrics.model_label(self._model)
        for direction, count in (
            ("input", usage.input_tokens),
            ("output", usage.output_tokens),
        ):
            metrics.llm_tokens.add(count, {"model": label, "direction": direction})
        cost = metrics.prices().cost(self._model, usage)
        if cost is not None:
            self._span.set_attribute("replay.cost_usd", cost)
            metrics.llm_cost.add(cost, {"model": label})


@contextmanager
def llm_call(model: str) -> Iterator[LlmCall]:
    """Span and metrics of one LLM request (OTel GenAI conventions)."""
    started = time.perf_counter()
    outcome = "error"
    try:
        with span(
            f"chat {model}",
            {"gen_ai.operation.name": "chat", "gen_ai.request.model": model},
            kind=SpanKind.CLIENT,
        ) as current:
            yield LlmCall(current, model)
            outcome = "ok"
    finally:
        metrics.llm_duration.record(
            time.perf_counter() - started,
            {"model": metrics.model_label(model), "outcome": outcome},
        )


class ToolCallTrace:
    outcome = "error"


@contextmanager
def tool_call(name: str, call_id: str) -> Iterator[ToolCallTrace]:
    """Span and metrics of one attempt at a tool.

    Only registered tools get this far (the policy refuses other names), so
    `name` is safe as a metric label although the model chose it.
    """
    started = time.perf_counter()
    result = ToolCallTrace()
    try:
        with span(
            f"execute_tool {name}",
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": name,
                "gen_ai.tool.call.id": call_id,
            },
        ) as current:
            yield result
            current.set_attribute("replay.tool.outcome", result.outcome)
            if result.outcome != "ok":
                current.set_status(Status(StatusCode.ERROR, result.outcome))
    finally:
        metrics.tool_duration.record(
            time.perf_counter() - started,
            {"tool": name, "outcome": result.outcome},
        )


class StepTrace:
    """The span of the step being worked on, if any.

    A step can be spread over several workers (crash, retry, approval); each
    one gets its own span for its part.
    """

    def __init__(self) -> None:
        self._span: Span | None = None
        self._token: object = None
        self._started = 0.0

    def open(self, step_no: int, resumed: bool = False) -> None:
        self._span = tracer.start_span(
            f"step {step_no}",
            attributes={"replay.step_no": step_no, "replay.step.resumed": resumed},
        )
        self._token = otel_context.attach(trace.set_span_in_context(self._span))
        self._started = time.perf_counter()

    def close(self, outcome: str) -> None:
        if self._span is None:
            return
        otel_context.detach(self._token)  # type: ignore[arg-type]
        self._span.set_attribute("replay.step.outcome", outcome)
        if outcome in ("failed", "dead", "error"):
            self._span.set_status(Status(StatusCode.ERROR, outcome))
        self._span.end()
        self._span = None
        metrics.step_duration.record(
            time.perf_counter() - self._started, {"outcome": outcome}
        )
