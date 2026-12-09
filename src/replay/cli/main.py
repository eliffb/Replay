"""The `replay` command line, built on the SDK.

With REPLAY_API_URL it talks to that API; without it the same API runs inside
the command, against DATABASE_URL. `db`, `worker` and `publisher` are the
engine itself and always use the database directly.
"""

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import UUID

import httpx
import psycopg
import typer

from replay.core.fold import InvalidEventError
from replay.events import ApprovalChoice
from replay.idgen import SystemIdGen
from replay.llm.check import check_model
from replay.llm.errors import LLMError
from replay.llm.factory import build_client, http_base_url, provider_name
from replay.logging import setup_logging
from replay.migrate import MigrationError, apply_migrations
from replay.obs.setup import setup_telemetry
from replay.queue.publisher import run_publisher
from replay.replay.playback import DivergenceError, play_back
from replay.replay.recording import (
    Recording,
    RecordingError,
    read_recording,
    with_agent_file,
)
from replay.replay.to_test import write_test
from replay.sdk import ApiError, NotFoundError, ReplayClient
from replay.settings import database_url
from replay.tools.registry import SideEffect
from replay.worker.agent_loop import AgentConfig
from replay.worker.main import run_worker

app = typer.Typer(
    help="Durable, replayable AI agent runs.",
    no_args_is_help=True,
    # Plain tracebacks: the boxed ones bury the error among lines of source.
    pretty_exceptions_enable=False,
)
runs_app = typer.Typer(help="Create and inspect runs.", no_args_is_help=True)
db_app = typer.Typer(help="Database maintenance.", no_args_is_help=True)
app.add_typer(runs_app, name="runs")
app.add_typer(db_app, name="db")
dlq_app = typer.Typer(help="Runs the engine gave up on.", no_args_is_help=True)
app.add_typer(dlq_app, name="dlq")
approvals_app = typer.Typer(help="Questions waiting for you.", no_args_is_help=True)
app.add_typer(approvals_app, name="approvals")
llm_app = typer.Typer(help="The model service.", no_args_is_help=True)
app.add_typer(llm_app, name="llm")


_TOOLS = typer.Option(
    None, "--tool", help="Allow this tool (repeatable). None: harmless ones."
)


def _fail(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code=1)


@contextmanager
def _api(run_id: UUID | None = None) -> Iterator[ReplayClient]:
    """A client; what goes wrong becomes a message and exit code 1."""
    try:
        with ReplayClient.from_env() as client:
            yield client
    except NotFoundError:
        raise _fail(f"Run not found: {run_id}") from None
    except (ApiError, RecordingError) as exc:
        raise _fail(str(exc)) from None
    except InvalidEventError as exc:
        raise _fail(f"Unreadable history: {exc}") from None
    except httpx.HTTPError as exc:
        raise _fail(f"Cannot reach the API: {exc}") from None


def _short(text: str, limit: int = 400) -> str:
    """One line: a provider's error body has line breaks and indentation."""
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _time(value: str) -> str:
    return f"{datetime.fromisoformat(value):%Y-%m-%d %H:%M:%S %Z}"


@db_app.command("migrate")
def migrate() -> None:
    """Apply new SQL migrations."""
    try:
        with psycopg.connect(database_url(), autocommit=True) as conn:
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


@llm_app.command("check")
def llm_check(
    model: str = typer.Argument(help="The model name, as the provider spells it."),
) -> None:
    """Send one tiny request: does this key work with this model?

    Uses LLM_PROVIDER and its key (see .env.example). It costs a few tokens.
    """

    async def check() -> None:
        provider = provider_name()
        async with httpx.AsyncClient(base_url=http_base_url(provider)) as http:
            client = build_client(provider, http, SystemIdGen())
            result = await check_model(client, model)
        typer.echo(f"provider: {result.provider}")
        typer.echo(f"model:    {result.model}")
        typer.echo(f"answer:   {_short(result.answer, 100)}")
        typer.echo(f"time:     {result.seconds:.2f} s")
        typer.echo(f"tokens:   {result.input_tokens} in, {result.output_tokens} out")

    try:
        asyncio.run(check())
    except ValueError as exc:  # a typo in LLM_PROVIDER or REPLAY_LLM_TIMEOUT
        raise _fail(str(exc)) from None
    except LLMError as exc:
        raise _fail(f"{type(exc).__name__}: {_short(str(exc), 600)}") from None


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
    with _api() as client:
        typer.echo(client.start_run(prompt, config))


