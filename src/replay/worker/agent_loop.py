"""The agent loop: ask the model, run the tools it asks for, repeat.

Week 2 runs in a single process and keeps events in memory.
"""

import asyncio
import logging
from dataclasses import dataclass, field

from replay.events import (
    EventBase,
    LlmRequested,
    LlmResponded,
    RunFailed,
    RunSucceeded,
    StepCompleted,
    StepStarted,
    ToolRequested,
    ToolResulted,
)
from replay.llm.client import LLMClient
from replay.llm.errors import LLMError
from replay.llm.types import LLMRequest, Message, ToolCall
from replay.state_machine import RunStatus, transition
from replay.tools.registry import ToolError, ToolRegistry

logger = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class AgentConfig:
    model: str
    system: str | None = None
    max_steps: int = 10
    # Budget for the whole run (input + output, summed over all calls).
    max_total_tokens: int = 20_000
    # Output limit for a single LLM call.
    max_tokens: int = 1024
    tool_timeout: float = 30.0


@dataclass
class AgentResult:
    run_id: str
    status: RunStatus = RunStatus.PENDING
    output: str | None = None
    error_class: str | None = None
    total_tokens: int = 0
    messages: list[Message] = field(default_factory=list)
    events: list[EventBase] = field(default_factory=list)

    def move_to(self, status: RunStatus) -> None:
        self.status = transition(self.status, status)

    def succeed(self, output: str) -> "AgentResult":
        self.move_to(RunStatus.SUCCEEDED)
        self.output = output
        self.events.append(RunSucceeded(run_id=self.run_id, output=output))
        return self

    def fail(self, error_class: str, message: str) -> "AgentResult":
        self.move_to(RunStatus.FAILED)
        self.error_class = error_class
        self.events.append(
            RunFailed(
                run_id=self.run_id, error_class=error_class, error_message=message
            )
        )
        return self


async def run_agent(
    run_id: str,
    user_input: str,
    llm: LLMClient,
    tools: ToolRegistry,
    config: AgentConfig,
) -> AgentResult:
    result = AgentResult(
        run_id=run_id, messages=[Message(role="user", content=user_input)]
    )
    result.move_to(RunStatus.RUNNING)

    for step_no in range(1, config.max_steps + 1):
        result.events.append(StepStarted(run_id=run_id, step_no=step_no))

        request = LLMRequest(
            model=config.model,
            system=config.system,
            max_tokens=config.max_tokens,
            # Copy: the request must not change when the history grows.
            messages=list(result.messages),
            tools=tools.specs(),
        )
        result.events.append(
            LlmRequested(
                run_id=run_id,
                step_no=step_no,
                request=request.model_dump(mode="json"),
            )
        )

        try:
            response = await llm.complete(request)
        except LLMError as exc:
            # Retries and the "dead" state arrive in week 5.
            return result.fail(type(exc).__name__, str(exc))

        result.events.append(
            LlmResponded(
                run_id=run_id,
                step_no=step_no,
                response=response.model_dump(mode="json"),
            )
        )
        result.total_tokens += response.usage.total_tokens
        result.messages.append(
            Message(
                role="assistant",
                content=response.content,
                tool_calls=response.tool_calls,
                provider_metadata=response.provider_metadata,
            )
        )

        if response.stop_reason == "max_tokens":
            return result.fail(
                "ResponseTruncated", "The model hit the per-call token limit"
            )

        if response.stop_reason == "end_turn":
            # A finished answer is kept even if it crossed the budget.
            result.events.append(StepCompleted(run_id=run_id, step_no=step_no))
            return result.succeed(response.content or "")

        # Check the budget before running tools: no more LLM calls will follow,
        # so their side effects would be useless.
        if result.total_tokens >= config.max_total_tokens:
            return result.fail(
                "TokenBudgetExceeded",
                f"Used {result.total_tokens} of {config.max_total_tokens} tokens",
            )

        # One at a time, in the order the model asked (replay needs the order).
        for call in response.tool_calls:
            result.events.append(
                ToolRequested(
                    run_id=run_id,
                    step_no=step_no,
                    tool_name=call.name,
                    tool_call_id=call.id,
                    arguments=call.arguments,
                )
            )
            content, is_error = await _run_tool(tools, call, config.tool_timeout)
            result.events.append(
                ToolResulted(
                    run_id=run_id,
                    step_no=step_no,
                    tool_call_id=call.id,
                    result={"content": content},
                    is_error=is_error,
                )
            )
            result.messages.append(
                Message(
                    role="tool",
                    tool_call_id=call.id,
                    content=content,
                    is_error=is_error,
                )
            )

        result.events.append(StepCompleted(run_id=run_id, step_no=step_no))

    return result.fail(
        "MaxStepsExceeded", f"No final answer after {config.max_steps} steps"
    )


async def _run_tool(
    tools: ToolRegistry, call: ToolCall, timeout: float
) -> tuple[str, bool]:
    """Return (content, is_error). A failing tool must not crash the run."""
    try:
        async with asyncio.timeout(timeout):
            return await tools.execute(call.name, call.arguments), False
    except ToolError as exc:
        return str(exc), True
    except TimeoutError:
        return f"Tool {call.name} timed out after {timeout}s", True
    except Exception:
        # A bug in a tool. Log the details, but do not leak them to the model.
        logger.exception("Tool %s crashed", call.name)
        return f"Tool {call.name} failed unexpectedly", True
