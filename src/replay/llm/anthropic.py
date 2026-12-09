"""Adapter for the Anthropic Messages API."""

from typing import Any

import httpx
from pydantic import ValidationError

from replay.llm.errors import LLMInvalidResponseError
from replay.llm.http import post_json
from replay.llm.types import (
    LLMRequest,
    LLMResponse,
    Message,
    StopReason,
    ToolCall,
    Usage,
)

BASE_URL = "https://api.anthropic.com/v1"
API_VERSION = "2023-06-01"


class AnthropicClient:
    provider = "anthropic"

    def __init__(
        self,
        api_key: str,
        http: httpx.AsyncClient,
        base_url: str = BASE_URL,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key
        self._http = http
        self._url = f"{base_url.rstrip('/')}/messages"
        self._timeout = timeout

    async def complete(self, request: LLMRequest) -> LLMResponse:
        data = await post_json(
            self._http,
            self._url,
            to_anthropic_request(request),
            self._timeout,
            headers={"x-api-key": self._api_key, "anthropic-version": API_VERSION},
        )
        return self._parse(data)

    def _parse(self, data: object) -> LLMResponse:
        try:
            body: Any = data
            texts: list[str] = []
            calls: list[ToolCall] = []
            for block in body["content"]:
                if block["type"] == "text":
                    texts.append(block["text"])
                elif block["type"] == "tool_use":
                    calls.append(
                        ToolCall(
                            id=block["id"],
                            name=block["name"],
                            arguments=block.get("input") or {},
                        )
                    )
                # Other blocks (thinking, ...) are not used: they are off.

            reason = body.get("stop_reason")
            stop_reason: StopReason
            if reason == "tool_use":
                stop_reason = "tool_use"
            elif reason == "max_tokens":
                stop_reason = "max_tokens"
            elif reason in ("end_turn", "stop_sequence", "refusal"):
                stop_reason = "end_turn"
            else:
                raise LLMInvalidResponseError(f"Anthropic stop_reason: {reason}")

            usage = body.get("usage") or {}
            return LLMResponse(
                stop_reason=stop_reason,
                content="".join(texts) or None,
                tool_calls=calls,
                usage=Usage(
                    # Tokens read from or written to the cache are input too.
                    input_tokens=usage.get("input_tokens", 0)
                    + usage.get("cache_creation_input_tokens", 0)
                    + usage.get("cache_read_input_tokens", 0),
                    output_tokens=usage.get("output_tokens", 0),
                ),
            )
        except ValidationError as exc:
            raise LLMInvalidResponseError(
                f"Invalid Anthropic response: {exc}"
            ) from exc
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMInvalidResponseError(
                f"Unexpected Anthropic response: {str(data)[:500]}"
            ) from exc


def to_anthropic_request(request: LLMRequest) -> dict[str, object]:
    messages: list[dict[str, Any]] = []
    previous_role: str | None = None
    for message in request.messages:
        if message.role == "tool":
            block = _tool_result(message)
            # All results of one assistant turn go into a single user message,
            # right after the tool calls.
            if previous_role == "tool":
                messages[-1]["content"].append(block)
            else:
                messages.append({"role": "user", "content": [block]})
        elif message.role == "user":
            messages.append(
                {"role": "user", "content": [{"type": "text", "text": message.content}]}
            )
        else:
            messages.append({"role": "assistant", "content": _assistant(message)})
        previous_role = message.role

    body: dict[str, object] = {
        "model": request.model,
        "max_tokens": request.max_tokens,  # required by this API
        "messages": messages,
    }
    if request.system:
        body["system"] = request.system
    if request.tools:
        body["tools"] = [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters,
            }
            for tool in request.tools
        ]
    return body


def _assistant(message: Message) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if message.content:  # an empty text block is refused
        blocks.append({"type": "text", "text": message.content})
    for call in message.tool_calls:
        blocks.append(
            {
                "type": "tool_use",
                "id": call.id,
                "name": call.name,
                "input": call.arguments,
            }
        )
    return blocks


def _tool_result(message: Message) -> dict[str, Any]:
    block: dict[str, Any] = {
        "type": "tool_result",
        "tool_use_id": message.tool_call_id,
        "content": message.content or "",
    }
    if message.is_error:
        block["is_error"] = True
    return block