@runs_app.command("list")
def list_command(limit: int = typer.Option(20, min=1, max=500)) -> None:
    """Newest runs first."""
    with _api() as client:
        rows = client.list_runs(limit)
    for row in rows:
        created = row.created_at.strftime("%Y-%m-%d %H:%M:%S")
        typer.echo(
            f"{row.id}  {row.status.value:<16}  events={row.last_seq:<4} {created}"
        )


@runs_app.command("show")
def show(run_id: UUID) -> None:
    """Current state of one run, rebuilt from its events."""
    with _api(run_id) as client:
        run = client.get_run(run_id)
        state = client.state(run_id)
    typer.echo(f"id:      {run.id}")
    typer.echo(f"status:  {state.status.value}")
    typer.echo(f"model:   {run.agent_def.get('model')}")
    typer.echo(f"steps:   {state.step_no}")
    typer.echo(f"tokens:  {state.total_tokens}")
    typer.echo(f"output:  {state.output}")
    typer.echo(f"error:   {state.error_class}")
    if state.error_message:
        typer.echo(f"why:     {_short(state.error_message)}")
    if state.retry_at is not None:
        typer.echo(f"retry:   attempt {state.attempts + 1} at {state.retry_at}")
    for call in state.tool_calls:
        typer.echo(
            f"tool:    {call.tool:<20} {call.status:<10} attempts={call.attempt}"
        )


@app.command()
def events(run_id: UUID) -> None:
    """The event history of one run."""
    with _api(run_id) as client:
        history = client.events(run_id)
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
def dlq_list(limit: int = typer.Option(50, min=1, max=500)) -> None:
    """Dead runs and why they died."""
    with _api() as client:
        letters = client.dead_letters(limit)
    for letter in letters:
        typer.echo(
            f"{letter['run_id']}  {_time(letter['created_at'])}  "
            f"{letter['error_class']}: {letter['error_message'][:100]}"
        )
    if not letters:
        typer.echo("The dead letter queue is empty.")


@dlq_app.command("requeue")
def dlq_requeue(run_id: UUID) -> None:
    """Give a dead run another chance."""
    with _api(run_id) as client:
        client.requeue(run_id)
    typer.echo(f"Requeued {run_id}")


@approvals_app.command("list")
def approvals_list(limit: int = typer.Option(50, min=1, max=500)) -> None:
    """Open questions, oldest first."""
    with _api() as client:
        waiting = client.approvals(limit=limit)
    for question in waiting:
        typer.echo(f"{question['run_id']}  {question['kind']}")
        typer.echo(f"  {question['tool']} {json.dumps(question['arguments'])}")
        typer.echo(f"  why: {question['reason']}")
        if question["expires_at"] is not None:
            typer.echo(f"  expires: {_time(question['expires_at'])}")
    if not waiting:
        typer.echo("Nothing is waiting for approval.")


def _answer(run_id: UUID, decision: ApprovalChoice, by: str, comment: str) -> None:
    setup_telemetry("replay-cli")
    with _api(run_id) as client:
        client.decide(run_id, decision, by, comment)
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
        run_id = UUID(source)
    except (OSError, ValueError) as exc:
        raise _fail(f"Cannot read {source}: {exc}") from None
    with _api(run_id) as client:
        return client.recording(run_id)


@app.command()
def playback(source: str) -> None:
    """Replay a run on its recording: no model, no tools, same events."""
    recording = _recording(source)
    try:
        state = asyncio.run(play_back(recording))
    except (DivergenceError, RecordingError) as exc:
        raise _fail(f"Diverged: {exc}") from None
    typer.echo(f"Identical: {len(recording.events)} events")
    typer.echo(f"status:  {state.status.value}")
    typer.echo(f"output:  {state.output}")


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
        raise _fail(str(exc)) from None

    if live:
        setup_telemetry("replay-cli")
        with _api() as client:
            typer.echo(client.replay(recording, "live", config).run_id)
        return

    with _api() as client:
        result = client.replay(recording, "reexecute", config)
    assert result.diff is not None
    typer.echo(result.diff.render())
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
