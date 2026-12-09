"""Rebuild a run's state from its events.

`apply` and `fold` are pure: no I/O, no clock, no randomness, and the input
state is never modified. The same events always give the same state.
"""

from collections.abc import Iterable
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from replay.events import (
    ApprovalChoice,
    ApprovalDecided,
    ApprovalKind,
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
    RunSucceeded,
    StepCompleted,
    StepStarted,
    ToolDenied,
    ToolRequested,
    ToolResulted,
)
from replay.llm.types import LLMRequest, LLMResponse, Message, ToolCall
from replay.state_machine import RunStatus, transition

# Bump when RunState changes shape: older snapshots are then ignored.
STATE_VERSION = 3


class InvalidEventError(Exception):
    """The event cannot follow the events before it."""


class ApprovalState(BaseModel):
    """The open question about a tool call, or its latest answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str
    kind: ApprovalKind
    decision: ApprovalChoice | None = None
    decided_by: str = ""
    comment: str = ""


class RunState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    status: RunStatus = RunStatus.PENDING
    messages: tuple[Message, ...] = ()
    total_tokens: int = 0
    output: str | None = None
    error_class: str | None = None
    # Why the run failed or died, as the engine wrote it down.
    error_message: str | None = None

    # The current (or last) step.
    step_no: int = 0
    step_open: bool = False
    request: LLMRequest | None = None
    response: LLMResponse | None = None
    requested_calls: tuple[str, ...] = ()
    resolved_calls: tuple[str, ...] = ()

    # Failed attempts of the current action, and when to try it again.
    attempts: int = 0
    retry_at: datetime | None = None

    approval: ApprovalState | None = None

    @property
    def pending_calls(self) -> list[ToolCall]:
        """Tool calls of the current response that have no result yet."""
        if self.response is None:
            return []
        return [
            call
            for call in self.response.tool_calls
            if call.id not in self.resolved_calls
        ]


def _require(condition: bool, event: EventBase, reason: str) -> None:
    if not condition:
        raise InvalidEventError(f"{event.event_type}: {reason}")


def _initial_state(event: RunCreated) -> RunState:
    prompt = event.input.get("prompt")
    messages = (
        (Message(role="user", content=prompt),) if isinstance(prompt, str) else ()
    )
    return RunState(run_id=event.run_id, messages=messages)


def apply(state: RunState | None, event: EventBase) -> RunState:
    """Return the state after `event`."""
    if state is None:
        if not isinstance(event, RunCreated):
            raise InvalidEventError("The first event must be RunCreated")
        return _initial_state(event)

    _require(getattr(event, "run_id", None) == state.run_id, event, "wrong run_id")

    if isinstance(event, RunStarted):
        _require(state.status is RunStatus.PENDING, event, "run is not pending")
        return state.model_copy(
            update={"status": transition(state.status, RunStatus.RUNNING)}
        )

    if isinstance(event, RunRequeued):
        _require(state.status is RunStatus.DEAD, event, "run is not dead")
        return state.model_copy(
            update={
                "status": transition(state.status, RunStatus.RUNNING),
                "error_class": None,
                "error_message": None,
                "attempts": 0,
                "retry_at": None,
            }
        )

    if isinstance(event, ApprovalDecided):
        _require(
            state.status is RunStatus.WAITING_APPROVAL, event, "nothing was asked"
        )
        asked = state.approval
        _require(
            asked is not None and asked.tool_call_id == event.tool_call_id,
            event,
            "not the call that is waiting",
        )
        assert asked is not None
        _require(
            event.decision != "mark_done" or asked.kind == "unknown_outcome",
            event,
            "a call that never started cannot be marked done",
        )
        answer_state = asked.model_copy(
            update={
                "decision": event.decision,
                "decided_by": event.decided_by,
                "comment": event.comment,
            }
        )
        return state.model_copy(
            update={
                "status": transition(state.status, RunStatus.RUNNING),
                "approval": answer_state,
            }
        )

    _require(state.status is RunStatus.RUNNING, event, "run is not running")

    if isinstance(event, RunDead):
        return state.model_copy(
            update={
                "status": transition(state.status, RunStatus.DEAD),
                "error_class": event.error_class,
                "error_message": event.error_message,
                "retry_at": None,
            }
        )

    if isinstance(event, RunFailed):
        return state.model_copy(
            update={
                "status": transition(state.status, RunStatus.FAILED),
                "error_class": event.error_class,
                "error_message": event.error_message,
            }
        )

    if isinstance(event, RunSucceeded):
        _require(not state.step_open, event, "a step is still open")
        return state.model_copy(
            update={
                "status": transition(state.status, RunStatus.SUCCEEDED),
                "output": event.output,
            }
        )

    if isinstance(event, StepStarted):
        _require(not state.step_open, event, "a step is already open")
        _require(event.step_no == state.step_no + 1, event, "wrong step number")
        return state.model_copy(
            update={
                "step_no": event.step_no,
                "step_open": True,
                "request": None,
                "response": None,
                "requested_calls": (),
                "resolved_calls": (),
                "attempts": 0,
                "retry_at": None,
                "approval": None,
            }
        )

    if isinstance(
        event,
        LlmRequested
        | LlmResponded
        | ToolRequested
        | ToolResulted
        | ToolDenied
        | StepCompleted
        | RetryScheduled
        | ApprovalRequested,
    ):
        _require(state.step_open, event, "no step is open")
        _require(event.step_no == state.step_no, event, "wrong step number")

    if isinstance(event, LlmRequested):
        _require(state.request is None, event, "already requested")
        return state.model_copy(
            update={"request": LLMRequest.model_validate(event.request)}
        )

    if isinstance(event, LlmResponded):
        _require(state.request is not None, event, "nothing was requested")
        _require(state.response is None, event, "already answered")
        response = LLMResponse.model_validate(event.response)
        answer = Message(
            role="assistant",
            content=response.content,
            tool_calls=response.tool_calls,
            provider_metadata=response.provider_metadata,
        )
        return state.model_copy(
            update={
                "response": response,
                "messages": (*state.messages, answer),
                "total_tokens": state.total_tokens + response.usage.total_tokens,
                "attempts": 0,
                "retry_at": None,
            }
        )

    if isinstance(event, ToolRequested):
        pending = [call.id for call in state.pending_calls]
        _require(event.tool_call_id in pending, event, "not a pending call")
        _require(
            event.tool_call_id not in state.requested_calls, event, "requested twice"
        )
        return state.model_copy(
            update={
                "requested_calls": (*state.requested_calls, event.tool_call_id),
            }
        )

    if isinstance(event, ToolResulted | ToolDenied):
        _require(
            event.tool_call_id in state.requested_calls
            and event.tool_call_id not in state.resolved_calls,
            event,
            "no open request for this call",
        )
        if isinstance(event, ToolResulted):
            content = str(event.result.get("content", ""))
            is_error = event.is_error
        else:
            content, is_error = f"Not allowed: {event.reason}", True
        result = Message(
            role="tool",
            tool_call_id=event.tool_call_id,
            content=content,
            is_error=is_error,
        )
        return state.model_copy(
            update={
                "resolved_calls": (*state.resolved_calls, event.tool_call_id),
                "messages": (*state.messages, result),
                "attempts": 0,
                "retry_at": None,
                "approval": None,
            }
        )

    if isinstance(event, RetryScheduled):
        if event.target == "llm":
            _require(
                state.request is not None and state.response is None,
                event,
                "no unanswered request",
            )
        else:
            _require(bool(state.requested_calls), event, "no tool was requested")
        _require(event.attempt == state.attempts + 1, event, "wrong attempt")
        return state.model_copy(
            update={"attempts": event.attempt, "retry_at": event.retry_at}
        )

    if isinstance(event, ApprovalRequested):
        _require(
            event.tool_call_id in state.requested_calls
            and event.tool_call_id not in state.resolved_calls,
            event,
            "no open request for this call",
        )
        return state.model_copy(
            update={
                "status": transition(state.status, RunStatus.WAITING_APPROVAL),
                "retry_at": None,
                "approval": ApprovalState(
                    tool_call_id=event.tool_call_id, kind=event.kind
                ),
            }
        )

    if isinstance(event, StepCompleted):
        _require(state.response is not None, event, "the model has not answered")
        _require(not state.pending_calls, event, "tool calls are unresolved")
        return state.model_copy(update={"step_open": False})

    raise InvalidEventError(f"Unexpected event: {event.event_type}")


def fold(events: Iterable[EventBase], initial: RunState | None = None) -> RunState:
    """Apply events in order, starting from nothing or from a snapshot."""
    state = initial
    for event in events:
        state = apply(state, event)
    if state is None:
        raise InvalidEventError("No events")
    return state
