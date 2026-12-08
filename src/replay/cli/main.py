"""The `replay` command line. Reads the database directly (SDK: week 11)."""

import asyncio
import json
from pathlib import Path
from uuid import UUID

import httpx
import psycopg
import typer

from replay.clock import SystemClock
from replay.core.fold import InvalidEventError
from replay.events import ApprovalChoice
from replay.idgen import SystemIdGen
from replay.llm.client import LLMClient
from replay.llm.gemini import GeminiClient
from replay.llm.mock import MockClient
from replay.logging import setup_logging
from replay.migrate import MigrationError, apply_migrations
from replay.obs.setup import setup_telemetry
from replay.queue.publisher import run_publisher
from replay.replay.diff import compare
from replay.replay.playback import DivergenceError, play_back
from replay.replay.recording import (
    Recording,
    RecordingError,
    load_recording,
    read_recording,
    with_agent_file,
)
from replay.replay.reexecute import Reexecution, reexecute
from replay.replay.to_test import write_test
from replay.settings import database_url, env
from replay.store import approvals, dead_letters, tool_executions
from replay.store.events import RunNotFoundError
from replay.store.runs import (
    ApprovalError,
    NotDeadError,
    create_run,
    decide_approval,
    get_run,
    list_runs,
    load_events,
    load_state,
    requeue,
)
from replay.tools.builtin import default_registry
from replay.tools.mcp import load_config, register_mcp_tools
from replay.tools.registry import SideEffect
from replay.worker.agent_loop import AgentConfig
from replay.worker.main import run_worker

app = typer.Typer(help="Durable, replayable AI agent runs.", no_args_is_help=True)
runs_app = typer.Typer(help="Create and inspect runs.", no_args_is_help=True)
db_app = typer.Typer(help="Database maintenance.", no_args_is_help=True)
app.add_typer(runs_app, name="runs")
app.add_typer(db_app, name="db")
dlq_app = typer.Typer(help="Runs the engine gave up on.", no_args_is_help=True)
app.add_typer(dlq_app, name="dlq")
approvals_app = typer.Typer(help="Questions waiting for you.", no_args_is_help=True)
app.add_typer(approvals_app, name="approvals")


_TOOLS = typer.Option(
    None, "--tool", help="Allow this tool (repeatable). None: harmless ones."
)


def _connect() -> psycopg.Connection:
    return psycopg.connect(database_url(), autocommit=True)


def _not_found(run_id: UUID) -> typer.Exit:
    typer.echo(f"Run not found: {run_id}", err=True)
    return typer.Exit(code=1)


@db_app.command("migrate")
def migrate() -> None:
    """Apply new SQL migrations."""
    try:
        with _connect() as conn:
            names = apply_migrations(conn)
    except MigrationError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Applied: {', '.join(names) or 'nothing to do'}")


@app.command()
def worker(
    once: bool = typer.Option(False, "--once", help="Exit when there is no work."),
    concurrency: int | None = typer.Option(
        None, help="Runs at once. Default: REPLAY_CONCURRENCY or 8."
    ),
) -> None:
    """Execute runs from the Redis queue (--once: from Postgres, then exit)."""
    setup_logging()
    asyncio.run(run_worker(once=once, concurrency=concurrency))


@app.command()
def publisher(
    once: bool = typer.Option(False, "--once", help="Publish the backlog and exit."),
) -> None:
    """Copy queued messages from the outbox to Redis; re-announce orphan runs."""
    setup_logging()
    run_publisher(once=once)


_AGENT_FILE = typer.Option(
    None, "--agent-file", help="YAML with model, system, allowed_tools..."
)


