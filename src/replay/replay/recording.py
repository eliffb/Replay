"""A recording is a run's definition and its events: nothing extra is stored.

It can be read from the database or from a file, so a replay needs neither.
"""

from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import psycopg
import yaml
from pydantic import BaseModel, ConfigDict

from replay.events import AnyEvent, LlmRequested, RunCreated, parse_event
from replay.hashing import canonical_hash
from replay.store.runs import get_run, load_events
from replay.tools.redact import redact_arguments
from replay.worker.agent_loop import AgentConfig, agent_hash


class RecordingError(Exception):
    """The recording cannot be replayed."""


class Expect(BaseModel):
    """What a regression test demands. None: not checked."""

    model_config = ConfigDict(extra="forbid")

    status: str = "succeeded"
    output: str | None = None
    output_regex: str | None = None
    output_schema: dict[str, object] | None = None
    tools: list[str] | None = None  # names, in order


class Recording(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    agent_def: dict[str, object]
    events: list[AnyEvent]
    # For regression tests: the expectations, and the file holding the current
    # agent definition (relative to the recording's file).
    expect: Expect | None = None
    agent_file: str | None = None

    @property
    def run_id(self) -> str:
        return self.created.run_id

    @property
    def created(self) -> RunCreated:
        if not self.events or not isinstance(self.events[0], RunCreated):
            raise RecordingError("A recording starts with RunCreated")
        return self.events[0]

    def config(self) -> AgentConfig:
        return AgentConfig.model_validate(self.agent_def)

    def require_complete(self) -> None:
        """Refuse, rather than guess what an old recording left out."""
        _ = self.created  # raises if the history has no beginning
        if any(
            isinstance(event, LlmRequested) and not event.request_hash
            for event in self.events
        ):
            raise RecordingError(
                "This run was recorded before replay support: "
                "its tool and request details are missing"
            )


def load_recording(conn: psycopg.Connection, run_id: UUID | str) -> Recording:
    return Recording(
        agent_def=get_run(conn, run_id).agent_def,
        events=load_events(conn, run_id),
    )


def read_recording(path: Path) -> Recording:
    return Recording.model_validate_json(path.read_text(encoding="utf-8"))


def write_recording(path: Path, recording: Recording) -> None:
    path.write_text(
        recording.model_dump_json(indent=2, exclude_none=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def with_agent_file(agent_def: dict[str, object], path: Path) -> AgentConfig:
    """The definition with the settings of a YAML file on top."""
    changes = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return AgentConfig.model_validate({**agent_def, **changes})


# --- Removing secrets before a recording leaves the database -----------------


def _scrub(value: Any) -> Any:
    """Hide credential-shaped text anywhere, and secret-named tool arguments."""
    if isinstance(value, dict):
        # Only arguments are judged by name: "max_tokens" is not a secret.
        return {
            key: redact_arguments(item) if key == "arguments" else _scrub(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, str):
        return redact_arguments(value)
    return value


def scrub(recording: Recording) -> Recording:
    """A copy without recognisable secrets that still plays back.

    The log keeps the model's own arguments unredacted; a file in a repository
    must not. A net, not a guarantee: read the file before you commit it.
    """
    agent_def = _scrub(recording.agent_def)
    config = AgentConfig.model_validate(agent_def)
    events = []
    for event in recording.events:
        data = _scrub(event.model_dump(mode="json"))
        if isinstance(event, LlmRequested):
            data["request_hash"] = canonical_hash(data["request"])
            data["agent_hash"] = agent_hash(config)
            data["prompt_hash"] = canonical_hash(config.system or "")
        events.append(parse_event(data))
    return recording.model_copy(update={"agent_def": agent_def, "events": events})
