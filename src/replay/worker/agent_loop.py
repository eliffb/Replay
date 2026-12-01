"""The agent loop: ask the model, run the tools it asks for, repeat.

The loop keeps no state of its own. Each turn it looks at the RunState, decides
the next action, records it as an event, and only then moves on. So a new
process can continue any run from its events (see docs/adr/002).
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from replay.core.fold import RunState, apply, fold
from replay.events import (
    EventBase,
    LlmRequested,
    LlmResponded,
    RunCreated,
    RunFailed,
    RunStarted,
    RunSucceeded,
    StepCompleted,
    StepStarted,
    ToolRequested,
    ToolResulted,
)
from replay.llm.client import LLMClient
from replay.llm.errors import LLMError
from replay.llm.types import LLMRequest, Message, ToolCall
from replay.state_machine import RunStatus
from replay.tools.registry import ToolError, ToolRegistry, UnknownToolError

logger = logging.getLogger(__name__)


class AgentConfig(BaseModel):
    """What a run is allowed to do. Stored in runs.agent_def."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(min_length=1)
    system: str | None = None
    max_steps: int = Field(default=10, ge=1)
    # Budget for the whole run (input + output, summed over all calls).
    max_total_tokens: int = Field(default=20_000, ge=1)
    # Output limit for a single LLM call.
    max_tokens: int = Field(default=1024, ge=1)
    tool_timeout: float = Field(default=30.0, gt=0)


class EventSink(Protocol):
    async def append(self, event: EventBase, state: RunState) -> None:
        """Persist `event`. `state` is the run state including it."""
        ...


async def drive(
    state: RunState,
    config: AgentConfig,
    llm: LLMClient,
    tools: ToolRegistry,
    sink: EventSink,
    should_stop: Callable[[], bool] = lambda: False,
) -> RunState:
    """Advance a running run until it finishes or `should_stop` says so."""

    async def emit(event: EventBase) -> None:
        nonlocal state
        new_state = apply(state, event)  # rejects impossible events first
        await sink.append(event, new_state)  # write first...
        state = new_state  # ...then move on

    async def fail(error_class: str, message: str) -> None:
        await emit(
            RunFailed(
                run_id=state.run_id, error_class=error_class, error_message=message
            )
        )

    while state.status is RunStatus.RUNNING and not should_stop():
        run_id, step_no, response = state.run_id, state.step_no, state.response

        if not state.step_open:
            if response is not None and response.stop_reason == "end_turn":
                await emit(
                    RunSucceeded(run_id=run_id, output=response.content or "")
                )
            elif step_no >= config.max_steps:
                await fail(
                    "MaxStepsExceeded",
                    f"No final answer after {config.max_steps} steps",
                )
            else:
                await emit(StepStarted(run_id=run_id, step_no=step_no + 1))

        elif response is None:
            request = state.request
            if request is None:
                request = LLMRequest(
                    model=config.model,
                    system=config.system,
                    max_tokens=config.max_tokens,
                    messages=list(state.messages),
                    tools=tools.specs(),
                )
                await emit(
                    LlmRequested(
                        run_id=run_id,
                        step_no=step_no,
                        request=request.model_dump(mode="json"),
                    )
                )
            # After a crash the recorded request is sent again, unchanged.
            try:
                answer = await llm.complete(request)
            except LLMError as exc:
                # Retries and the "dead" state arrive in week 5.
                await fail(type(exc).__name__, str(exc))
                continue
            await emit(
                LlmResponded(
                    run_id=run_id,
                    step_no=step_no,
                    response=answer.model_dump(mode="json"),
                )
            )

        elif response.stop_reason == "max_tokens":
            await fail("ResponseTruncated", "The model hit the per-call token limit")

        elif not state.pending_calls:
            await emit(StepCompleted(run_id=run_id, step_no=step_no))

        # Check the budget before running tools: no more LLM calls will follow,
        # so their side effects would be useless.
        elif (
            not state.requested_calls
            and state.total_tokens >= config.max_total_tokens
        ):
            await fail(
                "TokenBudgetExceeded",
                f"Used {state.total_tokens} of {config.max_total_tokens} tokens",
            )

        else:
            # One at a time, in the order the model asked (replay needs it).
            call = state.pending_calls[0]
            if call.id not in state.requested_calls:
                await emit(
                    ToolRequested(
                        run_id=run_id,
                        step_no=step_no,
                        tool_name=call.name,
                        tool_call_id=call.id,
                        arguments=call.arguments,
                    )
                )
            elif not _safe_to_repeat(tools, call.name):
                # Requested before a crash: it may or may not have happened.
                await fail(
                    "ToolOutcomeUnknown",
                    f"{call.name} may already have run and is not idempotent",
                )
                continue
            content, is_error = await _run_tool(tools, call, config.tool_timeout)
            await emit(
                ToolResulted(
                    run_id=run_id,
                    step_no=step_no,
                    tool_call_id=call.id,
                    result={"content": content},
                    is_error=is_error,
                )
            )

    return state


def _safe_to_repeat(tools: ToolRegistry, name: str) -> bool:
    try:
        return tools.get(name).idempotent
    except UnknownToolError:
        return True  # it cannot do anything


async def _run_tool(
    tools: ToolRegistry, call: ToolCall, timeout: float
) -> tuple[str, bool]:
    """Return (content, is_error). A failing tool must not crash the run."""
    try:
        async with asyncio.timeout(timeout):
            content = await tools.execute(call.name, call.arguments)
        # Postgres jsonb cannot store NUL characters.
        return content.replace("\x00", "�"), False
    except ToolError as exc:
        return str(exc), True
    except TimeoutError:
        return f"Tool {call.name} timed out after {timeout}s", True
    except Exception:
        # A bug in a tool. Log the details, but do not leak them to the model.
        logger.exception("Tool %s crashed", call.name)
        return f"Tool {call.name} failed unexpectedly", True


# --- In-memory execution (no database) ---------------------------------------


@dataclass
class AgentResult:
    run_id: str
    status: RunStatus
    output: str | None
    error_class: str | None
    total_tokens: int
    messages: list[Message]
    events: list[EventBase] = field(default_factory=list)


class _MemorySink:
    def __init__(self) -> None:
        self.events: list[EventBase] = []

    async def append(self, event: EventBase, state: RunState) -> None:
        self.events.append(event)


async def run_agent(
    run_id: str,
    user_input: str,
    llm: LLMClient,
    tools: ToolRegistry,
    config: AgentConfig,
) -> AgentResult:
    start = fold(
        [
            RunCreated(run_id=run_id, input={"prompt": user_input}),
            RunStarted(run_id=run_id),
        ]
    )
    sink = _MemorySink()
    state = await drive(start, config, llm, tools, sink)
    return AgentResult(
        run_id=run_id,
        status=state.status,
        output=state.output,
        error_class=state.error_class,
        total_tokens=state.total_tokens,
        messages=list(state.messages),
        events=sink.events,
    )
