from pathlib import Path

import pytest

from replay.tools.builtin import default_registry, echo_tool
from replay.tools.registry import (
    InvalidToolArgumentsError,
    ToolContext,
    ToolExecutionError,
    ToolRegistry,
    UnknownToolError,
)

CONTEXT = ToolContext(idempotency_key="k")


@pytest.fixture
def registry(tmp_path: Path) -> ToolRegistry:
    return default_registry(tmp_path / "sandbox", {"https://example.test/": "page"})


async def test_valid_calls_run(registry: ToolRegistry) -> None:
    assert await registry.execute("echo", {"text": "hi"}, CONTEXT) == "hi"
    url: dict[str, object] = {"url": "https://example.test/"}
    assert await registry.execute("fake_http_get", url, CONTEXT) == "page"


@pytest.mark.parametrize(
    "arguments",
    [{}, {"text": 5}, {"text": "hi", "extra": "x"}],
    ids=["missing", "wrong-type", "unexpected"],
)
async def test_invalid_arguments_are_rejected(
    registry: ToolRegistry, arguments: dict[str, object]
) -> None:
    with pytest.raises(InvalidToolArgumentsError):
        await registry.execute("echo", arguments, CONTEXT)


async def test_invalid_arguments_never_reach_the_handler(
    registry: ToolRegistry, tmp_path: Path
) -> None:
    with pytest.raises(InvalidToolArgumentsError):
        await registry.execute("sandbox_write_file", {"path": "a.txt"}, CONTEXT)

    assert not (tmp_path / "sandbox" / "files" / "a.txt").exists()


async def test_unknown_tool(registry: ToolRegistry) -> None:
    with pytest.raises(UnknownToolError):
        await registry.execute("delete_database", {}, CONTEXT)


def test_duplicate_registration_is_rejected() -> None:
    registry = ToolRegistry()
    registry.register(echo_tool())
    with pytest.raises(ValueError, match="already registered"):
        registry.register(echo_tool())


async def test_write_inside_sandbox(registry: ToolRegistry, tmp_path: Path) -> None:
    await registry.execute(
        "sandbox_write_file", {"path": "notes/a.txt", "content": "ok"}, CONTEXT
    )

    written = tmp_path / "sandbox" / "files" / "notes" / "a.txt"
    assert written.read_text(encoding="utf-8") == "ok"


@pytest.mark.parametrize("path", ["../escape.txt", "a/../../escape.txt", ".", ""])
async def test_sandbox_escape_is_blocked(
    registry: ToolRegistry, tmp_path: Path, path: str
) -> None:
    with pytest.raises(ToolExecutionError):
        await registry.execute(
            "sandbox_write_file", {"path": path, "content": "x"}, CONTEXT
        )

    assert not (tmp_path / "escape.txt").exists()


async def test_absolute_path_is_blocked(registry: ToolRegistry, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    with pytest.raises(ToolExecutionError):
        await registry.execute(
            "sandbox_write_file", {"path": str(outside), "content": "x"}, CONTEXT
        )

    assert not outside.exists()
