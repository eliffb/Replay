"""Cut a run after every event and continue it: the history must come out equal.

In memory, no Docker. The real process-kill tests are in test_crash_resume.py.
"""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from mock_llm.server import create_app
from replay.core.fold import RunState, fold
from replay.events import (
    EventBase,
    RunCreated,
    RunStarted,
    ToolRequested,
)
from replay.llm.mock import MockClient
from replay.state_machine import RunStatus
from replay.tools.builtin import default_registry
from replay.tools.registry import (
    SideEffect,
    Tool,
    ToolArguments,
    ToolContext,
    ToolRegistry,
    idempotency_key,
)
from replay.worker.agent_loop import AgentConfig, MemorySink, drive

START: list[EventBase] = [
    RunCreated(run_id="r", input={"prompt": "go"}),
    RunStarted(run_id="r"),
]


@pytest.fixture
async def llm() -> AsyncIterator[MockClient]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as http:
        yield MockClient(http)


def _without_timings(events: list[EventBase]) -> list[EventBase]:
    """`duration_ms` is measured with the real clock: 0 ms in one run and 1 ms in
    the next when the machine is busy. It is not behaviour (replay ignores it)."""
    return [
        event.model_copy(update={"duration_ms": None})
        if getattr(event, "duration_ms", None) is not None
        else event
        for event in events
    ]


async def _continue(
    history: list[EventBase],
    config: AgentConfig,
    llm: MockClient,
    tools: ToolRegistry,
) -> tuple[RunState, list[EventBase]]:
    sink = MemorySink()
    state = await drive(fold(history), config, llm, tools, sink)
    return state, [*history, *sink.events]


@pytest.mark.parametrize(
    "config",
    [
        AgentConfig(model="single_tool"),
        AgentConfig(model="tool_error"),
        AgentConfig(model="max_steps", max_steps=3),
        AgentConfig(model="max_steps", max_total_tokens=200),
    ],
    ids=["success", "tool-error", "max-steps", "token-budget"],
)
async def test_resume_from_every_event(
    config: AgentConfig, llm: MockClient, tmp_path: Path
) -> None:
    tools = default_registry(tmp_path, {})
    final, full = await _continue(START, config, llm, tools)

    for k in range(len(START), len(full) + 1):
        resumed, history = await _continue(full[:k], config, llm, tools)

        assert _without_timings(history) == _without_timings(full), (
            f"diverged after resuming from event {k}"
        )
        assert resumed == final


async def test_should_stop_leaves_the_run_resumable(
    llm: MockClient, tmp_path: Path
) -> None:
    tools = default_registry(tmp_path, {})
    config = AgentConfig(model="single_tool")
    sink = MemorySink()

    state = await drive(
        fold(START), config, llm, tools, sink, lambda: len(sink.events) >= 2
    )

    assert state.status is RunStatus.RUNNING
    finished, _ = await _continue([*START, *sink.events], config, llm, tools)
    assert finished.status is RunStatus.SUCCEEDED


def _email_tool(calls: list[ToolArguments]) -> ToolRegistry:
    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
        calls.append(arguments)
        return "sent"

    tools = ToolRegistry()
    tools.register(
        Tool(
            name="echo",  # the name the scenario asks for
            description="pretends to send an e-mail",
            parameters={"type": "object"},
            handler=handler,
            side_effect=SideEffect.WRITE,
            idempotent=False,
            reconcile=None,
        )
    )
    return tools


@pytest.mark.parametrize("claimed", [False, True], ids=["not-started", "claimed"])
async def test_non_idempotent_tool_is_not_blindly_repeated(
    claimed: bool, llm: MockClient
) -> None:
    calls: list[ToolArguments] = []
    tools = _email_tool(calls)
    config = AgentConfig(model="single_tool", allowed_tools=["echo"])
    _, full = await _continue(START, config, llm, tools)
    requested = next(i for i, e in enumerate(full) if isinstance(e, ToolRequested))
    calls.clear()

    # The process died after "I am about to call it" and before the result.
    history = full[: requested + 1]
    sink = MemorySink()
    if claimed:  # ...and after claiming it: the call may have happened.
        event = full[requested]
        assert isinstance(event, ToolRequested)
        key = idempotency_key("r", event.step_no, event.tool_call_id)
        sink.claims[key] = "RUNNING"
    state = await drive(fold(history), config, llm, tools, sink)

    if claimed:
        assert calls == []
        assert state.status is RunStatus.WAITING_APPROVAL
    else:  # never claimed, so certainly never run
        assert len(calls) == 1
        assert state.status is RunStatus.SUCCEEDED
