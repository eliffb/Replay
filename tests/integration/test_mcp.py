"""MCP tools run through the same lifecycle as local ones (ADR-007).

The server is a real subprocess speaking over stdio.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from replay.core.fold import fold
from replay.events import EventBase, RunCreated, RunStarted, ToolDenied
from replay.llm.types import LLMRequest, LLMResponse
from replay.state_machine import RunStatus
from replay.store import tool_executions
from replay.store.runs import create_run, load_events, load_state
from replay.tools.builtin import default_registry, ledger_entries
from replay.tools.mcp import (
    McpConfig,
    McpConfigError,
    McpServerConfig,
    McpToolConfig,
    call_mcp_tool,
    load_config,
    register_mcp_tools,
)
from replay.tools.registry import (
    RetryableToolError,
    SideEffect,
    ToolContext,
    ToolError,
    ToolExecutionError,
    ToolRegistry,
    idempotency_key,
)
from replay.worker.agent_loop import AgentConfig, MemorySink, drive
from replay.worker.runner import Outcome, Worker

ROOT = Path(__file__).parents[2]
SERVER = str(ROOT / "examples" / "issues_server.py")
NOW = datetime(2026, 1, 1, tzinfo=UTC)
RUN = UUID(int=1)
CONTEXT = ToolContext(idempotency_key="key-1")
MakeWorker = Callable[..., Worker]


def _server(tmp_path: Path, **env: str) -> McpServerConfig:
    config = load_config(ROOT / "examples" / "mcp.yaml").servers["issues"]
    return config.model_copy(
        update={
            "command": ["python", SERVER],
            "env": {"ISSUES_LEDGER": str(tmp_path / "comments.log"), **env},
        }
    )


async def _tools(tmp_path: Path, **env: str) -> ToolRegistry:
    registry = default_registry(tmp_path, {})
    config = McpConfig(servers={"issues": _server(tmp_path, **env)})
    await register_mcp_tools(registry, config)
    return registry


async def test_only_configured_tools_appear_with_our_risk(tmp_path: Path) -> None:
    tools = await _tools(tmp_path)

    names = [spec.name for spec in tools.specs() if spec.name.startswith("issues")]
    assert names == ["issues__list_issues", "issues__get_issue", "issues__add_comment"]
    comment = tools.get("issues__add_comment")
    assert (comment.side_effect, comment.idempotent) == (SideEffect.WRITE, False)


async def test_calls_arguments_errors_and_the_key(tmp_path: Path) -> None:
    tools = await _tools(tmp_path)

    issue = await tools.execute("issues__get_issue", {"number": 1}, CONTEXT)
    assert issue.startswith("Login button is broken")
    with pytest.raises(ToolExecutionError, match="No issue #9"):
        await tools.execute("issues__get_issue", {"number": 9}, CONTEXT)

    await tools.execute("issues__add_comment", {"number": 1, "body": "me too"}, CONTEXT)
    # The server learns our idempotency key and could drop duplicates by it.
    assert ledger_entries(tmp_path / "comments.log") == [("key-1", "#1 me too")]


async def test_a_listed_tool_the_server_lacks_stops_startup(tmp_path: Path) -> None:
    server = _server(tmp_path).model_copy(update={"tools": {"nope": McpToolConfig()}})

    with pytest.raises(McpConfigError, match="does not offer"):
        await register_mcp_tools(ToolRegistry(), McpConfig(servers={"issues": server}))


async def test_an_unreachable_server_means_nothing_happened() -> None:
    server = McpServerConfig(command=["python", "no-such-file.py"], tools={})

    with pytest.raises(RetryableToolError):
        await call_mcp_tool(server, "add_comment", {}, CONTEXT)


async def test_a_server_dying_mid_call_is_not_called_unreachable(
    tmp_path: Path,
) -> None:
    # The comment is written, then the server is gone. "It did not happen,
    # retry" would write it twice.
    server = _server(tmp_path, ISSUES_CRASH="1")
    arguments: dict[str, object] = {"number": 1, "body": "hello"}

    with pytest.raises(Exception) as failure:
        await call_mcp_tool(server, "add_comment", arguments, CONTEXT)

    # Not a ToolError: the agent loop treats anything else as unknown.
    assert not isinstance(failure.value, ToolError)
    assert len(ledger_entries(tmp_path / "comments.log")) == 1


async def test_a_late_answer_is_unknown_not_repeated(tmp_path: Path) -> None:
    tools = await _tools(tmp_path, ISSUES_DELAY="60")
    call = {
        "id": "c1",
        "name": "issues__add_comment",
        "arguments": {"number": 1, "body": "hello"},
    }

    class LLM:
        async def complete(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse.model_validate(
                {
                    "stop_reason": "tool_use",
                    "tool_calls": [call],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }
            )

    start: list[EventBase] = [
        RunCreated(run_id="r", input={"prompt": "go"}),
        RunStarted(run_id="r"),
    ]
    config = AgentConfig(
        model="x", allowed_tools=["issues__add_comment"], tool_timeout=8
    )
    sink = MemorySink()

    state = await drive(fold(start), config, LLM(), tools, sink)

    assert state.status is RunStatus.WAITING_APPROVAL
    assert state.approval is not None
    assert state.approval.kind == "unknown_outcome"
    assert len(ledger_entries(tmp_path / "comments.log")) == 1


async def test_one_run_uses_local_and_mcp_tools(
    conn: psycopg.Connection, make_worker: MakeWorker, tmp_path: Path
) -> None:
    allowed = ["issues__get_issue", "echo", "issues__add_comment"]
    definition: dict[str, object] = {"model": "issues", "allowed_tools": allowed}
    create_run(conn, RUN, definition, {"prompt": "triage"}, NOW)
    worker = make_worker(tools=await _tools(tmp_path))

    assert await worker.work_on(RUN) is Outcome.WORKED

    assert load_state(conn, RUN).status is RunStatus.SUCCEEDED
    assert tool_executions.statuses(conn, RUN) == [
        ("issues__get_issue", "SUCCEEDED", 1),
        ("echo", "SUCCEEDED", 1),
        ("issues__add_comment", "SUCCEEDED", 1),
    ]
    [(key, _)] = ledger_entries(tmp_path / "comments.log")
    assert key == idempotency_key(str(RUN), 3, "call_3_1")


async def test_mcp_tools_need_the_same_permission(
    conn: psycopg.Connection, make_worker: MakeWorker, tmp_path: Path
) -> None:
    allowed = ["issues__get_issue", "echo"]
    definition: dict[str, object] = {"model": "issues", "allowed_tools": allowed}
    create_run(conn, RUN, definition, {"prompt": "triage"}, NOW)
    worker = make_worker(tools=await _tools(tmp_path))

    await worker.work_on(RUN)

    [denied] = [e for e in load_events(conn, RUN) if isinstance(e, ToolDenied)]
    assert denied.tool_name == "issues__add_comment"
    assert "allow-list" in denied.reason
    assert ledger_entries(tmp_path / "comments.log") == []
