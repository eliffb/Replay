"""Mode 1: run the agent loop again on what was recorded (I4).

The engine is the real one. The model, the tools, the clock and the retry
times come from the recording, and every event the engine produces must equal
the recorded one. The first difference is an error, never a guess.
"""

import re
from datetime import UTC, datetime, timedelta

from replay.core.fold import RunState, apply
from replay.events import (
    ApprovalDecided,
    ApprovalRequested,
    EventBase,
    LlmRequested,
    LlmResponded,
    RetryScheduled,
    RunCreated,
    RunDead,
    RunFailed,
    RunRequeued,
    RunStarted,
    ToolResulted,
)
from replay.hashing import canonical_hash, canonical_json
from replay.llm import errors
from replay.llm.types import LLMRequest, LLMResponse, ToolCall
from replay.replay.recording import Recording
from replay.replay.tools import recorded_registry
from replay.retry import RetryPolicy
from replay.state_machine import RunStatus
from replay.tools.claims import Claim, ToolIntent
from replay.tools.registry import ToolContext, ToolRegistry
from replay.worker.agent_loop import ToolOutcome, drive

# Recorded by the engine around the loop, never by the loop itself.
_ENGINE_FAILURES = {
    "NoProgress",
    "InternalError",
    "InvalidRunDefinition",
    "UnstorableEvent",
}
_GAVE_UP = re.compile(r"^Gave up after \d+ attempts: ")
_NOT_COMPARED = {"duration_ms"}


class DivergenceError(Exception):
    """The engine did something else than what was recorded."""


class _EndOfRecording(Exception):
    pass


def _came_from_outside(event: EventBase) -> bool:
    if isinstance(event, RunCreated | RunStarted | RunRequeued | ApprovalDecided):
        return True
    return (
        isinstance(event, RunDead | RunFailed)
        and event.error_class in _ENGINE_FAILURES
    )


def _comparable(event: EventBase) -> str:
    data = event.model_dump(mode="json")
    return canonical_json(
        {key: value for key, value in data.items() if key not in _NOT_COMPARED}
    )


class _Tape:
    """The recorded events and how far we are. Also the loop's sink."""

    def __init__(self, events: list[EventBase], state: RunState) -> None:
        self.events = events
        self.position = 1
        self.state = state

    @property
    def next(self) -> EventBase:
        if self.position >= len(self.events):
            raise _EndOfRecording
        return self.events[self.position]

    def at_a_pause(self) -> bool:
        return self.position >= len(self.events) or _came_from_outside(
            self.events[self.position]
        )

    def diverged(self, message: str) -> DivergenceError:
        return DivergenceError(f"Event {self.position + 1}: {message}")

    async def append(self, event: EventBase, state: RunState) -> None:
        recorded = self.next
        if _came_from_outside(recorded):
            # The worker was cut off here and something else was written.
            raise _EndOfRecording
        if _comparable(recorded) != _comparable(event):
            raise self.diverged(_difference(recorded, event))
        self.position += 1
        self.state = state

    async def claim_tool(self, intent: ToolIntent, rerun: bool = False) -> Claim:
        recorded = self.next
        if (
            not rerun
            and isinstance(recorded, RetryScheduled)
            and recorded.error_class == "ReconcileFailed"
        ):
            return Claim("unknown")
        return Claim("run")

    async def mark_tool_unknown(self, intent: ToolIntent) -> None:
        pass


def _difference(recorded: EventBase, produced: EventBase) -> str:
    if recorded.event_type != produced.event_type:
        return f"recorded {recorded.event_type}, produced {produced.event_type}"
    old, new = recorded.model_dump(mode="json"), produced.model_dump(mode="json")
    fields = [k for k in old if k not in _NOT_COMPARED and old[k] != new.get(k)]
    return f"{recorded.event_type} differs in {', '.join(fields)}"


