"""The SDK and the CLI on top of it, against a real Postgres (needs Docker)."""

import asyncio
from pathlib import Path

import psycopg
import pytest
from typer.testing import CliRunner

from examples.issue_triage.agent import triage
from replay.cli.main import app
from replay.clock import SystemClock
from replay.sdk import ConflictError, NotFoundError, ReplayClient
from replay.state_machine import RunStatus
from replay.tools.builtin import default_registry
from replay.tools.mcp import load_config, register_mcp_tools
from replay.worker.runner import Worker

MISSING = "00000000-0000-0000-0000-000000000000"


@pytest.fixture
def local_database(fresh_database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", fresh_database_url)
    monkeypatch.setenv("REPLAY_API_URL", "")


async def test_start_approve_wait_and_replay(
    local_database: None, make_worker: object
) -> None:
    # The real clock: the API judges by it whether a question has expired.
    worker: Worker = make_worker("w1", clock=SystemClock())  # type: ignore[operator]

    def sync(function, *args):  # type: ignore[no-untyped-def]
        # The SDK is synchronous; the test runs in an event loop.
        return asyncio.to_thread(function, *args)

    client = ReplayClient.local()
    try:
        agent = {"model": "payment", "allowed_tools": ["fake_payment"]}
        run_id = await sync(client.start_run, "pay", agent)
        assert [str(r.id) for r in await sync(client.list_runs)] == [run_id]

        await worker.run_once()
        run = await sync(client.wait, run_id, 5)
        assert run.status is RunStatus.WAITING_APPROVAL
        asked = await sync(client.approvals)
        assert [q["tool"] for q in asked] == ["fake_payment"]

        await sync(client.decide, run_id, "approve", "tester")
        await worker.run_once()
        assert (await sync(client.wait, run_id, 5)).status is RunStatus.SUCCEEDED

        state = await sync(client.state, run_id)
        assert state.output == "The payment is done."
        assert [(c.tool, c.status) for c in state.tool_calls] == [
            ("fake_payment", "SUCCEEDED")
        ]
        replayed = await sync(client.replay, run_id)
        assert replayed.state is not None and replayed.state.output == state.output

        with pytest.raises(ConflictError):
            await sync(client.requeue, run_id)  # it is not dead
        with pytest.raises(ConflictError):
            await sync(client.decide, run_id, "approve", "tester")
    finally:
        client.close()


def test_errors_are_typed(local_database: None) -> None:
    with ReplayClient.local() as client:
        for call in (client.get_run, client.events, client.state, client.requeue):
            with pytest.raises(NotFoundError):
                call(MISSING)
        assert client.dead_letters() == []


def test_wait_gives_up(local_database: None) -> None:
    with ReplayClient.local() as client:
        run_id = client.start_run("hi", {"model": "single_tool"})
        with pytest.raises(TimeoutError):
            client.wait(run_id, timeout=0.3)  # no worker is running


def test_cli_goes_through_the_sdk(
    local_database: None, fresh_database_url: str
) -> None:
    runner = CliRunner()
    created = runner.invoke(app, ["runs", "create", "hi"])
    assert created.exit_code == 0, created.output
    run_id = created.stdout.strip().splitlines()[-1]

    assert run_id in runner.invoke(app, ["runs", "list"]).output
    assert "status:  pending" in runner.invoke(app, ["runs", "show", run_id]).output
    assert "RunCreated" in runner.invoke(app, ["events", run_id]).output
    assert "empty" in runner.invoke(app, ["dlq", "list"]).output
    assert "Nothing is waiting" in runner.invoke(app, ["approvals", "list"]).output
    missing = runner.invoke(app, ["runs", "show", MISSING])
    assert missing.exit_code == 1 and "Run not found" in missing.output
    refused = runner.invoke(app, ["approvals", "approve", run_id])
    assert refused.exit_code == 1 and "not waiting" in refused.output

    with psycopg.connect(fresh_database_url) as conn:
        row = conn.execute("SELECT count(*) FROM runs").fetchone()
    assert row == (1,)


def test_cli_says_when_the_api_is_not_there(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_URL", "http://127.0.0.1:1")
    result = CliRunner().invoke(app, ["runs", "list"])
    assert result.exit_code == 1 and "Cannot reach the API" in result.output


async def test_example_agent_labels_issues_and_asks_before_commenting(
    local_database: None,
    make_worker: object,
    tmp_path: Path,
) -> None:
    config = load_config(Path("examples/issue_triage/mcp.yaml"))
    config.servers["issues"].env["ISSUES_LEDGER"] = str(tmp_path / "comments.log")
    tools = default_registry(tmp_path, {})
    await register_mcp_tools(tools, config)
    worker: Worker = make_worker(  # type: ignore[operator]
        "w1", clock=SystemClock(), tools=tools
    )
    asked: list[str] = []

    def approve(question: dict[str, object]) -> bool:
        asked.append(str(question["tool"]))
        return True

    with ReplayClient.local() as client:
        example = asyncio.create_task(
            asyncio.to_thread(triage, client, "issue_triage", approve, 60)
        )
        async with asyncio.timeout(90):
            while not example.done():
                if await worker.run_once() is None:
                    await asyncio.sleep(0.05)
        answers = await example

    assert answers == {
        1: "label: bug",
        2: "label: feature",
        3: "label: question",
        4: "label: needs-info",
    }
    assert asked == ["issues__add_comment"]
    assert "#4 Could you say" in (tmp_path / "comments.log").read_text("utf-8")


async def test_a_failed_run_shows_why(
    local_database: None, make_worker: object
) -> None:
    worker: Worker = make_worker("w1", clock=SystemClock())  # type: ignore[operator]
    client = ReplayClient.local()
    try:
        run_id = await asyncio.to_thread(
            client.start_run, "hi", {"model": "no_such_scenario"}
        )
        await worker.run_once()
        state = await asyncio.to_thread(client.state, run_id)
    finally:
        client.close()

    assert state.status is RunStatus.FAILED
    assert state.error_message and "no_such_scenario" in state.error_message
    shown = await asyncio.to_thread(
        CliRunner().invoke, app, ["runs", "show", run_id]
    )
    assert "why:" in shown.output and "no_such_scenario" in shown.output


def test_llm_check_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    from replay.llm.errors import LLMAuthError
    from replay.llm.types import LLMResponse

    class Fake:
        provider = "fake"

        def __init__(self, error: Exception | None) -> None:
            self.error = error

        async def complete(self, request: object) -> LLMResponse:
            if self.error:
                raise self.error
            return LLMResponse.model_validate(
                {
                    "stop_reason": "end_turn",
                    "content": "ok",
                    "usage": {"input_tokens": 3, "output_tokens": 1},
                }
            )

    monkeypatch.setenv("LLM_PROVIDER", "mock")
    runner = CliRunner()

    monkeypatch.setattr("replay.cli.main.build_client", lambda *a: Fake(None))
    good = runner.invoke(app, ["llm", "check", "m"])
    assert good.exit_code == 0 and "answer:   ok" in good.output

    monkeypatch.setattr(
        "replay.cli.main.build_client", lambda *a: Fake(LLMAuthError("bad key"))
    )
    bad = runner.invoke(app, ["llm", "check", "m"])
    assert bad.exit_code == 1 and "LLMAuthError" in bad.output

    monkeypatch.setenv("LLM_PROVIDER", "nope")
    typo = runner.invoke(app, ["llm", "check", "m"])
    assert typo.exit_code == 1 and "LLM_PROVIDER" in typo.output


async def test_the_approval_records_who_really_answered(
    local_database: None,
    make_worker: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from fastapi import FastAPI

    from replay.auth import TokenMiddleware
    from replay.routes import close_pool, router

    alice, bob = "a" * 20, "b" * 20
    monkeypatch.setenv("REPLAY_API_TOKEN", "")
    monkeypatch.setenv("REPLAY_API_TOKENS", f"alice:{alice},bob:{bob}")
    app = FastAPI()
    app.add_middleware(TokenMiddleware)
    app.include_router(router)
    worker: Worker = make_worker("w1", clock=SystemClock())  # type: ignore[operator]
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            created = await c.post(
                "/runs",
                headers={"Authorization": f"Bearer {alice}"},
                json={
                    "agent_def": {
                        "model": "payment",
                        "allowed_tools": ["fake_payment"],
                    },
                    "input": {"prompt": "pay"},
                },
            )
            run_id = created.json()["id"]
            await worker.run_once()
            listed = await c.get(f"/runs/{run_id}/approvals", headers=_auth(alice))
            asked = listed.json()
            answer = await c.post(
                f"/runs/{run_id}/approvals",
                headers=_auth(bob),
                json={
                    "tool_call_id": asked[0]["tool_call_id"],
                    "decision": "approve",
                    "decided_by": "somebody-else",
                },
            )
            events = (await c.get(f"/runs/{run_id}/events", headers=_auth(bob))).json()
    finally:
        close_pool()

    assert answer.status_code == 200
    decided = [e["payload"] for e in events if e["type"] == "ApprovalDecided"]
    assert [e["decided_by"] for e in decided] == ["bob"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
