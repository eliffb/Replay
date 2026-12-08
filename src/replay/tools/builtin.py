"""Fake tools for development: no network, writes only inside a sandbox."""

import asyncio
from collections.abc import Mapping
from pathlib import Path

from replay.faults import crash_point, slow_point
from replay.tools.registry import (
    SideEffect,
    Tool,
    ToolArguments,
    ToolContext,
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
    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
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
    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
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

    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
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


def ledger_entries(ledger: Path) -> list[tuple[str, str]]:
    """(idempotency key, text) for every side effect that really happened."""
    if not ledger.exists():
        return []
    lines = ledger.read_text(encoding="utf-8").splitlines()
    return [(key, text) for key, _, text in (line.partition("\t") for line in lines)]


def _record_effect(ledger: Path, key: str, text: str) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as file:
        file.write(f"{key}\t{' '.join(text.split())}\n")


def fake_payment_tool(ledger: Path) -> Tool:
    """Charges money (a line in a file). Not idempotent, but it can be asked."""

    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
        receipt = f"charged {arguments['amount']}"
        await asyncio.to_thread(
            _record_effect, ledger, context.idempotency_key, receipt
        )
        crash_point("after:side-effect")
        await slow_point("after:side-effect")
        return receipt

    async def reconcile(
        arguments: ToolArguments, context: ToolContext
    ) -> str | None:
        entries = await asyncio.to_thread(ledger_entries, ledger)
        return next(
            (text for key, text in entries if key == context.idempotency_key), None
        )

    return Tool(
        name="fake_payment",
        description="Charges the given amount to the customer.",
        parameters=_string_object_schema("amount"),
        handler=handler,
        side_effect=SideEffect.DESTRUCTIVE,
        idempotent=False,
        reconcile=reconcile,
    )


def fake_email_tool(ledger: Path) -> Tool:
    """Sends an e-mail (a line in a file). Once sent, nobody can ask about it."""

    async def handler(arguments: ToolArguments, context: ToolContext) -> str:
        await asyncio.to_thread(
            _record_effect, ledger, context.idempotency_key, str(arguments["to"])
        )
        crash_point("after:side-effect")
        await slow_point("after:side-effect")
        return f"sent to {arguments['to']}"

    return Tool(
        name="fake_email",
        description="Sends an e-mail.",
        parameters=_string_object_schema("to"),
        handler=handler,
        side_effect=SideEffect.WRITE,
        idempotent=False,
        reconcile=None,
    )


def default_registry(sandbox_root: Path, pages: Mapping[str, str]) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(echo_tool())
    registry.register(fake_http_get_tool(pages))
    # In a folder of its own: an agent must not be able to rewrite the ledgers
    # that fake_payment consults to answer "did I already charge?".
    registry.register(sandbox_write_file_tool(sandbox_root / "files"))
    registry.register(fake_payment_tool(sandbox_root / "payments.log"))
    registry.register(fake_email_tool(sandbox_root / "emails.log"))
    return registry
