import json
from typing import Any

import httpx
import pytest

from replay.idgen import FakeIdGen
from replay.llm.errors import (
    LLMAuthError,
    LLMBadRequestError,
    LLMConnectionError,
    LLMError,
    LLMInvalidResponseError,
    LLMNotFoundError,
    LLMRateLimitError,
    LLMServerError,
    LLMTimeoutError,
)
from replay.llm.gemini import GeminiClient, to_gemini_request
from replay.llm.mock import MockClient
from replay.llm.types import LLMRequest, Message

REQUEST = LLMRequest(model="m", messages=[Message(role="user", content="hi")])


def _http(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://llm.test"
    )


@pytest.mark.parametrize(
    ("status", "error", "retryable"),
    [
        (429, LLMRateLimitError, True),
        (500, LLMServerError, True),
        (503, LLMServerError, True),
        (400, LLMBadRequestError, False),
        (401, LLMAuthError, False),
        (404, LLMNotFoundError, False),
    ],
)
async def test_http_status_is_classified(
    status: int, error: type[LLMError], retryable: bool
) -> None:
    client = MockClient(_http(lambda _: httpx.Response(status)))

    with pytest.raises(error) as caught:
        await client.complete(REQUEST)

    assert caught.value.retryable is retryable


async def test_rate_limit_keeps_retry_after() -> None:
    response = httpx.Response(429, headers={"Retry-After": "7"})
    client = MockClient(_http(lambda _: response))

    with pytest.raises(LLMRateLimitError) as caught:
        await client.complete(REQUEST)

    assert caught.value.retry_after == 7


@pytest.mark.parametrize(
    ("transport_error", "expected"),
    [
        (httpx.ReadTimeout, LLMTimeoutError),
        (httpx.ConnectError, LLMConnectionError),
    ],
)
async def test_transport_failures_are_retryable(
    transport_error: type[httpx.TransportError], expected: type[LLMError]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise transport_error("boom", request=request)

    with pytest.raises(expected) as caught:
        await MockClient(_http(handler)).complete(REQUEST)

    assert caught.value.retryable


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, text="not json"), httpx.Response(200, json={"x": 1})],
    ids=["not-json", "wrong-shape"],
)
async def test_unreadable_response(response: httpx.Response) -> None:
    client = MockClient(_http(lambda _: response))

    with pytest.raises(LLMInvalidResponseError):
        await client.complete(REQUEST)


def _gemini(handler: Any) -> GeminiClient:
    return GeminiClient("test-key", _http(handler), FakeIdGen())


async def test_gemini_tool_call_round_trip() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "functionCall": {
                                        "name": "echo",
                                        "args": {"text": "a"},
                                    },
                                    "thoughtSignature": "sig-1",
                                }
                            ],
                        },
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 3,
                    "thoughtsTokenCount": 2,
                },
            },
        )

    response = await _gemini(handler).complete(REQUEST)

    assert sent[0].headers["x-goog-api-key"] == "test-key"
    assert "test-key" not in str(sent[0].url)
    assert response.stop_reason == "tool_use"
    assert response.usage.total_tokens == 15
    call = response.tool_calls[0]
    assert call.id == "fake-id-1"  # generated: Gemini sent none

    follow_up = LLMRequest(
        model="m",
        messages=[
            *REQUEST.messages,
            Message(role="assistant", tool_calls=[call]),
            Message(role="tool", tool_call_id=call.id, content="a"),
        ],
    )
    body: Any = to_gemini_request(follow_up)

    # The signature goes back untouched; our generated id is not sent.
    assert body["contents"][1] == {
        "role": "model",
        "parts": [
            {
                "functionCall": {"name": "echo", "args": {"text": "a"}},
                "thoughtSignature": "sig-1",
            }
        ],
    }
    assert body["contents"][2] == {
        "role": "user",
        "parts": [{"functionResponse": {"name": "echo", "response": {"result": "a"}}}],
    }
    json.dumps(body)


def test_gemini_groups_results_and_marks_errors() -> None:
    request = LLMRequest.model_validate(
        {
            "model": "m",
            "messages": [
                {"role": "user", "content": "go"},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "g1",
                            "name": "echo",
                            "provider_metadata": {"gemini_id": "g1"},
                        },
                        {"id": "local", "name": "fake_http_get"},
                    ],
                },
                {"role": "tool", "tool_call_id": "g1", "content": "ok"},
                {
                    "role": "tool",
                    "tool_call_id": "local",
                    "content": "404",
                    "is_error": True,
                },
            ],
        }
    )

    body: Any = to_gemini_request(request)

    assert len(body["contents"]) == 3
    first, second = body["contents"][2]["parts"]
    assert first["functionResponse"]["id"] == "g1"
    assert second["functionResponse"] == {
        "name": "fake_http_get",
        "response": {"error": "404"},
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"candidates": []},
        {"candidates": [{"finishReason": "SAFETY"}]},
        {"promptFeedback": {"blockReason": "OTHER"}},
        [],
    ],
)
async def test_gemini_unusable_response(payload: object) -> None:
    client = _gemini(lambda _: httpx.Response(200, json=payload))

    with pytest.raises(LLMInvalidResponseError):
        await client.complete(REQUEST)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (
            {"error": {"status": "INVALID_ARGUMENT", "message": "API key not valid."}},
            LLMAuthError,
        ),
        ({"error": {"details": [{"reason": "API_KEY_INVALID"}]}}, LLMAuthError),
        ({"error": {"message": "Unknown field."}}, LLMBadRequestError),
    ],
)
async def test_gemini_400_for_a_bad_key_is_an_auth_error(
    body: dict[str, Any], error: type[LLMError]
) -> None:
    client = GeminiClient(
        "k", _http(lambda _: httpx.Response(400, json=body)), FakeIdGen()
    )

    with pytest.raises(error) as caught:
        await client.complete(REQUEST)

    assert type(caught.value) is error


def test_not_found_is_a_bad_request() -> None:
    assert issubclass(LLMNotFoundError, LLMBadRequestError)
