"""The agent loop with permissions and human answers. In memory, no Docker."""

import pytest

from replay.core.fold import InvalidEventError, RunState, apply, fold
from replay.events import (
    ApprovalDecided,
    EventBase,
    RunCreated,
    RunStarted,
    ToolDenied,
    ToolRequested,
)
from replay.llm.types import LLMRequest, LLMResponse
from replay.state_machine import RunStatus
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
USAGE = {"input_tokens": 1, "output_tokens": 1}


class LLM:
    """Asks for `pay` once, then finishes."""

    def __init__(self, arguments: dict[str, object] | None = None) -> None:
        self.arguments = {"amount": "5"} if arguments is None else arguments
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            call = {"id": "c1", "name": "pay", "arguments": self.arguments}
            return LLMResponse.model_validate(
                {"stop_reason": "tool_use", "tool_calls": [call], "usage": USAGE}
            )
        return LLMResponse.model_validate(
            {"stop_reason": "end_turn", "content": "done", "usage": USAGE}
        )


class Pay:
    def __init__(self) -> None:
        self.calls: list[ToolArguments] = []

    async def handler(self, arguments: ToolArguments, context: ToolContext) -> str:
        self.calls.append(arguments)
        return "paid"

    def registry(self) -> ToolRegistry:
        tools = ToolRegistry()
        tools.register(
            Tool(
                name="pay",
                description="pay",
                parameters={"type": "object", "required": ["amount"]},
                handler=self.handler,
                side_effect=SideEffect.DESTRUCTIVE,
                idempotent=False,
                reconcile=None,
            )
        )
        return tools


class Session:
    def __init__(self, llm: LLM | None = None, **config: object) -> None:
        self.pay = Pay()
        self.llm = llm or LLM()
        self.sink = MemorySink()
        self.config = AgentConfig.model_validate(
            {"model": "x", "allowed_tools": ["pay"], **config}
        )
        self.state: RunState = fold(START)

    async def drive(self) -> RunState:
        self.state = await drive(
            self.state, self.config, self.llm, self.pay.registry(), self.sink
        )
        return self.state

    async def answer(self, decision: str, comment: str = "") -> RunState:
        event = ApprovalDecided.model_validate(
            {
                "run_id": "r",
                "step_no": 1,
                "tool_call_id": "c1",
                "decision": decision,
                "decided_by": "elif",
                "comment": comment,
            }
        )
        self.state = apply(self.state, event)
        await self.sink.append(event, self.state)
        return await self.drive()

    def tool_message(self) -> str:
        [message] = [m for m in self.state.messages if m.role == "tool"]
        return message.content or ""

    def types(self) -> list[str]:
        return [event.event_type for event in self.sink.events]


async def test_destructive_call_waits_and_runs_after_approval() -> None:
    session = Session()

    assert (await session.drive()).status is RunStatus.WAITING_APPROVAL
    assert session.pay.calls == []

    assert (await session.answer("approve")).status is RunStatus.SUCCEEDED
    assert len(session.pay.calls) == 1
    assert session.types().count("ApprovalRequested") == 1


@pytest.mark.parametrize(
    ("on_reject", "status"),
    [("skip", RunStatus.SUCCEEDED), ("fail", RunStatus.FAILED)],
)
async def test_rejected_call_never_runs(on_reject: str, status: RunStatus) -> None:
    session = Session(on_reject=on_reject)
    await session.drive()

    state = await session.answer("reject", "too expensive")

    assert state.status is status
    assert session.pay.calls == []
    if on_reject == "skip":
        assert session.tool_message() == "Not allowed: too expensive"
    else:
        assert state.error_class == "ApprovalRejected"


async def test_unlisted_tool_is_denied_and_hidden_from_the_model() -> None:
    session = Session(allowed_tools=[])

    state = await session.drive()

    assert state.status is RunStatus.SUCCEEDED
    assert session.pay.calls == []
    assert session.llm.requests[0].tools == []
    [denied] = [e for e in session.sink.events if isinstance(e, ToolDenied)]
    assert denied.decided_by == "policy"
    assert "allow-list" in denied.reason


async def test_nobody_is_asked_about_a_call_that_cannot_run() -> None:
    session = Session(LLM(arguments={}))  # "amount" is required

    state = await session.drive()

    assert state.status is RunStatus.SUCCEEDED
    assert "ApprovalRequested" not in session.types()
    assert "Invalid arguments" in session.tool_message()


async def test_secrets_are_not_written_to_the_request_events() -> None:
    session = Session(LLM(arguments={"amount": "5", "api_key": "abc"}))

    await session.drive()

    [requested] = [e for e in session.sink.events if isinstance(e, ToolRequested)]
    assert requested.arguments["api_key"] == "[redacted]"
    await session.answer("approve")
    assert session.pay.calls[0]["api_key"] == "abc"


@pytest.mark.parametrize(
    ("decision", "calls", "message"),
    [
        ("approve", 1, "paid"),
        ("mark_done", 0, "it is on the bank statement"),
        ("reject", 0, "whether it ran before is unknown"),
    ],
)
async def test_answering_an_unknown_outcome(
    decision: str, calls: int, message: str
) -> None:
    session = Session(approval_risks=[])
    # A previous worker claimed the call and died.
    session.sink.claims[idempotency_key("r", 1, "c1")] = "RUNNING"
    assert (await session.drive()).status is RunStatus.WAITING_APPROVAL

    state = await session.answer(decision, "it is on the bank statement")

    assert state.status is RunStatus.SUCCEEDED
    assert len(session.pay.calls) == calls
    assert message in session.tool_message()


async def test_a_call_that_never_started_cannot_be_marked_done() -> None:
    session = Session()
    await session.drive()

    with pytest.raises(InvalidEventError):
        await session.answer("mark_done")


async def test_no_answer_without_a_question() -> None:
    with pytest.raises(InvalidEventError):
        await Session().answer("approve")
