"""The agent loop: ask the model, run the tools it asks for, repeat.

The loop keeps no state of its own. Each turn it looks at the RunState, decides
the next action, records it as an event, and only then moves on. So a new
process can continue any run from its events (see docs/adr/002).

A tool call is claimed in the journal before it runs. A claim left behind by a
dead worker means the outcome is unknown (docs/adr/006).
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from replay.core.fold import RunState, apply, fold
from replay.events import (
    ApprovalDecided,
    ApprovalKind,
    ApprovalRequested,
    EventBase,
    LlmRequested,
    LlmResponded,
    RetryScheduled,
    RunCreated,
    RunDead,
    RunFailed,
    RunStarted,
    RunSucceeded,
    StepCompleted,
    StepStarted,
    ToolDenied,
    ToolRequested,
    ToolResulted,
)
from replay.hashing import canonical_hash
from replay.llm.client import LLMClient
from replay.llm.errors import LLMError
from replay.llm.types import LLMRequest, Message, ToolCall
from replay.obs import tracing
from replay.retry import RetryPolicy
from replay.state_machine import RunStatus
from replay.tools.claims import Claim, ToolIntent
from replay.tools.policy import Decision, Verdict, evaluate
from replay.tools.redact import clean_result, redact_arguments
from replay.tools.registry import (
    RetryableToolError,
    SideEffect,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
    UnknownToolError,
    idempotency_key,
)
from replay.tools.untrusted import NOTE, mark_untrusted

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
    # Attempts per LLM or tool call before the run is dead.
    max_attempts: int = Field(default=5, ge=1)
    retry_base_seconds: float = Field(default=1.0, ge=0)
    retry_max_seconds: float = Field(default=60.0, ge=0)
    # Permissions (replay.tools.policy). None: only tools of risk "none".
    allowed_tools: list[str] | None = None
    approval_risks: list[SideEffect] = Field(
        default_factory=lambda: [SideEffect.DESTRUCTIVE]
    )
    # An unanswered question counts as "no" after this long.
    approval_timeout_seconds: float = Field(default=86_400.0, gt=0)
    on_reject: Literal["skip", "fail"] = "skip"


class EventSink(Protocol):
    async def append(self, event: EventBase, state: RunState) -> None:
        """Persist `event`. `state` is the run state including it."""
        ...

    async def claim_tool(self, intent: ToolIntent, rerun: bool = False) -> Claim:
        """Mark the call as running, before it runs.

        With `rerun`, the caller has established that running it again is safe.
        """
        ...

    async def mark_tool_unknown(self, intent: ToolIntent) -> None:
        """The call ended without telling us whether it happened."""
        ...


@dataclass(frozen=True)
class ToolOutcome:
    # ok / error: the model gets `content`. retry: it did not happen, try
    # again. ambiguous: it may or may not have happened.
    kind: Literal["ok", "error", "retry", "ambiguous"]
    content: str
    error_class: str = ""


# Runs one permitted call. Replay puts recorded results here.
ToolExecutor = Callable[
    [ToolRegistry, ToolCall, ToolContext, float], Awaitable[ToolOutcome]
]


async def drive(
    state: RunState,
    config: AgentConfig,
    llm: LLMClient,
    tools: ToolRegistry,
    sink: EventSink,
    should_stop: Callable[[], bool] = lambda: False,
    retry: RetryPolicy | None = None,
    execute: ToolExecutor | None = None,
) -> RunState:
    """Advance a running run until it finishes or has to wait.

    It returns early when `should_stop` says so, when a retry was scheduled
    (`state.retry_at`) or when a human must decide (`waiting_approval`).
    """
    policy = retry or RetryPolicy()
    run_tool = execute or _run_tool
    steps = tracing.StepTrace()

    async def emit(event: EventBase) -> None:
        nonlocal state
        new_state = apply(state, event)  # rejects impossible events first
        await sink.append(event, new_state)  # write first...
        state = new_state  # ...then move on
        if isinstance(event, StepStarted):
            steps.open(event.step_no)
        elif isinstance(event, StepCompleted):
            steps.close("completed")

    async def fail(error_class: str, message: str) -> None:
        await emit(
            RunFailed(
                run_id=state.run_id, error_class=error_class, error_message=message
            )
        )

    async def retry_later(
        target: Literal["llm", "tool"],
        error_class: str,
        message: str,
        retry_after: float | None = None,
    ) -> None:
        """Schedule another attempt, or give the run up if none are left."""
        attempt = state.attempts + 1
        if attempt >= config.max_attempts:
            await emit(
                RunDead(
                    run_id=state.run_id,
                    error_class=error_class,
                    error_message=f"Gave up after {attempt} attempts: {message}",
                )
            )
            return
        await emit(
            RetryScheduled(
                run_id=state.run_id,
                step_no=state.step_no,
                target=target,
                attempt=attempt,
                retry_at=policy.retry_at(
                    attempt,
                    config.retry_base_seconds,
                    config.retry_max_seconds,
                    retry_after,
                ),
                error_class=error_class,
                error_message=message,
            )
        )

    def judge(name: str) -> tuple[Tool | None, Verdict]:
        tool = _find_tool(tools, name)
        verdict = evaluate(
            config.allowed_tools,
            config.approval_risks,
            name,
            tool.side_effect if tool else None,
        )
        return tool, verdict

    async def ask_human(call: ToolCall, kind: ApprovalKind, reason: str) -> None:
        tool = _find_tool(tools, call.name)
        await emit(
            ApprovalRequested(
                run_id=state.run_id,
                step_no=state.step_no,
                tool_call_id=call.id,
                tool_name=call.name,
                reason=reason,
                kind=kind,
                arguments=_redacted(call.arguments),
                risk=tool.side_effect.value if tool else "",
                expires_at=policy.clock.now()
                + timedelta(seconds=config.approval_timeout_seconds),
            )
        )

    async def ask_about_unknown(call: ToolCall) -> None:
        await ask_human(
            call,
            "unknown_outcome",
            f"{call.name} may already have run and cannot be checked",
        )

    async def deny(call: ToolCall, reason: str, decided_by: str) -> None:
        await emit(
            ToolDenied(
                run_id=state.run_id,
                step_no=state.step_no,
                tool_call_id=call.id,
                tool_name=call.name,
                reason=reason,
                decided_by=decided_by,
            )
        )

    async def handle_call(call: ToolCall) -> bool:
        """A requested call: permission first. True if the loop must stop."""
        answer = state.approval
        if answer is not None and answer.tool_call_id != call.id:
            answer = None

        if answer is not None and answer.decision == "reject":
            reason = answer.comment or "rejected"
            if answer.kind == "unknown_outcome":
                reason += " (not run again; whether it ran before is unknown)"
            if config.on_reject == "fail":
                await fail("ApprovalRejected", f"{call.name}: {reason}")
            else:
                await deny(call, reason, answer.decided_by)
            return False
        if answer is not None and answer.decision == "mark_done":
            done = answer.comment or "A human confirmed that this already happened"
            await record_result(call, clean_result(done), False)
            return False

        tool, verdict = judge(call.name)
        if verdict.decision is Decision.DENY:
            await deny(call, verdict.reason, "policy")
            return False
        approved = answer is not None and answer.decision == "approve"
        if verdict.decision is Decision.REQUIRE_APPROVAL and not approved:
            assert tool is not None
            # Do not bother a human with a call that cannot run anyway.
            if _arguments_are_valid(tools, call):
                await ask_human(call, "permission", verdict.reason)
                return True
        return await call_tool(call)

    async def record_result(
        call: ToolCall,
        content: str,
        is_error: bool,
        error_class: str = "",
        duration_ms: int | None = None,
    ) -> None:
        await emit(
            ToolResulted(
                run_id=state.run_id,
                step_no=state.step_no,
                tool_call_id=call.id,
                result={"content": content},
                is_error=is_error,
                error_class=error_class,
                duration_ms=duration_ms,
            )
        )

    async def call_tool(call: ToolCall) -> bool:
        """One attempt at a permitted call. True if the loop must stop."""
        tool = _find_tool(tools, call.name)
        intent = ToolIntent(
            key=idempotency_key(state.run_id, state.step_no, call.id),
            run_id=state.run_id,
            step_no=state.step_no,
            tool_call_id=call.id,
            tool_name=call.name,
            schema_version=tool.schema_version if tool else "",
            arguments=_redacted(call.arguments),
        )
        context = ToolContext(idempotency_key=intent.key)
        # An unknown tool cannot do anything, so repeating it is harmless.
        repeatable = tool is None or tool.idempotent

        claim = await sink.claim_tool(intent)
        if claim.status == "done":
            await record_result(call, claim.content, False)
            return False
        if claim.status == "unknown":
            if not repeatable:
                assert tool is not None
                if tool.reconcile is None:
                    await ask_about_unknown(call)
                    return True
                try:
                    async with asyncio.timeout(config.tool_timeout):
                        found = await tool.reconcile(call.arguments, context)
                except Exception as exc:
                    logger.warning("Could not reconcile %s: %r", call.name, exc)
                    await retry_later("tool", "ReconcileFailed", str(exc))
                    return True
                if found is not None:
                    await record_result(call, clean_result(found), False)  # it did
                    return False
            await sink.claim_tool(intent, rerun=True)

        started = time.perf_counter()
        with tracing.tool_call(call.name, call.id) as traced:
            result = await run_tool(tools, call, context, config.tool_timeout)
            traced.outcome = result.kind
        duration_ms = round((time.perf_counter() - started) * 1000)
        if result.kind == "retry":
            await retry_later("tool", "RetryableToolError", result.content)
            return True
        if result.kind == "ambiguous" and not repeatable:
            assert tool is not None
            await sink.mark_tool_unknown(intent)
            if tool.reconcile is None:
                await ask_about_unknown(call)
            else:
                await retry_later("tool", "ToolOutcomeUnknown", result.content)
            return True
        await record_result(
            call,
            result.content,
            result.kind != "ok",
            result.error_class,
            duration_ms,
        )
        return False

    if state.status is RunStatus.RUNNING and state.step_open:
        steps.open(state.step_no, resumed=True)
    try:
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
                    # The model only hears about tools it may use.
                    offered = [
                        spec
                        for spec in tools.specs()
                        if judge(spec.name)[1].decision is not Decision.DENY
                    ]
                    request = LLMRequest(
                        model=config.model,
                        system=_system_prompt(config.system, bool(offered)),
                        max_tokens=config.max_tokens,
                        messages=[_as_sent(message) for message in state.messages],
                        tools=offered,
                    )
                    sent = request.model_dump(mode="json")
                    await emit(
                        LlmRequested(
                            run_id=run_id,
                            step_no=step_no,
                            request=sent,
                            request_hash=canonical_hash(sent),
                            provider=getattr(llm, "provider", ""),
                            agent_hash=agent_hash(config),
                            prompt_hash=canonical_hash(config.system or ""),
                        )
                    )
                # After a crash or a retry the recorded request is sent unchanged.
                try:
                    with tracing.llm_call(request.model) as traced:
                        answer = await llm.complete(request)
                        traced.responded(answer)
                except LLMError as exc:
                    if not exc.retryable:
                        await fail(type(exc).__name__, str(exc))
                        continue
                    await retry_later(
                        "llm",
                        type(exc).__name__,
                        str(exc),
                        getattr(exc, "retry_after", None),
                    )
                    break
                await emit(
                    LlmResponded(
                        run_id=run_id,
                        step_no=step_no,
                        response=answer.model_dump(mode="json"),
                    )
                )

            elif response.stop_reason == "max_tokens":
                await fail(
                    "ResponseTruncated", "The model hit the per-call token limit"
                )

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
                    tool = _find_tool(tools, call.name)
                    await emit(
                        ToolRequested(
                            run_id=run_id,
                            step_no=step_no,
                            tool_name=call.name,
                            tool_call_id=call.id,
                            arguments=_redacted(call.arguments),
                            tool_version=tool.schema_version if tool else "",
                            side_effect=tool.side_effect.value if tool else "",
                            idempotent=tool.idempotent if tool else False,
                            reconcilable=bool(tool and tool.reconcile),
                        )
                    )
                if await handle_call(call):
                    break
    except BaseException:
        steps.close("error")
        raise
    finally:
        steps.close(_step_outcome(state))

    return state


def agent_hash(config: AgentConfig) -> str:
    """Which version of the agent this is. Settings left at their default do
    not count, so a new setting does not change old versions."""
    return canonical_hash(config.model_dump(mode="json", exclude_defaults=True))


def _step_outcome(state: RunState) -> str:
    """Why work on an unfinished step stopped."""
    if state.status is not RunStatus.RUNNING:
        return state.status.value
    return "retry" if state.retry_at is not None else "interrupted"


def _find_tool(tools: ToolRegistry, name: str) -> Tool | None:
    try:
        return tools.get(name)
    except UnknownToolError:
        return None


def _system_prompt(system: str | None, has_tools: bool) -> str | None:
    if not has_tools:
        return system
    return NOTE if system is None else f"{system}\n\n{NOTE}"


def _as_sent(message: Message) -> Message:
    """Tool output goes to the model marked as data, never as it came."""
    if message.role != "tool":
        return message
    content = mark_untrusted(message.content or "")
    return message.model_copy(update={"content": content})


def _redacted(arguments: dict[str, object]) -> dict[str, object]:
    """For records people read; the tool itself gets the real values."""
    cleaned = redact_arguments(arguments)
    assert isinstance(cleaned, dict)
    return cleaned


def _arguments_are_valid(tools: ToolRegistry, call: ToolCall) -> bool:
    try:
        tools.validate(call.name, call.arguments)
    except ToolError:
        return False
    return True


async def _run_tool(
    tools: ToolRegistry, call: ToolCall, context: ToolContext, timeout: float
) -> ToolOutcome:
    """A failing tool must not crash the run."""
    try:
        async with asyncio.timeout(timeout):
            content = await tools.execute(call.name, call.arguments, context)
        return ToolOutcome("ok", clean_result(content))
    except RetryableToolError as exc:
        return ToolOutcome("retry", str(exc), type(exc).__name__)
    except ToolError as exc:
        return ToolOutcome("error", clean_result(str(exc)), type(exc).__name__)
    except TimeoutError:
        return ToolOutcome(
            "ambiguous",
            f"Tool {call.name} timed out after {timeout}s",
            "TimeoutError",
        )
    except Exception as exc:
        # A bug in a tool. Log the details, but do not leak them to the model.
        logger.exception("Tool %s crashed", call.name)
        return ToolOutcome(
            "ambiguous",
            f"Tool {call.name} failed unexpectedly",
            type(exc).__name__,
        )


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


class MemorySink:
    """Keeps events and tool claims in memory."""

    def __init__(self) -> None:
        self.events: list[EventBase] = []
        # key -> "RUNNING", "FAILED", "UNKNOWN" or "DONE"
        self.claims: dict[str, str] = {}

    async def append(self, event: EventBase, state: RunState) -> None:
        self.events.append(event)
        if isinstance(event, ToolResulted):
            key = idempotency_key(event.run_id, event.step_no, event.tool_call_id)
            self.claims[key] = "DONE"
        elif (
            isinstance(event, ApprovalDecided)
            and event.decision == "approve"
            and state.approval is not None
            and state.approval.kind == "unknown_outcome"
        ):
            # The human allows one more attempt.
            key = idempotency_key(event.run_id, event.step_no, event.tool_call_id)
            self.claims[key] = "FAILED"
        elif isinstance(event, RetryScheduled) and event.target == "tool":
            call = state.pending_calls[0]
            key = idempotency_key(event.run_id, event.step_no, call.id)
            if self.claims.get(key) == "RUNNING":
                self.claims[key] = "FAILED"  # that attempt did not happen

    async def claim_tool(self, intent: ToolIntent, rerun: bool = False) -> Claim:
        if self.claims.get(intent.key, "FAILED") != "FAILED" and not rerun:
            self.claims[intent.key] = "UNKNOWN"
            return Claim("unknown")
        self.claims[intent.key] = "RUNNING"
        return Claim("run")

    async def mark_tool_unknown(self, intent: ToolIntent) -> None:
        self.claims[intent.key] = "UNKNOWN"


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
    sink = MemorySink()
    state = start
    # No waiting in memory: a scheduled retry is attempted at once.
    while state.status is RunStatus.RUNNING:
        state = await drive(state, config, llm, tools, sink)
    return AgentResult(
        run_id=run_id,
        status=state.status,
        output=state.output,
        error_class=state.error_class,
        total_tokens=state.total_tokens,
        messages=list(state.messages),
        events=sink.events,
    )
