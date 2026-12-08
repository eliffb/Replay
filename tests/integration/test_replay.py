"""Week 9: playback (I4), re-execution, diff and generated regression tests."""

import asyncio
import json
import socket
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from typer.testing import CliRunner

from replay.cli.main import app
from replay.clock import FakeClock
from replay.core.fold import InvalidEventError
from replay.events import AnyEvent, LlmRequested, ToolResulted
from replay.hashing import canonical_hash
from replay.llm.client import LLMClient
from replay.llm.errors import LLMBadRequestError, LLMServerError
from replay.llm.mock import MockClient
from replay.llm.types import LLMRequest, LLMResponse, ToolCall, Usage
from replay.replay.diff import compare
from replay.replay.playback import DivergenceError, play_back
from replay.replay.recording import (
    Expect,
    Recording,
    RecordingError,
    load_recording,
    read_recording,
    write_recording,
)
from replay.replay.reexecute import Reexecution, reexecute
from replay.replay.scorers import llm_judge, score
from replay.replay.to_test import write_test
from replay.store import approvals
from replay.store.runs import create_run, decide_approval, expire_approvals, load_state
from replay.tools.builtin import default_registry
from replay.tools.registry import (
    RetryableToolError,
    SideEffect,
    Tool,
    ToolArguments,
    ToolContext,
    ToolRegistry,
)
from replay.worker.runner import Worker

NOW = datetime(2026, 1, 1, tzinfo=UTC)
RUN = UUID(int=1)
ROOT = Path(__file__).parents[2]
MakeWorker = Callable[..., Worker]
USAGE = Usage(input_tokens=10, output_tokens=5)


class Scripted:
    """Answers in order; an exception in the list is raised."""

    provider = "scripted"

    def __init__(self, *answers: LLMResponse | Exception) -> None:
        self.answers = list(answers)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def calls(name: str, **arguments: object) -> LLMResponse:
    call = ToolCall(id="c1", name=name, arguments=arguments)
    return LLMResponse(stop_reason="tool_use", tool_calls=[call], usage=USAGE)


def says(text: str) -> LLMResponse:
    return LLMResponse(stop_reason="end_turn", content=text, usage=USAGE)


def a_tool(
    name: str,
    outcomes: list[str | Exception],
    *,
    idempotent: bool = False,
) -> ToolRegistry:
    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    registry = ToolRegistry()
    registry.register(
        Tool(
            name=name,
            description="a test tool",
            parameters={"type": "object"},
            handler=handler,
            side_effect=SideEffect.WRITE,
            idempotent=idempotent,
            reconcile=None,
        )
    )
    return registry


def create(conn: psycopg.Connection, model: str, **agent: object) -> None:
    definition: dict[str, object] = {"model": model, **agent}
    create_run(conn, RUN, definition, {"prompt": "do it"}, NOW)


async def finish(
    conn: psycopg.Connection,
    make_worker: MakeWorker,
    answer: str | None = None,
    llm: LLMClient | None = None,
    tools: ToolRegistry | None = None,
) -> Recording:
    """Drive the run to its end, waiting out retries and answering questions."""
    clock = FakeClock(NOW)
    worker = make_worker("w", clock, llm, tools)
    for _ in range(20):
        await worker.work_on(RUN)
        state = load_state(conn, RUN)
        if state.status.value == "waiting_approval":
            question = approvals.pending(conn)[0]
            if answer is None:
                clock.advance(timedelta(days=2))
                expire_approvals(conn, clock.now())
            else:
                decide_approval(
                    conn,
                    RUN,
                    question.tool_call_id,
                    answer,  # type: ignore[arg-type]
                    "elif",
                    clock.now(),
                )
        elif state.status.value == "running":
            clock.advance(timedelta(hours=1))
        else:
            break
    return load_recording(conn, RUN)


def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("network used during playback")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


async def plays_back(
    recording: Recording, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    with monkeypatch.context() as patch:
        offline(patch)
        state = await play_back(recording)
    assert state.status.value == status
    assert state.run_id == recording.run_id


# --- Playback ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "agent", "answer", "status"),
    [
        ("single_tool", {}, None, "succeeded"),
        ("tool_error", {"allowed_tools": ["fake_http_get"]}, None, "succeeded"),
        ("max_steps", {"max_steps": 3}, None, "failed"),
        ("payment", {"allowed_tools": ["fake_payment"]}, "approve", "succeeded"),
        ("payment", {"allowed_tools": ["fake_payment"]}, "reject", "succeeded"),
        ("payment", {"allowed_tools": ["fake_payment"]}, None, "succeeded"),
        ("payment", {}, None, "succeeded"),  # refused by the policy
        (
            "payment",
            {"allowed_tools": ["fake_payment"], "on_reject": "fail"},
            "reject",
            "failed",
        ),
    ],
)
async def test_i4_playback_is_identical_without_network(
    conn: psycopg.Connection,
    make_worker: MakeWorker,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    agent: dict[str, object],
    answer: str | None,
    status: str,
) -> None:
    create(conn, model, **agent)
    recording = await finish(conn, make_worker, answer)

    await plays_back(recording, monkeypatch, status)


