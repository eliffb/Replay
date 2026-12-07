"""Tools of outside MCP servers, as ordinary registry tools (ADR-007).

The engine does not know MCP exists: an MCP tool goes through the same
permission, approval, claim and recording as a local one.

Nothing the server says about itself decides anything. Which tools exist for
us, how risky they are and whether they may be repeated comes from our config.
"""

import asyncio
import json
import logging
import re
import sys
from pathlib import Path
from typing import cast

import yaml
from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult, RequestParamsMeta, TextContent
from mcp.types import Tool as McpTool
from pydantic import BaseModel, ConfigDict, Field

from replay.tools.registry import (
    RetryableToolError,
    SideEffect,
    Tool,
    ToolArguments,
    ToolContext,
    ToolExecutionError,
    ToolRegistry,
)

logger = logging.getLogger(__name__)

# What LLM providers accept as a function name.
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
KEY_META = "replay/idempotencyKey"


class McpConfigError(Exception):
    """The configuration and what the server offers do not fit."""


class McpToolConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Unstated means the worst: ask a human, never repeat blindly.
    risk: SideEffect = SideEffect.DESTRUCTIVE
    idempotent: bool = False
    # Replaces the server's text, which the model would otherwise read.
    description: str | None = None


class McpServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: list[str] = Field(min_length=1)  # started per call, speaks stdio
    env: dict[str, str] = Field(default_factory=dict)
    connect_timeout: float = Field(default=10.0, gt=0)
    # The allow-list of this server: nothing else it offers is registered.
    tools: dict[str, McpToolConfig]

    def parameters(self) -> StdioServerParameters:
        command, *args = self.command
        if command == "python":
            command = sys.executable
        # The SDK passes only a few harmless variables on, plus these: the
        # server does not see our API keys or database URL.
        return StdioServerParameters(command=command, args=args, env=self.env)


class McpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    servers: dict[str, McpServerConfig]


def load_config(path: Path) -> McpConfig:
    return McpConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


async def register_mcp_tools(registry: ToolRegistry, config: McpConfig) -> None:
    """Discover the listed tools of every server and register them.

    Raises if a server cannot be asked or lacks a listed tool. Starting
    without it would permanently deny the calls of runs that need it.
    """
    for server_name, server in config.servers.items():
        offered = await _list_tools(server)
        for name, settings in server.tools.items():
            if name not in offered:
                raise McpConfigError(f"{server_name} does not offer a tool '{name}'")
            registry.register(_adapt(server_name, server, offered[name], settings))


async def _list_tools(server: McpServerConfig) -> dict[str, McpTool]:
    tools: dict[str, McpTool] = {}
    async with asyncio.timeout(server.connect_timeout):
        async with Client(server.parameters()) as client:
            cursor: str | None = None
            while True:
                page = await client.list_tools(cursor=cursor)
                tools.update({tool.name: tool for tool in page.tools})
                cursor = page.next_cursor
                if cursor is None:
                    return tools


def _adapt(
    server_name: str,
    server: McpServerConfig,
    offered: McpTool,
    settings: McpToolConfig,
) -> Tool:
    name = f"{server_name}__{offered.name}"
    if not _NAME.fullmatch(name):
        raise McpConfigError(f"Not a usable tool name: {name!r}")
    _refuse_outside_references(name, offered.input_schema)

    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
        return await call_mcp_tool(server, offered.name, arguments, context)

    return Tool(
        name=name,
        description=settings.description or offered.description or offered.name,
        parameters=offered.input_schema,
        handler=handler,
        side_effect=settings.risk,
        idempotent=settings.idempotent,
        # MCP has no standard way to ask "did this call happen?".
        reconcile=None,
    )


async def call_mcp_tool(
    server: McpServerConfig,
    tool_name: str,
    arguments: ToolArguments,
    context: ToolContext,
) -> str:
    """One call over a fresh connection.

    Failing before the request is sent means nothing happened (retry). Failing
    after it is left to raise as it is: nobody knows whether it happened.
    """
    sent = False
    result: CallToolResult | None = None
    try:
        async with asyncio.timeout(server.connect_timeout) as deadline:
            async with Client(server.parameters()) as client:
                deadline.reschedule(None)  # connected; the caller times the call
                sent = True
                result = await client.call_tool(
                    tool_name,
                    arguments,
                    # Extra keys are allowed by the spec, not by the type.
                    meta=cast(
                        RequestParamsMeta, {KEY_META: context.idempotency_key}
                    ),
                )
    except Exception as exc:
        if result is None:
            if not sent:
                logger.warning("Could not reach the server of %s: %r", tool_name, exc)
                raise RetryableToolError("The tool server is unreachable") from exc
            raise
        # We have the answer; only closing the connection failed.
        logger.warning("Closing the connection of %s failed: %r", tool_name, exc)
    assert result is not None
    text = _text_of(result)
    if result.is_error:
        raise ToolExecutionError(text or "The tool reported an error")
    return text


def _text_of(result: CallToolResult) -> str:
    parts = [
        block.text
        if isinstance(block, TextContent)
        else f"[{block.type} content is not supported]"
        for block in result.content
    ]
    if not parts and result.structured_content is not None:
        return json.dumps(result.structured_content)
    return "\n".join(parts)


def _refuse_outside_references(name: str, schema: object) -> None:
    """A server's schema must not make the validator fetch a URL."""
    if isinstance(schema, dict):
        reference = schema.get("$ref")
        if isinstance(reference, str) and not reference.startswith("#"):
            raise McpConfigError(f"{name}: schema refers to {reference!r}")
        for value in schema.values():
            _refuse_outside_references(name, value)
    elif isinstance(schema, list):
        for value in schema:
            _refuse_outside_references(name, value)
