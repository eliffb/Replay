"""The OpenAI Chat Completions adapter, against hand-written wire formats.

These pin down what the adapter sends and understands, in the format the API
documents. They do not prove that a real service accepts it. (The adapter was also run
against Gemini's OpenAI-compatible endpoint; see docs/notes/gercek_model_denemesi.md.)
"""

import json
from typing import Any

import httpx
import pytest

from replay.idgen import FakeIdGen
from replay.llm.errors import (
    LLMAuthError,
    LLMInvalidResponseError,
    LLMNotFoundError,
    LLMQuotaError,
    LLMRateLimitError,
)
from replay.llm.openai_compat import (
    OPENAI_URL,
    OpenAIClient,
    default_max_tokens_field,
    to_openai_request,
)
from replay.llm.types import LLMRequest, Message, ToolSpec
from replay.state_machine import RunStatus
from replay.tools.builtin import default_registry
from replay.worker.agent_loop import AgentConfig, run_agent

REQUEST = LLMRequest(model="gpt-test", messages=[Message(role="user", content="hi")])


def _client(
    handler: Any, base_url: str = OPENAI_URL, key: str = "sk-test", **kwargs: Any
) -> OpenAIClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAIClient(key, http, FakeIdGen(), base_url, **kwargs)


def _answer(message: dict[str, Any], finish: str, **usage: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": usage or {"prompt_tokens": 5, "completion_tokens": 2},
        },
    )


async def test_text_answer_and_usage() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return _answer(
            {"role": "assistant", "content": "hello"},
            "stop",
            prompt_tokens=11,
            completion_tokens=4,
        )

    response = await _client(handler).complete(REQUEST)

    assert sent[0].url == "https://api.openai.com/v1/chat/completions"
    assert sent[0].headers["authorization"] == "Bearer sk-test"
    assert response.stop_reason == "end_turn"
    assert response.content == "hello"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (11, 4)


async def test_a_local_server_gets_no_key_and_its_own_address() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return _answer({"role": "assistant", "content": "ok"}, "stop")

    client = _client(handler, "http://localhost:11434/v1/", key="")
    await client.complete(REQUEST)

    assert str(sent[0].url) == "http://localhost:11434/v1/chat/completions"
    assert "authorization" not in sent[0].headers
    body = json.loads(sent[0].content)
    assert body["max_tokens"] == 1024  # not the OpenAI-only name
    assert "max_completion_tokens" not in body


def test_the_name_of_the_output_limit() -> None:
    assert default_max_tokens_field(OPENAI_URL) == "max_completion_tokens"
    assert default_max_tokens_field("http://localhost:11434/v1") == "max_tokens"
    body = to_openai_request(REQUEST, "max_completion_tokens")
    assert body["max_completion_tokens"] == 1024


async def test_a_tool_call_arrives_as_json_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _answer(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"text": "a"}'},
                    }
                ],
            },
            "tool_calls",
        )

    response = await _client(handler).complete(REQUEST)

    assert response.stop_reason == "tool_use"
    [call] = response.tool_calls
    assert (call.id, call.name, call.arguments) == ("call_1", "echo", {"text": "a"})


async def test_a_server_that_says_stop_but_asks_for_a_tool_is_understood() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _answer(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    # No id, and arguments as an object: both seen in the wild.
                    {"function": {"name": "echo", "arguments": {"text": "b"}}}
                ],
            },
            "stop",
        )

    response = await _client(handler, "http://localhost:11434/v1").complete(REQUEST)

    assert response.stop_reason == "tool_use"
    assert response.tool_calls[0].id == "fake-id-1"
    assert response.tool_calls[0].arguments == {"text": "b"}


