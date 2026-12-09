import pytest

from replay.core.fold import InvalidEventError, fold
from replay.events import (
    EventBase,
    RunCreated,
    RunStarted,
    RunSucceeded,
    StepCompleted,
    StepStarted,
    parse_event,
)

CREATED = RunCreated(run_id="r", input={"prompt": "hi"})
STARTED = RunStarted(run_id="r")


@pytest.mark.parametrize(
    "events",
    [
        [STARTED],
        [CREATED, CREATED],
        [CREATED, StepStarted(run_id="r", step_no=1)],
        [CREATED, STARTED, StepStarted(run_id="r", step_no=2)],
        [CREATED, STARTED, StepStarted(run_id="other", step_no=1)],
        [
            CREATED,
            STARTED,
            StepStarted(run_id="r", step_no=1),
            StepCompleted(run_id="r", step_no=1),
        ],
        [
            CREATED,
            STARTED,
            RunSucceeded(run_id="r", output="x"),
            StepStarted(run_id="r", step_no=1),
        ],
    ],
    ids=[
        "not-created",
        "created-twice",
        "not-started",
        "skipped-step",
        "wrong-run",
        "completed-without-answer",
        "after-the-end",
    ],
)
def test_impossible_histories_are_rejected(events: list[EventBase]) -> None:
    with pytest.raises(InvalidEventError):
        fold(events)


def test_stored_payload_parses_back_to_the_same_event() -> None:
    event = StepStarted(run_id="r", step_no=1)

    assert parse_event(event.model_dump(mode="json")) == event


def test_error_message_follows_failure_and_requeue() -> None:
    from replay.events import RunDead, RunFailed, RunRequeued

    base = [CREATED, STARTED]
    failed = fold([*base, RunFailed(run_id="r", error_class="E", error_message="boom")])
    dead = fold([*base, RunDead(run_id="r", error_class="E", error_message="gave up")])
    requeued = fold(
        [
            *base,
            RunDead(run_id="r", error_class="E", error_message="gave up"),
            RunRequeued(run_id="r"),
        ]
    )

    assert failed.error_message == "boom"
    assert dead.error_message == "gave up"
    assert requeued.error_message is None
