"""Retries, giving up, and unknown tool outcomes. In memory, no Docker."""

import asyncio
import random
from datetime import UTC, datetime, timedelta

import pytest

from replay.clock import FakeClock
from replay.core.fold import InvalidEventError, RunState, fold
from replay.events import (
    EventBase,
    RetryScheduled,
    RunCreated,
    RunStarted,
    StepStarted,
)
from replay.llm.errors import LLMRateLimitError, LLMServerError
from replay.llm.types import LLMRequest, LLMResponse
from replay.retry import RetryPolicy, backoff_seconds
from replay.state_machine import RunStatus
from replay.tools.registry import (
    RetryableToolError,
    SideEffect,
    Tool,
    ToolArguments,
    ToolContext,
    ToolRegistry,
)
from replay.worker.agent_loop import AgentConfig, MemorySink, drive, run_agent

NOW = datetime(2026, 1, 1, tzinfo=UTC)
START: list[EventBase] = [
    RunCreated(run_id="r", input={"prompt": "go"}),
    RunStarted(run_id="r"),
]
USAGE = {"input_tokens": 1, "output_tokens": 1}
CALL = LLMResponse.model_validate(
    {
        "stop_reason": "tool_use",
        "tool_calls": [{"id": "c1", "name": "act"}],
        "usage": USAGE,
    }
)
DONE = LLMResponse.model_validate(
    {"stop_reason": "end_turn", "content": "done", "usage": USAGE}
)


class ScriptedLLM:
    """Gives the next item each call; an exception is raised."""

    def __init__(self, *script: LLMResponse | Exception) -> None:
        self.script = list(script)
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class ActTool:
    """A non-idempotent tool that fails as scripted."""

    def __init__(self, *failures: str, reconcile: bool = False) -> None:
        self.failures = list(failures)
        self.effects: list[str] = []
        self.keys: list[str] = []
        self.can_reconcile = reconcile

    async def handler(self, arguments: ToolArguments, context: ToolContext) -> str:
        self.keys.append(context.idempotency_key)
        failure = self.failures.pop(0) if self.failures else None
        if failure == "refused":  # nothing happened
            raise RetryableToolError("503, try later")
        if failure == "lost-before":
            await asyncio.sleep(10)
        self.effects.append("done")
        if failure == "lost-after":  # it happened, the answer never arrives
            await asyncio.sleep(10)
        return "ok"

    async def reconcile(
        self, arguments: ToolArguments, context: ToolContext
    ) -> str | None:
        return "ok (found)" if self.effects else None

    def registry(self, idempotent: bool = False) -> ToolRegistry:
        tools = ToolRegistry()
        tools.register(
            Tool(
                name="act",
                description="act",
                parameters={"type": "object"},
                handler=self.handler,
                side_effect=SideEffect.WRITE,
                idempotent=idempotent,
                reconcile=self.reconcile if self.can_reconcile else None,
            )
        )
        return tools


def _config(**options: object) -> AgentConfig:
    return AgentConfig.model_validate(
        {"model": "x", "tool_timeout": 0.01, "allowed_tools": ["act"], **options}
    )


@pytest.mark.parametrize("attempt", [1, 2, 3, 10, 5000])
def test_backoff_is_jittered_and_capped(attempt: int) -> None:
    rng = random.Random(1)
    delays = [backoff_seconds(attempt, 1.0, 8.0, rng) for _ in range(200)]

    ceiling = min(8.0, 2.0 ** min(attempt - 1, 60))
    assert all(0 <= delay <= ceiling for delay in delays)
    assert len(set(delays)) > 100  # jitter: they do not come back together


def test_retry_after_is_a_lower_bound() -> None:
    policy = RetryPolicy(FakeClock(NOW), random.Random(1))

    assert policy.retry_at(1, 1.0, 60.0, retry_after=30) >= NOW + timedelta(seconds=30)


async def test_transient_llm_errors_are_retried_with_the_same_request() -> None:
    llm = ScriptedLLM(LLMServerError("500"), LLMRateLimitError("429"), DONE)
    sink = MemorySink()
    policy = RetryPolicy(FakeClock(NOW), random.Random(1))
    state: RunState = fold(START)

    while state.status is RunStatus.RUNNING:
        state = await drive(state, _config(), llm, ToolRegistry(), sink, retry=policy)

    assert state.status is RunStatus.SUCCEEDED
    types = [event.event_type for event in sink.events]
    assert types.count("RetryScheduled") == 2
    assert types.count("LlmRequested") == 1
    assert llm.requests[0] == llm.requests[1] == llm.requests[2]


async def test_drive_stops_after_scheduling_a_retry() -> None:
    llm = ScriptedLLM(LLMServerError("500"), DONE)

    state = await drive(fold(START), _config(), llm, ToolRegistry(), MemorySink())

    assert state.status is RunStatus.RUNNING
    assert state.retry_at is not None
    assert state.attempts == 1
    assert len(llm.requests) == 1


async def test_too_many_llm_errors_make_the_run_dead() -> None:
    llm = ScriptedLLM(*[LLMServerError("500")] * 3)

    result = await run_agent("r", "go", llm, ToolRegistry(), _config(max_attempts=3))

    assert result.status is RunStatus.DEAD
    assert result.error_class == "LLMServerError"
    assert len(llm.requests) == 3


async def test_refused_tool_call_is_retried_with_the_same_key() -> None:
    act = ActTool("refused", "refused")

    result = await run_agent(
        "r", "go", ScriptedLLM(CALL, DONE), act.registry(), _config()
    )

    assert result.status is RunStatus.SUCCEEDED
    assert act.effects == ["done"]
    assert len(act.keys) == 3
    assert len(set(act.keys)) == 1


async def test_lost_answer_without_reconcile_asks_a_human() -> None:
    act = ActTool("lost-after")

    result = await run_agent(
        "r", "go", ScriptedLLM(CALL, DONE), act.registry(), _config()
    )

    assert result.status is RunStatus.WAITING_APPROVAL
    assert result.events[-1].event_type == "ApprovalRequested"
    assert act.effects == ["done"]  # and never a second time


@pytest.mark.parametrize(
    ("failure", "calls"), [("lost-after", 1), ("lost-before", 2)]
)
async def test_lost_answer_with_reconcile_resolves_itself(
    failure: str, calls: int
) -> None:
    act = ActTool(failure, reconcile=True)

    result = await run_agent(
        "r", "go", ScriptedLLM(CALL, DONE), act.registry(), _config()
    )

    assert result.status is RunStatus.SUCCEEDED
    assert act.effects == ["done"]
    assert len(act.keys) == calls


async def test_timeout_of_an_idempotent_tool_goes_to_the_model() -> None:
    act = ActTool("lost-after")

    result = await run_agent(
        "r", "go", ScriptedLLM(CALL, DONE), act.registry(idempotent=True), _config()
    )

    assert result.status is RunStatus.SUCCEEDED
    assert [m.is_error for m in result.messages if m.role == "tool"] == [True]


def test_retry_attempts_must_count_up() -> None:
    retry = RetryScheduled(
        run_id="r",
        step_no=1,
        target="llm",
        attempt=2,
        retry_at=NOW,
        error_class="X",
        error_message="x",
    )

    with pytest.raises(InvalidEventError):
        fold([*START, StepStarted(run_id="r", step_no=1), retry])
