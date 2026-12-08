"""The tools of a recording: their declarations, without their code."""

from dataclasses import dataclass

from replay.events import LlmRequested, ToolRequested
from replay.llm.types import ToolSpec
from replay.replay.recording import Recording
from replay.tools.registry import (
    SideEffect,
    Tool,
    ToolArguments,
    ToolContext,
    ToolRegistry,
)


async def _never(arguments: ToolArguments, context: ToolContext) -> str:
    raise AssertionError("A replay must not execute tools")


async def _cannot_tell(arguments: ToolArguments, context: ToolContext) -> str:
    raise AssertionError("A replay must not execute tools")


@dataclass(frozen=True, kw_only=True)
class RecordedTool(Tool):
    version: str = ""

    @property
    def schema_version(self) -> str:
        return self.version or super().schema_version


def recorded_registry(
    recording: Recording, existing: ToolRegistry | None = None
) -> ToolRegistry:
    """What the engine knew about each tool when it was recorded.

    With `existing`, its tools stay and only the missing ones are added.
    """
    # In the order the model was told about them.
    offered: dict[str, ToolSpec] = {}
    called: dict[str, ToolRequested] = {}
    for event in recording.events:
        if isinstance(event, LlmRequested):
            tools = event.request.get("tools", [])
            assert isinstance(tools, list)
            for data in tools:
                spec = ToolSpec.model_validate(data)
                offered.setdefault(spec.name, spec)
        elif isinstance(event, ToolRequested) and event.side_effect:
            called.setdefault(event.tool_name, event)

    registry = existing or ToolRegistry()
    known = {spec.name for spec in registry.specs()}
    for name in [*offered, *(n for n in called if n not in offered)]:
        if name in known:
            continue
        spec = offered.get(name) or ToolSpec(
            name=name, description="", parameters={"type": "object"}
        )
        call = called.get(name)
        registry.register(
            RecordedTool(
                name=name,
                description=spec.description,
                parameters=spec.parameters,
                handler=_never,
                # Offered but never called: only "was it offered" matters, and
                # a harmless risk keeps it so.
                side_effect=SideEffect(call.side_effect) if call else SideEffect.NONE,
                idempotent=call.idempotent if call else True,
                reconcile=_cannot_tell if call and call.reconcilable else None,
                version=call.tool_version if call else "",
            )
        )
    return registry
