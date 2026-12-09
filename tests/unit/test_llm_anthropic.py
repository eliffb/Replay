"""The Anthropic Messages adapter, against hand-written wire formats.

These pin down what the adapter sends and understands, in the format the API
documents. They do not prove that the real service accepts it.
"""

import json
from typing import Any

import httpx
import pytest

from replay.llm.anthropic import API_VERSION, AnthropicClient, to_anthropic_request
from replay.llm.errors import (
    LLMAuthError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMServerError,
)
from replay.llm.types import LLMRequest, Message
from replay.state_machine import RunStatus
from replay.tools.builtin import default_registry
from replay.worker.agent_loop import AgentConfig, run_agent

REQUEST = LLMRequest(model="claude-test", messages=[Message(role="user", content="hi")])


def _client(handler: Any) -> AnthropicClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AnthropicClient("key-test", http)


def _answer(content: list[dict[str, Any]], stop: str, **usage: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "type": "message",
            "role": "assistant",
            "content": content,
            "stop_reason": stop,
            "usage": usage or {"input_tokens": 5, "output_tokens": 2},
        },
    )


async def test_text_answer_headers_and_usage() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return _answer(
            [{"type": "text", "text": "hel"}, {"type": "text", "text": "lo"}],
            "end_turn",
            input_tokens=10,
            output_tokens=3,
            cache_read_input_tokens=100,
            cache_creation_input_tokens=20,
        )

    response = await _client(handler).complete(REQUEST)

    assert str(sent[0].url) == "https://api.anthropic.com/v1/messages"
    assert sent[0].headers["x-api-key"] == "key-test"
    assert sent[0].headers["anthropic-version"] == API_VERSION
    assert "authorization" not in sent[0].headers
    assert response.content == "hello"
    assert response.stop_reason == "end_turn"
    # Cached input counts as input.
    assert (response.usage.input_tokens, response.usage.output_tokens) == (130, 3)


async def test_a_tool_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _answer(
            [
                {"type": "text", "text": "I will look."},
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "echo",
                    "input": {"text": "a"},
                },
            ],
            "tool_use",
        )

    response = await _client(handler).complete(REQUEST)

    assert response.stop_reason == "tool_use"
    assert response.content == "I will look."
    [call] = response.tool_calls
    assert (call.id, call.name, call.arguments) == ("toolu_1", "echo", {"text": "a"})


@pytest.mark.parametrize(
    ("stop", "expected"),
    [
        ("max_tokens", "max_tokens"),
        ("stop_sequence", "end_turn"),
        ("refusal", "end_turn"),
    ],
)
async def test_stop_reasons(stop: str, expected: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _answer([{"type": "text", "text": "x"}], stop)

    assert (await _client(handler).complete(REQUEST)).stop_reason == expected


@pytest.mark.parametrize(
    "response",
    [
        _answer([{"type": "text", "text": "x"}], "pause_turn"),
        httpx.Response(200, json={"type": "error"}),
    ],
    ids=["unknown-stop-reason", "no-content"],
)
async def test_what_cannot_be_used_is_an_invalid_response(
    response: httpx.Response,
) -> None:
    with pytest.raises(LLMInvalidResponseError):
        await _client(lambda _: response).complete(REQUEST)


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, LLMAuthError), (429, LLMRateLimitError), (529, LLMServerError)],
)
async def test_http_errors_are_classified(status: int, error: type[Exception]) -> None:
    with pytest.raises(error):
        await _client(lambda _: httpx.Response(status, text="no")).complete(REQUEST)


def test_the_request_format() -> None:
    request = LLMRequest.model_validate(
        {
            "model": "m",
            "system": "be brief",
            "max_tokens": 50,
            "messages": [
                {"role": "user", "content": "go"},
                {
                    "role": "assistant",
                    "content": "two lookups",
                    "tool_calls": [
                        {"id": "t1", "name": "echo", "arguments": {"text": "a"}},
                        {"id": "t2", "name": "echo", "arguments": {"text": "b"}},
                    ],
                },
                {"role": "tool", "tool_call_id": "t1", "content": "a"},
                {
                    "role": "tool",
                    "tool_call_id": "t2",
                    "content": "boom",
                    "is_error": True,
                },
                {"role": "assistant", "content": "done"},
            ],
            "tools": [
                {"name": "echo", "description": "d", "parameters": {"type": "object"}}
            ],
        }
    )

    body: Any = to_anthropic_request(request)

    assert body["system"] == "be brief"  # not a message
    assert body["max_tokens"] == 50
    assert body["tools"] == [
        {"name": "echo", "description": "d", "input_schema": {"type": "object"}}
    ]
    assert [message["role"] for message in body["messages"]] == [
        "user",
        "assistant",
        "user",  # both results in ONE user message
        "assistant",
    ]
    assert body["messages"][1]["content"] == [
        {"type": "text", "text": "two lookups"},
        {"type": "tool_use", "id": "t1", "name": "echo", "input": {"text": "a"}},
        {"type": "tool_use", "id": "t2", "name": "echo", "input": {"text": "b"}},
    ]
    assert body["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "t1", "content": "a"},
        {
            "type": "tool_result",
            "tool_use_id": "t2",
            "content": "boom",
            "is_error": True,
        },
    ]
    json.dumps(body)


def test_an_assistant_turn_with_only_a_call_has_no_empty_text() -> None:
    request = LLMRequest.model_validate(
        {
            "model": "m",
            "messages": [
                {"role": "user", "content": "go"},
                {"role": "assistant", "tool_calls": [{"id": "t1", "name": "echo"}]},
                {"role": "tool", "tool_call_id": "t1", "content": "x"},
            ],
        }
    )

    body: Any = to_anthropic_request(request)

    assert [block["type"] for block in body["messages"][1]["content"]] == ["tool_use"]


async def test_the_agent_loop_runs_through_this_adapter(tmp_path: Any) -> None:
    """The engine's own loop, with a tool, over the Anthropic wire format."""
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        if len(seen) == 1:
            return _answer(
                [
                    {
                        "type": "tool_use",
                        "id": "toolu_7",
                        "name": "echo",
                        "input": {"text": "hello"},
                    }
                ],
                "tool_use",
            )
        return _answer([{"type": "text", "text": "It said hello."}], "end_turn")

    result = await run_agent(
        "r1",
        "say hello",
        _client(handler),
        default_registry(tmp_path, {}),
        AgentConfig(model="claude-test", allowed_tools=["echo"], system="be brief"),
    )

    assert result.status is RunStatus.SUCCEEDED
    assert result.output == "It said hello."
    # The engine adds a note about tool output after the agent's own prompt.
    assert seen[0]["system"].startswith("be brief")
    assert [tool["name"] for tool in seen[0]["tools"]] == ["echo"]
    assert [message["role"] for message in seen[1]["messages"]] == [
        "user",
        "assistant",
        "user",
    ]
    assert seen[1]["messages"][2]["content"] == [
        {
            "type": "tool_result",
            "tool_use_id": "toolu_7",
            # The engine marks what a tool returned as data (see the threat model).
            "content": "<tool_output>\nhello\n</tool_output>",
        }
    ]
