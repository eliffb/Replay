
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter


class EventBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str
    schema_version: int = Field(default=1, ge=1)


class RunCreated(EventBase):
    event_type: Literal["RunCreated"] = "RunCreated"
    run_id: str
    input: dict[str, object] = Field(default_factory=dict)


class RunStarted(EventBase):
    event_type: Literal["RunStarted"] = "RunStarted"
    run_id: str


class StepStarted(EventBase):
    event_type: Literal["StepStarted"] = "StepStarted"
    run_id: str
    step_no: int = Field(ge=1)


class LlmRequested(EventBase):
    event_type: Literal["LlmRequested"] = "LlmRequested"
    run_id: str
    step_no: int = Field(ge=1)
    request: dict[str, object]


class LlmResponded(EventBase):
    event_type: Literal["LlmResponded"] = "LlmResponded"
    run_id: str
    step_no: int = Field(ge=1)
    response: dict[str, object]


class ToolRequested(EventBase):
    event_type: Literal["ToolRequested"] = "ToolRequested"
    run_id: str
    step_no: int = Field(ge=1)
    tool_name: str
    tool_call_id: str
    arguments: dict[str, object]


class ToolResulted(EventBase):
    event_type: Literal["ToolResulted"] = "ToolResulted"
    run_id: str
    step_no: int = Field(ge=1)
    tool_call_id: str
    result: dict[str, object] = Field(default_factory=dict)
    is_error: bool = False


class StepCompleted(EventBase):
    event_type: Literal["StepCompleted"] = "StepCompleted"
    run_id: str
    step_no: int = Field(ge=1)


class RunFailed(EventBase):
    event_type: Literal["RunFailed"] = "RunFailed"
    run_id: str
    error_class: str
    error_message: str


class RunSucceeded(EventBase):
    event_type: Literal["RunSucceeded"] = "RunSucceeded"
    run_id: str
    output: str


class RetryScheduled(EventBase):
    """The current action failed in a way that may pass; try again later."""

    event_type: Literal["RetryScheduled"] = "RetryScheduled"
    run_id: str
    step_no: int = Field(ge=1)
    target: Literal["llm", "tool"]
    attempt: int = Field(ge=1)  # how many attempts have failed so far
    retry_at: AwareDatetime
    error_class: str
    error_message: str


class ApprovalRequested(EventBase):
    """Nobody can tell whether the tool call happened; a human must decide."""

    event_type: Literal["ApprovalRequested"] = "ApprovalRequested"
    run_id: str
    step_no: int = Field(ge=1)
    tool_call_id: str
    tool_name: str
    reason: str


class RunDead(EventBase):
    """The engine gave up; the run waits in the dead letter queue."""

    event_type: Literal["RunDead"] = "RunDead"
    run_id: str
    error_class: str
    error_message: str


class RunRequeued(EventBase):
    event_type: Literal["RunRequeued"] = "RunRequeued"
    run_id: str


AnyEvent = Annotated[
    RunCreated
    | RunStarted
    | StepStarted
    | LlmRequested
    | LlmResponded
    | ToolRequested
    | ToolResulted
    | StepCompleted
    | RunSucceeded
    | RunFailed
    | RetryScheduled
    | ApprovalRequested
    | RunDead
    | RunRequeued,
    Field(discriminator="event_type"),
]

_EVENT_ADAPTER: TypeAdapter[AnyEvent] = TypeAdapter(AnyEvent)


def parse_event(payload: object) -> AnyEvent:
    """Turn a stored payload back into the matching event class."""
    return _EVENT_ADAPTER.validate_python(payload)
