from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from jsonschema import Draft202012Validator

from replay.llm.types import ToolSpec

ToolArguments = dict[str, object]
ToolHandler = Callable[[ToolArguments], Awaitable[str]]


class SideEffect(StrEnum):
    NONE = "none"
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class ToolError(Exception):
    """Any tool failure whose message is safe to show to the model."""


class UnknownToolError(ToolError):
    pass


class InvalidToolArgumentsError(ToolError):
    pass


class ToolExecutionError(ToolError):
    pass


@dataclass(frozen=True, kw_only=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, object]
    handler: ToolHandler
    # No defaults: whoever adds a tool must think about these three.
    side_effect: SideEffect
    idempotent: bool
    # Answers "did this call already happen?" (used from week 5).
    reconcile: Callable[[ToolArguments], Awaitable[str | None]] | None


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        # Fail at startup, not mid-run, if the schema itself is wrong.
        Draft202012Validator.check_schema(tool.parameters)
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise UnknownToolError(f"Unknown tool: {name}") from None

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name=tool.name,
                description=tool.description,
                parameters=tool.parameters,
            )
            for tool in self._tools.values()
        ]

    def validate(self, name: str, arguments: ToolArguments) -> Tool:
        tool = self.get(name)
        validator = Draft202012Validator(tool.parameters)
        errors = sorted(validator.iter_errors(arguments), key=lambda e: e.json_path)
        if errors:
            details = "; ".join(f"{e.json_path}: {e.message}" for e in errors)
            raise InvalidToolArgumentsError(f"Invalid arguments for {name}: {details}")
        return tool

    async def execute(self, name: str, arguments: ToolArguments) -> str:
        """Validate first; the handler never sees invalid arguments."""
        tool = self.validate(name, arguments)
        return await tool.handler(arguments)
