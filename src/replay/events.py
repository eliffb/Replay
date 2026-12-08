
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
    # For replay (ADR-009). Empty in runs recorded before it.
    request_hash: str = ""
    provider: str = ""
    agent_hash: str = ""
    prompt_hash: str = ""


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
    arguments: dict[str, object]  # secrets redacted
    tool_version: str = ""  # hash of the tool's argument schema
    # What the tool declared; empty for a tool that does not exist.
    side_effect: str = ""
    idempotent: bool = False
    reconcilable: bool = False


class ToolResulted(EventBase):
    event_type: Literal["ToolResulted"] = "ToolResulted"
    run_id: str
    step_no: int = Field(ge=1)
    tool_call_id: str
    result: dict[str, object] = Field(default_factory=dict)
    is_error: bool = False
    error_class: str = ""
    duration_ms: int | None = None  # a measurement; replay ignores it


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


class ToolDenied(EventBase):
    """The call will not run: refused by the policy or by a human."""

    event_type: Literal["ToolDenied"] = "ToolDenied"
    run_id: str
    step_no: int = Field(ge=1)
    tool_call_id: str
    tool_name: str
    reason: str
    decided_by: str  # "policy", "timeout" or who rejected it


ApprovalKind = Literal["permission", "unknown_outcome"]
ApprovalChoice = Literal["approve", "reject", "mark_done"]


class ApprovalRequested(EventBase):
    """A human must decide before the run can go on."""

    event_type: Literal["ApprovalRequested"] = "ApprovalRequested"
    run_id: str
    step_no: int = Field(ge=1)
    tool_call_id: str
    tool_name: str
    reason: str
    # Defaults match events written before permissions existed.
    kind: ApprovalKind = "unknown_outcome"
    arguments: dict[str, object] = Field(default_factory=dict)
    risk: str = ""
    expires_at: AwareDatetime | None = None


class ApprovalDecided(EventBase):
    event_type: Literal["ApprovalDecided"] = "ApprovalDecided"
    run_id: str
    step_no: int = Field(ge=1)
    tool_call_id: str
    # mark_done: "it already happened", only for an unknown outcome.
    decision: ApprovalChoice
    decided_by: str = Field(min_length=1)
    comment: str = ""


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
    | ApprovalDecided
    | ToolDenied
    | RunDead
    | RunRequeued,
    Field(discriminator="event_type"),
]

_EVENT_ADAPTER: TypeAdapter[AnyEvent] = TypeAdapter(AnyEvent)


def parse_event(payload: object) -> AnyEvent:
    """Turn a stored payload back into the matching event class."""
    return _EVENT_ADAPTER.validate_python(payload)