@runs_app.command("create")
def create(
    prompt: str,
    model: str = typer.Option("single_tool", help="Model or mock scenario name."),
    max_steps: int = typer.Option(10, min=1),
    tool: list[str] | None = _TOOLS,
    no_approval: bool = typer.Option(
        False, "--no-approval", help="Do not ask before destructive tools."
    ),
    on_reject: str = typer.Option("skip", help="skip or fail"),
    agent_file: Path | None = _AGENT_FILE,
) -> None:
    """Queue a new run."""
    run_id = SystemIdGen().new_id()
    try:
        config = AgentConfig.model_validate(
            {
                "model": model,
                "max_steps": max_steps,
                "allowed_tools": tool or None,
                "approval_risks": [] if no_approval else [SideEffect.DESTRUCTIVE],
                "on_reject": on_reject,
            }
        )
        if agent_file:  # its settings win over the options
            config = with_agent_file(config.model_dump(mode="json"), agent_file)
    except (ValueError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    setup_telemetry("replay-cli")
    with _connect() as conn:
        create_run(
            conn,
            run_id,
            config.model_dump(mode="json"),
            {"prompt": prompt},
            SystemClock().now(),
        )
    typer.echo(run_id)


@runs_app.command("list")
def list_command(limit: int = typer.Option(20, min=1)) -> None:
    """Newest runs first."""
    with _connect() as conn:
        rows = list_runs(conn, limit)
    for row in rows:
        created = row.created_at.strftime("%Y-%m-%d %H:%M:%S")
        typer.echo(f"{row.id}  {row.status:<16}  events={row.last_seq:<4} {created}")


@runs_app.command("show")
def show(run_id: UUID) -> None:
    """Current state of one run, rebuilt from its events."""
    try:
        with _connect() as conn:
            row = get_run(conn, run_id)
            state = load_state(conn, run_id)
            tool_calls = tool_executions.statuses(conn, run_id)
    except RunNotFoundError:
        raise _not_found(run_id) from None
    except InvalidEventError as exc:
        typer.echo(f"Unreadable history: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"id:      {row.id}")
    typer.echo(f"status:  {state.status.value}")
    typer.echo(f"model:   {row.agent_def.get('model')}")
    typer.echo(f"steps:   {state.step_no}")
    typer.echo(f"tokens:  {state.total_tokens}")
    typer.echo(f"output:  {state.output}")
    typer.echo(f"error:   {state.error_class}")
    if state.retry_at is not None:
        typer.echo(f"retry:   attempt {state.attempts + 1} at {state.retry_at}")
    for tool, status, attempt in tool_calls:
        typer.echo(f"tool:    {tool:<20} {status:<10} attempts={attempt}")


@app.command()
def events(run_id: UUID) -> None:
    """The event history of one run."""
    try:
        with _connect() as conn:
            get_run(conn, run_id)
            history = load_events(conn, run_id)
    except RunNotFoundError:
        raise _not_found(run_id) from None
    except InvalidEventError as exc:
        typer.echo(f"Unreadable history: {exc}", err=True)
        raise typer.Exit(code=1) from None
    for seq, event in enumerate(history, start=1):
        details = event.model_dump(
            mode="json",
            exclude={"event_type", "run_id", "schema_version", "request"},
        )
        typer.echo(
            f"{seq:>3}  {event.event_type:<14} "
            f"{json.dumps(details, ensure_ascii=False)}"
        )


@dlq_app.command("list")
def dlq_list(limit: int = typer.Option(50, min=1)) -> None:
    """Dead runs and why they died."""
    with _connect() as conn:
        letters = dead_letters.open_letters(conn, limit)
    for letter in letters:
        died = letter.created_at.strftime("%Y-%m-%d %H:%M:%S")
        typer.echo(
            f"{letter.run_id}  {died}  {letter.error_class}: "
            f"{letter.error_message[:100]}"
        )
    if not letters:
        typer.echo("The dead letter queue is empty.")


@dlq_app.command("requeue")
def dlq_requeue(run_id: UUID) -> None:
    """Give a dead run another chance."""
    try:
        with _connect() as conn:
            requeue(conn, run_id, SystemClock().now())
    except RunNotFoundError:
        raise _not_found(run_id) from None
    except NotDeadError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Requeued {run_id}")


@approvals_app.command("list")
def approvals_list(limit: int = typer.Option(50, min=1)) -> None:
    """Open questions, oldest first."""
    with _connect() as conn:
        waiting = approvals.pending(conn, limit=limit)
    for question in waiting:
        typer.echo(f"{question.run_id}  {question.kind}")
        typer.echo(f"  {question.tool} {json.dumps(question.arguments)}")
        typer.echo(f"  why: {question.reason}")
        if question.expires_at is not None:
            typer.echo(f"  expires: {question.expires_at:%Y-%m-%d %H:%M:%S %Z}")
    if not waiting:
        typer.echo("Nothing is waiting for approval.")


def _answer(run_id: UUID, decision: ApprovalChoice, by: str, comment: str) -> None:
    setup_telemetry("replay-cli")
    try:
        with _connect() as conn:
            waiting = approvals.pending(conn, run_id)
            if not waiting:
                raise ApprovalError(f"Run {run_id} is not waiting for approval")
            decide_approval(
                conn,
                run_id,
                waiting[0].tool_call_id,
                decision,
                by,
                SystemClock().now(),
                comment,
            )
    except RunNotFoundError:
        raise _not_found(run_id) from None
    except ApprovalError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"{decision}: {run_id}")


_BY = typer.Option("cli", "--by", help="Who is answering.")
_COMMENT = typer.Option("", "--comment")


@approvals_app.command("approve")
def approve(run_id: UUID, by: str = _BY, comment: str = _COMMENT) -> None:
    """Let the tool run."""
    _answer(run_id, "approve", by, comment)


@approvals_app.command("reject")
def reject(run_id: UUID, by: str = _BY, comment: str = _COMMENT) -> None:
    """Do not let the tool run."""
    _answer(run_id, "reject", by, comment)


@approvals_app.command("done")
def mark_done(run_id: UUID, by: str = _BY, comment: str = _COMMENT) -> None:
    """An unknown outcome turned out to have happened."""
    _answer(run_id, "mark_done", by, comment)


def _recording(source: str) -> Recording:
    """A run id, or the path of a recording file (no database needed)."""
    try:
        if source.endswith(".json"):
            return read_recording(Path(source))
        with _connect() as conn:
            return load_recording(conn, UUID(source))
    except RunNotFoundError:
        raise _not_found(UUID(source)) from None
    except (OSError, ValueError, InvalidEventError, RecordingError) as exc:
        typer.echo(f"Cannot read {source}: {exc}", err=True)
        raise typer.Exit(code=1) from None


@app.command()
def playback(source: str) -> None:
    """Replay a run on its recording: no model, no tools, same events."""
    recording = _recording(source)
    try:
        state = asyncio.run(play_back(recording))
    except (DivergenceError, RecordingError) as exc:
        typer.echo(f"Diverged: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Identical: {len(recording.events)} events")
    typer.echo(f"status:  {state.status.value}")
    typer.echo(f"output:  {state.output}")


async def _reexecute(recording: Recording, config: AgentConfig) -> Reexecution:
    # The same provider and tool declarations a worker would use.
    tools = default_registry(Path(env("REPLAY_SANDBOX", ".sandbox")), {})
    if mcp_config := env("REPLAY_MCP_CONFIG", ""):
        await register_mcp_tools(tools, load_config(Path(mcp_config)))
    gemini = env("LLM_PROVIDER", "mock") == "gemini"
    base_url = "" if gemini else env("LLM_BASE_URL", "http://localhost:8001")
    async with httpx.AsyncClient(base_url=base_url) as http:
        llm: LLMClient = (
            GeminiClient(env("GEMINI_API_KEY", ""), http, SystemIdGen())
            if gemini
            else MockClient(http)
        )
        return await reexecute(recording, llm, config, tools)


@app.command()
def rerun(
    run_id: str,
    model: str | None = typer.Option(None),
    system: str | None = typer.Option(None, help="New system prompt."),
    agent_file: Path | None = _AGENT_FILE,
    live: bool = typer.Option(
        False, "--live", help="Queue a real new run instead: tools do run."
    ),
) -> None:
    """Run the same input with a new version and show what changes.

    Without --live nothing is executed: tool results come from the recording.
    """
    recording = _recording(run_id)
    changes: dict[str, object] = {
        key: value
        for key, value in (("model", model), ("system", system))
        if value is not None
    }
    try:
        definition = {**recording.agent_def, **changes}
        config = (
            with_agent_file(definition, agent_file)
            if agent_file
            else AgentConfig.model_validate(definition)
        )
    except (ValueError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None

    if live:
        # Anything that writes waits for a person, whatever the original said.
        risks = {*config.approval_risks, SideEffect.WRITE, SideEffect.DESTRUCTIVE}
        config = config.model_copy(update={"approval_risks": sorted(risks)})
        new_id = SystemIdGen().new_id()
        setup_telemetry("replay-cli")
        with _connect() as conn:
            create_run(
                conn,
                new_id,
                config.model_dump(mode="json"),
                recording.created.input,
                SystemClock().now(),
            )
        typer.echo(new_id)
        return

    try:
        result = asyncio.run(_reexecute(recording, config))
    except RecordingError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    typer.echo(compare(recording.events, result.events).render())
    if result.stopped:
        typer.echo(f"Stopped: {result.stopped}")


_OUT = typer.Option(Path("tests/regression"), help="Directory.")


@app.command("to-test")
def to_test(
    run_id: str,
    out: Path = _OUT,
    agent_file: Path | None = _AGENT_FILE,
) -> None:
    """Make a pytest regression test from a run."""
    recording = _recording(run_id)
    try:
        test, fixture = write_test(recording, out, agent_file)
    except (RecordingError, InvalidEventError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"{test}\n{fixture}")
    typer.echo("The fixture holds the run's prompts and results: read it first.")


if __name__ == "__main__":
    app()
