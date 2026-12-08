"""Mode 2: the same input, a new model or prompt, recorded tool results.

Nothing is executed and nothing is written to the database. A call that was
never recorded has no result to give, so the re-execution stops there rather
than invent one.
"""

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass

from replay.clock import SystemClock
from replay.core.fold import RunState, apply, fold
from replay.events import (
    ApprovalChoice,
    ApprovalDecided,
    EventBase,
    LlmResponded,
    RunStarted,
    ToolRequested,
    ToolResulted,
)
from replay.hashing import canonical_json
from replay.llm.client import LLMClient
from replay.llm.types import LLMResponse, ToolCall
from replay.replay.recording import Recording
from replay.replay.tools import recorded_registry
from replay.state_machine import RunStatus
from replay.tools.registry import ToolContext, ToolRegistry
from replay.worker.agent_loop import AgentConfig, MemorySink, ToolOutcome, drive

_LONGEST_WAIT = 30.0


class UnrecordedCall(Exception):
    def __init__(self, call: ToolCall) -> None:
        super().__init__(
            f"{call.name} {canonical_json(call.arguments)} was never recorded"
        )


@dataclass
class Reexecution:
    state: RunState
    events: list[EventBase]
    # Why it could not go on, if it could not.
    stopped: str | None = None

    @property
    def tools_called(self) -> list[str]:
        return called_tools(self.events)


def called_tools(events: list[EventBase]) -> list[str]:
    return [e.tool_name for e in events if isinstance(e, ToolRequested)]


def _key(name: str, arguments: dict[str, object]) -> tuple[str, str]:
    return name, canonical_json(arguments)


class _Results:
    """Recorded results, found by what was asked: ids differ between models."""

    def __init__(self, recording: Recording) -> None:
        self._results: dict[tuple[str, str], deque[ToolResulted]] = defaultdict(deque)
        asked: dict[str, ToolCall] = {}
        for event in recording.events:
            if isinstance(event, LlmResponded):
                response = LLMResponse.model_validate(event.response)
                asked = {call.id: call for call in response.tool_calls}
            elif isinstance(event, ToolResulted):
                call = asked.get(event.tool_call_id)
                if call is not None:
                    self._results[_key(call.name, call.arguments)].append(event)

    async def __call__(
        self,
        tools: ToolRegistry,
        call: ToolCall,
        context: ToolContext,
        timeout: float,
    ) -> ToolOutcome:
        queue = self._results.get(_key(call.name, call.arguments))
        if not queue:
            raise UnrecordedCall(call)
        recorded = queue.popleft()
        return ToolOutcome(
            "error" if recorded.is_error else "ok",
            str(recorded.result.get("content", "")),
            recorded.error_class,
        )


def _recorded_answer(recording: Recording, tool: str) -> ApprovalChoice:
    """What a person decided about this tool then; yes if nobody was asked,
    which is safe because nothing will run."""
    asked: dict[str, str] = {}
    for event in recording.events:
        if isinstance(event, ToolRequested):
            asked[event.tool_call_id] = event.tool_name
        elif (
            isinstance(event, ApprovalDecided)
            and asked.get(event.tool_call_id) == tool
            and event.decision == "reject"
        ):
            return "reject"
    return "approve"


async def reexecute(
    recording: Recording,
    llm: LLMClient,
    config: AgentConfig | None = None,
    tools: ToolRegistry | None = None,
) -> Reexecution:
    """`config` is the version under test; by default the recorded one."""
    recording.require_complete()
    config = config or recording.config()
    # `tools` are the current declarations; recorded ones fill the gaps.
    tools = recorded_registry(recording, tools)
    start = [recording.created, RunStarted(run_id=recording.run_id)]
    sink = MemorySink()
    sink.events.extend(start)
    state = fold(start)
    results = _Results(recording)
    try:
        while state.status in (RunStatus.RUNNING, RunStatus.WAITING_APPROVAL):
            if state.status is RunStatus.WAITING_APPROVAL:
                assert state.approval is not None
                decided = ApprovalDecided(
                    run_id=state.run_id,
                    step_no=state.step_no,
                    tool_call_id=state.approval.tool_call_id,
                    decision=_recorded_answer(
                        recording, state.pending_calls[0].name
                    ),
                    decided_by="replay",
                )
                state = apply(state, decided)
                await sink.append(decided, state)
                continue
            if state.retry_at is not None:
                wait = (state.retry_at - SystemClock().now()).total_seconds()
                await asyncio.sleep(min(max(wait, 0.0), _LONGEST_WAIT))
            state = await drive(state, config, llm, tools, sink, execute=results)
    except UnrecordedCall as exc:
        return Reexecution(fold(sink.events), sink.events, str(exc))
    return Reexecution(state, sink.events)
