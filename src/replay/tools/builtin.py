"""Three fake tools for development: no network, writes only inside a sandbox."""

import asyncio
from collections.abc import Mapping
from pathlib import Path

from replay.tools.registry import (
    SideEffect,
    Tool,
    ToolArguments,
    ToolExecutionError,
    ToolRegistry,
)


def _string_object_schema(*names: str) -> dict[str, object]:
    return {
        "type": "object",
        "properties": {name: {"type": "string"} for name in names},
        "required": list(names),
        "additionalProperties": False,
    }


def echo_tool() -> Tool:
    async def handler(arguments: ToolArguments) -> str:
        return str(arguments["text"])

    return Tool(
        name="echo",
        description="Returns the given text unchanged.",
        parameters=_string_object_schema("text"),
        handler=handler,
        side_effect=SideEffect.NONE,
        idempotent=True,
        reconcile=None,
    )


def fake_http_get_tool(pages: Mapping[str, str]) -> Tool:
    async def handler(arguments: ToolArguments) -> str:
        url = str(arguments["url"])
        if url not in pages:
            raise ToolExecutionError(f"404 Not Found: {url}")
        return pages[url]

    return Tool(
        name="fake_http_get",
        description="Fetches the text content of a URL.",
        parameters=_string_object_schema("url"),
        handler=handler,
        side_effect=SideEffect.READ,
        idempotent=True,
        reconcile=None,
    )


def sandbox_write_file_tool(root: Path) -> Tool:
    def write(relative: str, content: str) -> str:
        try:
            base = root.resolve()
            # resolve() collapses ".." and symlinks before we check containment.
            target = (base / relative).resolve()
            if target == base or not target.is_relative_to(base):
                raise ToolExecutionError(f"Path is outside the sandbox: {relative}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        except (OSError, ValueError) as exc:
            raise ToolExecutionError(f"Could not write {relative!r}") from exc
        return f"Wrote {len(content)} characters to {relative}"

    async def handler(arguments: ToolArguments) -> str:
        # File I/O blocks; keep it off the event loop.
        return await asyncio.to_thread(
            write, str(arguments["path"]), str(arguments["content"])
        )

    return Tool(
        name="sandbox_write_file",
        description="Writes a text file at a relative path inside the sandbox.",
        parameters=_string_object_schema("path", "content"),
        handler=handler,
        side_effect=SideEffect.WRITE,
        # Overwriting with the same content twice leaves the same state.
        idempotent=True,
        reconcile=None,
    )


def default_registry(sandbox_root: Path, pages: Mapping[str, str]) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(echo_tool())
    registry.register(fake_http_get_tool(pages))
    registry.register(sandbox_write_file_tool(sandbox_root))
    return registry