@pytest.mark.parametrize(
    ("answers", "status"),
    [
        ([LLMServerError("500"), LLMServerError("502"), says("ok")], "succeeded"),
        ([LLMServerError("500")] * 3, "dead"),
        ([LLMBadRequestError("400")], "failed"),
    ],
)
async def test_model_failures_play_back(
    conn: psycopg.Connection,
    make_worker: MakeWorker,
    monkeypatch: pytest.MonkeyPatch,
    answers: list[LLMResponse | Exception],
    status: str,
) -> None:
    create(conn, "m", max_attempts=3)
    recording = await finish(conn, make_worker, llm=Scripted(*answers))

    await plays_back(recording, monkeypatch, status)


@pytest.mark.parametrize(
    ("outcomes", "idempotent", "answer", "status"),
    [
        ([RetryableToolError("busy"), "done"], False, None, "succeeded"),
        ([RetryableToolError("busy")] * 3, False, None, "dead"),
        ([TimeoutError(), "done"], False, "approve", "succeeded"),
        ([TimeoutError()], False, "mark_done", "succeeded"),
        ([TimeoutError()], True, None, "succeeded"),
        ([RuntimeError("bug")], False, "reject", "succeeded"),
    ],
)
async def test_tool_failures_play_back(
    conn: psycopg.Connection,
    make_worker: MakeWorker,
    monkeypatch: pytest.MonkeyPatch,
    outcomes: list[str | Exception],
    idempotent: bool,
    answer: str | None,
    status: str,
) -> None:
    create(conn, "m", allowed_tools=["act"], approval_risks=[], max_attempts=3)
    recording = await finish(
        conn,
        make_worker,
        answer,
        Scripted(calls("act"), says("ok")),
        a_tool("act", outcomes, idempotent=idempotent),
    )

    await plays_back(recording, monkeypatch, status)