@pytest.mark.parametrize(
    ("finish", "expected"), [("length", "max_tokens"), ("stop", "end_turn")]
)
async def test_finish_reasons(finish: str, expected: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _answer({"role": "assistant", "content": "x"}, finish)

    assert (await _client(handler).complete(REQUEST)).stop_reason == expected


@pytest.mark.parametrize(
    "response",
    [
        _answer({"role": "assistant", "content": None}, "content_filter"),
        _answer(
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "1", "function": {"name": "echo", "arguments": "{oops"}}
                ],
            },
            "tool_calls",
        ),
        _answer(
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "1", "function": {"name": "echo", "arguments": "[1]"}}
                ],
            },
            "tool_calls",
        ),
        httpx.Response(200, json={"error": {"message": "overloaded"}}),
    ],
    ids=["filtered", "arguments-not-json", "arguments-not-an-object", "no-choices"],
)
async def test_what_cannot_be_used_is_an_invalid_response(
    response: httpx.Response,
) -> None:
    with pytest.raises(LLMInvalidResponseError):
        await _client(lambda _: response).complete(REQUEST)


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, LLMAuthError), (404, LLMNotFoundError), (429, LLMRateLimitError)],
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
                    "tool_calls": [
                        {"id": "c1", "name": "echo", "arguments": {"text": "é"}}
                    ],
                },
                {"role": "tool", "tool_call_id": "c1", "content": "é"},
                {
                    "role": "assistant",
                    "tool_calls": [{"id": "c2", "name": "echo"}],
                },
                {
                    "role": "tool",
                    "tool_call_id": "c2",
                    "content": "boom",
                    "is_error": True,
                },
                {"role": "assistant", "content": "done"},
            ],
            "tools": [
                ToolSpec(
                    name="echo",
                    description="d",
                    parameters={"type": "object"},
                ).model_dump()
            ],
        }
    )

    body: Any = to_openai_request(request)

    assert body["messages"][0] == {"role": "system", "content": "be brief"}
    assert body["messages"][1] == {"role": "user", "content": "go"}
    assert body["messages"][2] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "echo", "arguments": '{"text": "\\u00e9"}'},
            }
        ],
    }
    assert body["messages"][3] == {
        "role": "tool",
        "tool_call_id": "c1",
        "content": "é",
    }
    assert body["messages"][5]["content"] == "Error: boom"
    assert body["messages"][6] == {"role": "assistant", "content": "done"}
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "echo",
                "description": "d",
                "parameters": {"type": "object"},
            },
        }
    ]
    assert body["max_tokens"] == 50
    json.dumps(body)


async def test_the_agent_loop_runs_through_this_adapter(tmp_path: Any) -> None:
    """The engine's own loop, with a tool, over the OpenAI wire format."""
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return _answer(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "call_9",
                            "type": "function",
                            "function": {
                                "name": "echo",
                                "arguments": '{"text": "hello"}',
                            },
                        }
                    ],
                },
                "tool_calls",
            )
        return _answer({"role": "assistant", "content": "It said hello."}, "stop")

    result = await run_agent(
        "r1",
        "say hello",
        _client(handler),
        default_registry(tmp_path, {}),
        AgentConfig(model="gpt-test", allowed_tools=["echo"]),
    )

    assert result.status is RunStatus.SUCCEEDED
    assert result.output == "It said hello."
    assert [tool["function"]["name"] for tool in seen[0]["tools"]] == ["echo"]
    # The second request carries the call and its result, joined by the id.
    # (The engine always sends a system note about tool output first.)
    roles = [message["role"] for message in seen[1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]
    assert seen[1]["messages"][2]["tool_calls"][0]["id"] == "call_9"
    assert seen[1]["messages"][3] == {
        "role": "tool",
        "tool_call_id": "call_9",
        # The engine marks what a tool returned as data (see the threat model).
        "content": "<tool_output>\nhello\n</tool_output>",
    }


async def test_vendor_extra_content_on_a_tool_call_comes_back() -> None:
    """Gemini's compatible endpoint refuses the next request without it."""
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {"name": "echo", "arguments": "{}"},
                                    "extra_content": {
                                        "google": {"thought_signature": "sig"}
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    client = _client(handler)
    first = await client.complete(REQUEST)
    call = first.tool_calls[0]
    assert call.provider_metadata

    await client.complete(
        LLMRequest(
            model="m",
            messages=[
                Message(role="user", content="hi"),
                Message(role="assistant", tool_calls=[call]),
                Message(role="tool", tool_call_id="c1", content="x"),
            ],
        )
    )

    returned = sent[1]["messages"][1]["tool_calls"][0]
    assert returned["extra_content"] == {"google": {"thought_signature": "sig"}}


async def test_no_credit_left_is_not_a_rate_limit() -> None:
    """Real OpenAI answer for an account without credit: HTTP 429, but final."""
    body = {"error": {"type": "insufficient_quota", "code": "credit_balance_exhausted"}}
    client = _client(lambda _: httpx.Response(429, json=body))

    with pytest.raises(LLMQuotaError) as caught:
        await client.complete(REQUEST)

    assert caught.value.retryable is False
