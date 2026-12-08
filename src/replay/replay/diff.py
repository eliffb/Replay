"""Compare what two runs did, not how they were told to do it."""

import difflib
from collections.abc import Sequence
from dataclasses import dataclass

from replay.core.fold import fold
from replay.events import (
    EventBase,
    LlmRequested,
    LlmResponded,
    ToolDenied,
    ToolResulted,
)
from replay.hashing import canonical_json
from replay.llm.types import LLMResponse
from replay.tools.redact import redact_arguments

_SHOWN = 100


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _SHOWN else f"{text[:_SHOWN]}…"


def behaviour(events: Sequence[EventBase]) -> list[str]:
    """One line per thing the agent did. Ids, times and retries are left out."""
    lines: list[str] = []
    for event in events:
        if isinstance(event, LlmResponded):
            response = LLMResponse.model_validate(event.response)
            for call in response.tool_calls:
                arguments = canonical_json(redact_arguments(call.arguments))
                lines.append(f"call {call.name} {_short(arguments)}")
            if not response.tool_calls:
                lines.append(f"answer {_short(response.content or '')}")
        elif isinstance(event, ToolResulted):
            kind = "error" if event.is_error else "result"
            lines.append(f"{kind} {_short(str(event.result.get('content', '')))}")
        elif isinstance(event, ToolDenied):
            lines.append(f"denied {event.tool_name}")
    state = fold(events)
    lines.append(f"end {state.status.value} {state.error_class or ''}".rstrip())
    return lines


def _inputs(events: Sequence[EventBase]) -> dict[str, str]:
    for event in events:
        if isinstance(event, LlmRequested):
            return {
                "model": str(event.request.get("model")),
                "prompt": event.prompt_hash[:12],
                "agent": event.agent_hash[:12],
            }
    return {}


@dataclass(frozen=True)
class Diff:
    # Index into behaviour() of the first difference; None: the same.
    diverged_at: int | None
    changed_inputs: dict[str, tuple[str, str]]
    old: list[str]
    new: list[str]

    def render(self) -> str:
        lines = [
            f"{name}: {was} -> {now}"
            for name, (was, now) in self.changed_inputs.items()
        ]
        if self.diverged_at is None:
            return "\n".join([*lines, "Same behaviour."])
        lines.append(f"First difference at line {self.diverged_at + 1}:")
        lines += [f"  {line}" for line in self.old[: self.diverged_at]]
        old, new = self.old[self.diverged_at :], self.new[self.diverged_at :]
        matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                lines += [f"  {line}" for line in old[i1:i2]]
                continue
            lines += [f"- {line}" for line in old[i1:i2]]
            lines += [f"+ {line}" for line in new[j1:j2]]
        return "\n".join(lines)


def compare(old: Sequence[EventBase], new: Sequence[EventBase]) -> Diff:
    before, after = behaviour(old), behaviour(new)
    diverged_at = next(
        (i for i, (a, b) in enumerate(zip(before, after, strict=False)) if a != b),
        None,
    )
    if diverged_at is None and len(before) != len(after):
        diverged_at = min(len(before), len(after))
    was, now = _inputs(old), _inputs(new)
    changed = {
        name: (was[name], now[name])
        for name in was
        if name in now and was[name] != now[name]
    }
    return Diff(diverged_at, changed, before, after)
