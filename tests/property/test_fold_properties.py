"""Property-based tests: hypothesis invents many valid histories."""

from hypothesis import given
from hypothesis import strategies as st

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
from replay.llm.types import LLMRequest, Message
from replay.state_machine import RunStatus

RUN = "run-1"


@st.composite
def histories(draw: st.DrawFn) -> list[EventBase]:
    """A valid history: successful, failed, or cut off anywhere."""
    prompt = draw(st.text(max_size=20))
    events: list[EventBase] = [
        RunCreated(run_id=RUN, input={"prompt": prompt}),
        RunStarted(run_id=RUN),
    ]
    request = LLMRequest(
        model="m", messages=[Message(role="user", content=prompt)]
    ).model_dump(mode="json")
    steps = draw(st.integers(min_value=0, max_value=4))
    answers_at_end = draw(st.booleans())

    for step in range(1, steps + 1):
        final = step == steps and answers_at_end
        calls = [
            {"id": f"c{step}-{n}", "name": "echo", "arguments": {}}
            for n in range(0 if final else draw(st.integers(1, 3)))
        ]
        usage = {
            "input_tokens": draw(st.integers(0, 1000)),
            "output_tokens": draw(st.integers(0, 1000)),
        }
        events += [
            StepStarted(run_id=RUN, step_no=step),
            LlmRequested(run_id=RUN, step_no=step, request=request),
            LlmResponded(
                run_id=RUN,
                step_no=step,
                response={
                    "stop_reason": "end_turn" if final else "tool_use",
                    "content": "done" if final else None,
                    "tool_calls": calls,
                    "usage": usage,
                },
            ),
        ]
        for call in calls:
            call_id = str(call["id"])
            events += [
                ToolRequested(
                    run_id=RUN,
                    step_no=step,
                    tool_name="echo",
                    tool_call_id=call_id,
                    arguments={},
                ),
                ToolResulted(
                    run_id=RUN,
                    step_no=step,
                    tool_call_id=call_id,
                    result={"content": draw(st.text(max_size=10))},
                    is_error=draw(st.booleans()),
                ),
            ]
        events.append(StepCompleted(run_id=RUN, step_no=step))
        if final:
            events.append(RunSucceeded(run_id=RUN, output="done"))

    # Sometimes the history stops early, sometimes it ends with a failure.
    events = events[: draw(st.integers(min_value=2, max_value=len(events)))]
    if not isinstance(events[-1], RunSucceeded) and draw(st.booleans()):
        events.append(RunFailed(run_id=RUN, error_class="X", error_message="x"))
    return events


@given(histories(), st.data())
def test_folding_in_two_parts_equals_folding_at_once(
    events: list[EventBase], data: st.DataObject
) -> None:
    k = data.draw(st.integers(min_value=1, max_value=len(events)))

    assert fold(events[k:], initial=fold(events[:k])) == fold(events)


@given(histories(), st.data())
def test_snapshot_survives_json(
    events: list[EventBase], data: st.DataObject
) -> None:
    k = data.draw(st.integers(min_value=1, max_value=len(events)))
    stored = fold(events[:k]).model_dump_json()
    snapshot = RunState.model_validate_json(stored)

    assert fold(events[k:], initial=snapshot) == fold(events)


@given(histories())
def test_state_is_always_consistent(events: list[EventBase]) -> None:
    state = None
    for event in events:
        before = None if state is None else state.model_dump()
        new_state = apply(state, event)
        # apply is pure: the previous state is untouched.
        if state is not None:
            assert state.model_dump() == before
        state = new_state

        results = [m.tool_call_id for m in state.messages if m.role == "tool"]
        asked = [c.id for m in state.messages for c in m.tool_calls]
        assert results == asked[: len(results)]
        assert set(state.resolved_calls) <= set(state.requested_calls)
        if state.status is RunStatus.SUCCEEDED:
            assert not state.step_open
