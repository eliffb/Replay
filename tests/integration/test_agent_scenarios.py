"""End to end: agent loop -> MockClient -> HTTP -> mock server (in process).

No Docker or network needed: httpx calls the FastAPI app directly.
"""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from mock_llm.server import create_app
from replay.events import RunFailed, ToolResulted
from replay.llm.mock import MockClient
from replay.llm.types import LLMRequest, LLMResponse
from replay.state_machine import RunStatus
from replay.tools.builtin import default_registry
from replay.tools.registry import (
    SideEffect,
    Tool,
    ToolArguments,
    ToolContext,
    ToolRegistry,
)
from replay.worker.agent_loop import AgentConfig, AgentResult, run_agent


@pytest.fixture
async def llm() -> AsyncIterator[MockClient]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as http:
        yield MockClient(http)


@pytest.fixture
def tools(tmp_path: Path) -> ToolRegistry:
    return default_registry(tmp_path, {})


async def _run(
    llm: MockClient, tools: ToolRegistry, config: AgentConfig
) -> AgentResult:
    return await run_agent("run-1", "do it", llm, tools, config)


def _types(result: AgentResult) -> list[str]:
    return [event.event_type for event in result.events]


async def test_scenario_a_single_tool(llm: MockClient, tools: ToolRegistry) -> None:
    result = await _run(llm, tools, AgentConfig(model="single_tool"))

    assert result.status is RunStatus.SUCCEEDED
    assert result.output == "The tool said: hello"
    assert result.total_tokens == 120 + 25 + 180 + 12
    assert [m.role for m in result.messages] == [
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert _types(result) == [
        "StepStarted",
        "LlmRequested",
        "LlmResponded",
        "ToolRequested",
        "ToolResulted",
        "StepCompleted",
        "StepStarted",
        "LlmRequested",
        "LlmResponded",
        "StepCompleted",
        "RunSucceeded",
    ]


async def test_recorded_request_is_not_changed_by_later_steps(
    llm: MockClient, tools: ToolRegistry
) -> None:
    result = await _run(llm, tools, AgentConfig(model="single_tool"))

    first = next(e for e in result.events if e.event_type == "LlmRequested")
    assert len(first.model_dump()["request"]["messages"]) == 1


async def test_scenario_b_tool_error_goes_back_to_the_model(
    llm: MockClient, tools: ToolRegistry
) -> None:
    config = AgentConfig(model="tool_error", allowed_tools=["fake_http_get"])
    result = await _run(llm, tools, config)

    assert result.status is RunStatus.SUCCEEDED
    tool_event = next(e for e in result.events if isinstance(e, ToolResulted))
    assert tool_event.is_error
    assert result.messages[2].is_error
    assert "404" in (result.messages[2].content or "")


async def test_scenario_c_max_steps(llm: MockClient, tools: ToolRegistry) -> None:
    result = await _run(llm, tools, AgentConfig(model="max_steps", max_steps=3))

    assert result.status is RunStatus.FAILED
    assert result.error_class == "MaxStepsExceeded"
    assert _types(result).count("LlmRequested") == 3
    assert isinstance(result.events[-1], RunFailed)


async def test_token_budget_stops_before_running_tools(
    llm: MockClient, tools: ToolRegistry
) -> None:
    config = AgentConfig(model="max_steps", max_total_tokens=100)

    result = await _run(llm, tools, config)

    assert result.error_class == "TokenBudgetExceeded"
    assert "ToolRequested" not in _types(result)


async def test_llm_error_fails_the_run_cleanly(
    llm: MockClient, tools: ToolRegistry
) -> None:
    result = await _run(llm, tools, AgentConfig(model="no_such_scenario"))

    assert result.status is RunStatus.FAILED
    assert result.error_class == "LLMBadRequestError"


class _ScriptedLLM:
    def __init__(self, *responses: dict[str, object]) -> None:
        self._responses = [LLMResponse.model_validate(r) for r in responses]

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return self._responses.pop(0)


def _tool_use(*names: str) -> dict[str, object]:
    return {
        "stop_reason": "tool_use",
        "tool_calls": [{"id": f"c{i}", "name": n} for i, n in enumerate(names)],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


_DONE: dict[str, object] = {
    "stop_reason": "end_turn",
    "content": "done",
    "usage": {"input_tokens": 1, "output_tokens": 1},
}


def _custom_tool(name: str, behaviour: str) -> Tool:
    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
        if behaviour == "crash":
            raise RuntimeError("secret internal detail")
        await asyncio.sleep(10)
        return "too late"

    return Tool(
        name=name,
        description=name,
        parameters={"type": "object"},
        handler=handler,
        side_effect=SideEffect.NONE,
        idempotent=True,
        reconcile=None,
    )


async def test_every_bad_tool_call_gets_an_error_result() -> None:
    tools = ToolRegistry()
    tools.register(_custom_tool("crash", "crash"))
    tools.register(_custom_tool("slow", "slow"))
    llm = _ScriptedLLM(_tool_use("unknown", "crash", "slow"), _DONE)
    config = AgentConfig(model="x", tool_timeout=0.01)

    result = await run_agent("run-1", "go", llm, tools, config)

    assert result.status is RunStatus.SUCCEEDED
    results = [m for m in result.messages if m.role == "tool"]
    assert [m.tool_call_id for m in results] == ["c0", "c1", "c2"]
    assert all(m.is_error for m in results)
    assert "secret" not in (results[1].content or "")
    assert "timed out" in (results[2].content or "")


async def test_truncated_response_fails_the_run(tools: ToolRegistry) -> None:
    llm = _ScriptedLLM({**_DONE, "stop_reason": "max_tokens"})

    result = await run_agent("run-1", "go", llm, tools, AgentConfig(model="x"))

    assert result.error_class == "ResponseTruncated"
