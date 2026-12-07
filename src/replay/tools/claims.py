"""What the agent loop and the journal say to each other about a tool call."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ToolIntent:
    """The tool call about to be made."""

    key: str
    run_id: str
    step_no: int
    tool_call_id: str
    tool_name: str
    schema_version: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class Claim:
    # run: ours to execute. unknown: someone started it and never reported.
    # done: it succeeded before; `content` is its result.
    status: Literal["run", "unknown", "done"]
    content: str = ""
