"""Provider-independent message format (docs/notes/week2_design.md)."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolCall(_Strict):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    arguments: dict[str, object] = Field(default_factory=dict)
    # Opaque data an adapter must send back on the next turn
    # (e.g. Gemini's thoughtSignature). The agent loop never reads it.
    provider_metadata: dict[str, str] = Field(default_factory=dict)


class Message(_Strict):
    role: Literal["user", "assistant", "tool"]
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    is_error: bool = False
    provider_metadata: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_role_fields(self) -> Self:
        if self.role == "tool" and self.tool_call_id is None:
            raise ValueError("tool message requires tool_call_id")
        if self.role != "tool" and self.tool_call_id is not None:
            raise ValueError("only tool messages may set tool_call_id")
        if self.role != "assistant" and self.tool_calls:
            raise ValueError("only assistant messages may set tool_calls")
        return self


class ToolSpec(_Strict):
    """What the model is told about a tool."""

    name: str = Field(min_length=1)
    description: str
    parameters: dict[str, object]


class LLMRequest(_Strict):
    model: str = Field(min_length=1)
    max_tokens: int = Field(default=1024, ge=1)
    system: str | None = None
    messages: list[Message] = Field(min_length=1)
    tools: list[ToolSpec] = Field(default_factory=list)


class Usage(_Strict):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


StopReason = Literal["end_turn", "tool_use", "max_tokens"]


class LLMResponse(_Strict):
    stop_reason: StopReason
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage
    provider_metadata: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_tool_calls(self) -> Self:
        if self.stop_reason == "tool_use" and not self.tool_calls:
            raise ValueError("tool_use requires at least one tool call")
        if self.stop_reason == "end_turn" and self.tool_calls:
            raise ValueError("end_turn must not contain tool calls")
        ids = [call.id for call in self.tool_calls]
        if len(ids) != len(set(ids)):
            raise ValueError("tool call ids must be unique")
        return self