async def test_an_unfinished_run_plays_back_as_far_as_it_got(
    conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    create(conn, "payment", allowed_tools=["fake_payment"])
    await make_worker().work_on(RUN)
    recording = load_recording(conn, RUN)

    assert (await play_back(recording)).status.value == "waiting_approval"
    # Cut anywhere: what is there still replays.
    for length in range(1, len(recording.events)):
        part = recording.model_copy(update={"events": recording.events[:length]})
        await play_back(part)


def changed(recording: Recording, kind: type, **update: object) -> Recording:
    events: list[AnyEvent] = list(recording.events)
    index = next(i for i, e in enumerate(events) if isinstance(e, kind))
    events[index] = events[index].model_copy(update=update)
    return recording.model_copy(update={"events": events})


async def test_playback_is_strict(
    conn: psycopg.Connection, make_worker: MakeWorker
) -> None:
    create(conn, "single_tool")
    recording = await finish(conn, make_worker)

    for broken in (
        # Another result: the next request is not the recorded one.
        changed(recording, ToolResulted, result={"content": "something else"}),
        # Another agent than the one that made the recording.
        recording.model_copy(
            update={"agent_def": {**recording.agent_def, "system": "new"}}
        ),
        # An event is missing.
        recording.model_copy(
            update={"events": recording.events[:3] + recording.events[4:]}
        ),
    ):
        with pytest.raises((DivergenceError, InvalidEventError)):
            await play_back(broken)

    old = changed(recording, LlmRequested, request_hash="")
    with pytest.raises(RecordingError):
        await play_back(old)


def test_key_order_does_not_change_the_hash() -> None:
    first = {"a": 1, "b": {"c": [1, 2], "d": "ç"}}
    second = {"b": {"d": "ç", "c": [1, 2]}, "a": 1}

    assert canonical_hash(first) == canonical_hash(second)
    assert canonical_hash(first) != canonical_hash({**first, "a": 2})


# --- Re-execution and diff ---------------------------------------------------


async def test_the_same_version_behaves_the_same(
    conn: psycopg.Connection, make_worker: MakeWorker, mock_llm: MockClient
) -> None:
    create(conn, "triage", system="Read it.", allowed_tools=["echo"])
    recording = await finish(conn, make_worker)

    run = await reexecute(recording, mock_llm)

    assert run.stopped is None
    assert compare(recording.events, run.events).diverged_at is None


async def test_a_new_prompt_shows_where_behaviour_changes(
    conn: psycopg.Connection, make_worker: MakeWorker, mock_llm: MockClient
) -> None:
    create(conn, "triage", system="Read it.", allowed_tools=["echo"])
    recording = await finish(conn, make_worker)
    careless = recording.config().model_copy(
        update={"system": "Answer without reading."}
    )

    difference = compare(
        recording.events, (await reexecute(recording, mock_llm, careless)).events
    )

    assert difference.diverged_at == 0
    assert set(difference.changed_inputs) == {"prompt", "agent"}
    assert "- call echo" in difference.render()
    assert "+ answer label: question" in difference.render()


async def test_reexecution_runs_no_tool(
    conn: psycopg.Connection,
    make_worker: MakeWorker,
    mock_llm: MockClient,
    tmp_path: Path,
) -> None:
    create(conn, "payment", allowed_tools=["fake_payment"])
    recording = await finish(conn, make_worker, "approve")
    elsewhere = tmp_path / "again"
    tools = default_registry(elsewhere, {})

    same = await reexecute(recording, mock_llm, tools=tools)
    more = await reexecute(
        recording, Scripted(calls("fake_payment", amount="999")), tools=tools
    )

    assert same.state.status.value == "succeeded"
    assert more.stopped is not None and "never recorded" in more.stopped
    assert not list(elsewhere.rglob("*.log"))  # no payment was made


async def test_a_rejection_then_is_a_rejection_again(
    conn: psycopg.Connection, make_worker: MakeWorker, mock_llm: MockClient
) -> None:
    create(conn, "payment", allowed_tools=["fake_payment"])
    recording = await finish(conn, make_worker, "reject")

    run = await reexecute(recording, mock_llm)

    assert compare(recording.events, run.events).diverged_at is None


# --- Scorers -----------------------------------------------------------------


async def test_scores(
    conn: psycopg.Connection, make_worker: MakeWorker, mock_llm: MockClient
) -> None:
    create(conn, "single_tool")
    recording = await finish(conn, make_worker)
    run: Reexecution = await reexecute(recording, mock_llm)

    good = Expect(output_regex="hello", tools=["echo"])
    bad = Expect(output="bye", output_schema={"type": "object"}, tools=[])

    assert all(s.passed for s in score(run, good))
    assert [s.name for s in score(run, bad) if not s.passed] == [
        "exact",
        "json_schema",
        "tools",
    ]


@pytest.mark.parametrize(
    ("verdict", "passed"),
    [("PASS", True), ("pass\n", True), ("FAIL", False), ("PASS, probably", False)],
)
async def test_the_judge_passes_only_a_clear_pass(verdict: str, passed: bool) -> None:
    result = await llm_judge(Scripted(says(verdict)), "judge", "is polite", "hi")

    assert result.passed is passed


# --- Recordings as files and tests -------------------------------------------


async def test_a_fixture_holds_no_recognisable_secret(
    conn: psycopg.Connection, make_worker: MakeWorker, tmp_path: Path
) -> None:
    key = "sk-" + "a1B2" * 6
    create(conn, "m", system=f"Use {key}.", allowed_tools=["act"], approval_risks=[])
    recording = await finish(
        conn,
        make_worker,
        llm=Scripted(calls("act", password="hunter2", note=key), says(key)),
        tools=a_tool("act", ["done"]),
    )

    _, fixture = write_test(recording, tmp_path)

    written = fixture.read_text(encoding="utf-8")
    assert "hunter2" not in written and key not in written
    assert '"max_tokens"' in written  # not mistaken for a secret
    await play_back(read_recording(fixture))


def run_pytest(directory: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(directory),
            "-c",
            str(ROOT / "pyproject.toml"),
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )


async def test_the_generated_test_catches_a_regression(
    conn: psycopg.Connection, make_worker: MakeWorker, tmp_path: Path
) -> None:
    agent = tmp_path / "agent.yaml"
    agent.write_text("model: triage\nsystem: Read it.\nallowed_tools: [echo]\n")
    create(conn, "triage", system="Read it.", allowed_tools=["echo"])
    recording = await finish(conn, make_worker)

    write_test(recording, tmp_path / "cases", agent)
    before = await asyncio.to_thread(run_pytest, tmp_path / "cases")
    agent.write_text(
        "model: triage\nsystem: Answer without reading.\nallowed_tools: [echo]\n"
    )
    after = await asyncio.to_thread(run_pytest, tmp_path / "cases")

    assert before.returncode == 0, before.stdout
    assert "2 passed" in before.stdout
    assert after.returncode == 1, after.stdout
    assert "1 failed, 1 passed" in after.stdout  # the history still replays
    assert "call echo" in after.stdout


async def test_the_commands(
    conn: psycopg.Connection,
    make_worker: MakeWorker,
    fresh_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DATABASE_URL", fresh_database_url)
    create(conn, "single_tool", approval_risks=[])
    recording = await finish(conn, make_worker)
    saved = tmp_path / "run.json"
    write_recording(saved, recording)
    runner = CliRunner()

    async def invoke(*args: str) -> str:
        result = await asyncio.to_thread(runner.invoke, app, list(args))
        assert result.exit_code == 0, result.output
        return result.output

    assert "Identical" in await invoke("playback", str(RUN))
    assert "Identical" in await invoke("playback", str(saved))
    out = tmp_path / "cases"
    assert "case_00000000" in await invoke("to-test", str(RUN), "--out", str(out))
    new_id = (await invoke("rerun", str(RUN), "--live")).strip()

    row = conn.execute(
        "SELECT status, agent_def FROM runs WHERE id = %s", (new_id,)
    ).fetchone()
    assert row is not None and row[0] == "pending"
    # A live re-run asks before anything that writes.
    assert row[1]["approval_risks"] == ["destructive", "write"]
    assert json.loads(saved.read_text(encoding="utf-8"))["version"] == 1