class RecordedLLM:
    def __init__(self, tape: _Tape) -> None:
        self._tape = tape

    @property
    def provider(self) -> str:
        recorded = self._tape.next
        return recorded.provider if isinstance(recorded, LlmRequested) else ""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        asked = canonical_hash(request.model_dump(mode="json"))
        if (
            self._tape.state.request is None
            or canonical_hash(self._tape.state.request.model_dump(mode="json"))
            != asked
        ):
            raise self._tape.diverged("a request that was never recorded")
        recorded = self._tape.next
        if isinstance(recorded, LlmResponded):
            return LLMResponse.model_validate(recorded.response)
        # The call failed: fail the same way.
        if isinstance(recorded, RetryScheduled | RunDead | RunFailed):
            cls = getattr(errors, recorded.error_class, None)
            if isinstance(cls, type) and issubclass(cls, errors.LLMError):
                raise cls(_GAVE_UP.sub("", recorded.error_message))
        raise self._tape.diverged(
            f"recorded {recorded.event_type} where the model was asked"
        )


class _RecordedResults:
    def __init__(self, tape: _Tape) -> None:
        self._tape = tape

    async def __call__(
        self,
        tools: ToolRegistry,
        call: ToolCall,
        context: ToolContext,
        timeout: float,
    ) -> ToolOutcome:
        recorded = self._tape.next
        if isinstance(recorded, ToolResulted) and recorded.tool_call_id == call.id:
            return ToolOutcome(
                "error" if recorded.is_error else "ok",
                str(recorded.result.get("content", "")),
                recorded.error_class,
            )
        if isinstance(recorded, RetryScheduled | RunDead):
            kind = recorded.error_class
            if kind in ("RetryableToolError", "ToolOutcomeUnknown"):
                return ToolOutcome(
                    "retry" if kind == "RetryableToolError" else "ambiguous",
                    _GAVE_UP.sub("", recorded.error_message),
                )
        if isinstance(recorded, ApprovalRequested):
            return ToolOutcome("ambiguous", "outcome unknown")
        raise self._tape.diverged(
            f"recorded {recorded.event_type} where {call.name} was run"
        )


class _RecordedRetry(RetryPolicy):
    """Times come from the recording: when to retry, when a question expires."""

    def __init__(self, tape: _Tape, approval_timeout: float) -> None:
        super().__init__(clock=self)
        self._tape = tape
        self._timeout = timedelta(seconds=approval_timeout)

    def now(self) -> datetime:
        recorded = self._tape.next
        if isinstance(recorded, ApprovalRequested) and recorded.expires_at:
            return recorded.expires_at - self._timeout
        return datetime.fromtimestamp(0, UTC)

    def retry_at(
        self,
        attempt: int,
        base: float,
        cap: float,
        retry_after: float | None = None,
    ) -> datetime:
        recorded = self._tape.next
        if isinstance(recorded, RetryScheduled):
            return recorded.retry_at
        return self.now()


async def play_back(recording: Recording) -> RunState:
    """The final state, if every recorded event was produced again."""
    recording.require_complete()
    config = recording.config()
    events: list[EventBase] = list(recording.events)
    tape = _Tape(events, apply(None, recording.created))
    llm = RecordedLLM(tape)
    tools = recorded_registry(recording)
    retry = _RecordedRetry(tape, config.approval_timeout_seconds)

    while tape.position < len(events):
        recorded = tape.next
        if _came_from_outside(recorded):
            tape.state = apply(tape.state, recorded)
            tape.position += 1
            continue
        if tape.state.status is not RunStatus.RUNNING:
            raise tape.diverged(
                f"recorded {recorded.event_type} but the run is "
                f"{tape.state.status.value}"
            )
        before = tape.position
        try:
            await drive(
                tape.state,
                config,
                llm,
                tools,
                tape,
                tape.at_a_pause,
                retry,
                _RecordedResults(tape),
            )
        except _EndOfRecording:
            # The recording stops in the middle of an action, or something
            # from outside comes next.
            if not tape.at_a_pause():
                raise tape.diverged("the engine stopped early") from None
        if tape.position == before and not tape.at_a_pause():
            raise tape.diverged(f"the engine did not produce {recorded.event_type}")
    return tape.state
