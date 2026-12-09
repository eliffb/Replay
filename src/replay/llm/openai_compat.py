"""Adapter for the OpenAI Chat Completions API, and for servers that copy it.

OpenAI itself, and also Ollama, vLLM, LM Studio and most hosted model
services speak this format: `POST {base_url}/chat/completions`. A model that
cannot call tools there will simply never ask for one.
"""

import json
from typing import Any

import httpx
from pydantic import ValidationError

from replay.idgen import IdGen
from replay.llm.errors import (
    LLMInvalidResponseError,
    LLMQuotaError,
    LLMRateLimitError,
)
from replay.llm.http import post_json
from replay.llm.types import (
    LLMRequest,
    LLMResponse,
    Message,
    StopReason,
    ToolCall,
    Usage,
)

OPENAI_URL = "https://api.openai.com/v1"


def default_max_tokens_field(base_url: str) -> str:
    """The name of the output limit in the request.

    OpenAI's newer models reject `max_tokens` and want `max_completion_tokens`;
    almost every other server only knows `max_tokens`.
    """
    return "max_completion_tokens" if "api.openai.com" in base_url else "max_tokens"


class OpenAIClient:
    provider = "openai"

    def __init__(
        self,
        api_key: str,
        http: httpx.AsyncClient,
        id_gen: IdGen,
        base_url: str = OPENAI_URL,
        timeout: float = 60.0,
        max_tokens_field: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._http = http
        self._id_gen = id_gen
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._timeout = timeout
        self._max_tokens_field = max_tokens_field or default_max_tokens_field(base_url)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        # A local server (Ollama) needs no key; do not send an empty one.
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        try:
            data = await post_json(
                self._http,
                self._url,
                to_openai_request(request, self._max_tokens_field),
                self._timeout,
                headers=headers,
            )
        except LLMRateLimitError as exc:
            # OpenAI answers "no credit left" with 429 too; waiting cannot fix it.
            if "insufficient_quota" in str(exc) or "credit_balance" in str(exc):
                raise LLMQuotaError(str(exc)) from exc
            raise
        return self._parse(data)

    def _parse(self, data: object) -> LLMResponse:
        try:
            body: Any = data
            choice = body["choices"][0]
            message = choice["message"]
            calls: list[ToolCall] = []
            for raw in message.get("tool_calls") or []:
                function = raw["function"]
                calls.append(
                    ToolCall(
                        # A few servers leave the id out; results need one.
                        id=raw.get("id") or self._id_gen.new_id(),
                        name=function["name"],
                        arguments=_arguments(function.get("arguments")),
                        provider_metadata=_extra(raw),
                    )
                )

            finish = choice.get("finish_reason")
            stop_reason: StopReason
            if calls:
                # Some servers say "stop" even when the model asked for a tool.
                stop_reason = "tool_use"
            elif finish == "length":
                stop_reason = "max_tokens"
            elif finish in ("stop", None):
                stop_reason = "end_turn"
            else:
                raise LLMInvalidResponseError(f"OpenAI finish_reason: {finish}")

            usage = body.get("usage") or {}
            return LLMResponse(
                stop_reason=stop_reason,
                content=message.get("content") or None,
                tool_calls=calls,
                usage=Usage(
                    input_tokens=usage.get("prompt_tokens", 0),
                    # Reasoning tokens are already part of completion_tokens.
                    output_tokens=usage.get("completion_tokens", 0),
                ),
            )
        except ValidationError as exc:
            raise LLMInvalidResponseError(f"Invalid OpenAI response: {exc}") from exc
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMInvalidResponseError(
                f"Unexpected OpenAI response: {str(data)[:500]}"
            ) from exc


def _extra(raw: dict[str, Any]) -> dict[str, str]:
    """Vendor data on a tool call that has to come back with it.

    Gemini's OpenAI-compatible endpoint puts its thought signature in
    `extra_content` and refuses the next request without it.
    """
    extra = raw.get("extra_content")
    return {"extra_content": json.dumps(extra)} if extra else {}


def _arguments(raw: object) -> dict[str, object]:
    """The arguments arrive as a JSON string, written by the model."""
    if raw in (None, ""):
        return {}
    if isinstance(raw, dict):  # some servers send the object itself
        return raw
    try:
        value = json.loads(str(raw))
    except ValueError as exc:
        raise LLMInvalidResponseError(
            f"The model's tool arguments are not JSON: {str(raw)[:200]}"
        ) from exc
    if not isinstance(value, dict):
        raise LLMInvalidResponseError(
            f"The model's tool arguments are not an object: {str(raw)[:200]}"
        )
    return value


def to_openai_request(
    request: LLMRequest, max_tokens_field: str = "max_tokens"
) -> dict[str, object]:
    messages: list[dict[str, Any]] = []
    if request.system:
        messages.append({"role": "system", "content": request.system})
    for message in request.messages:
        messages.append(_message(message))

    body: dict[str, object] = {
        "model": request.model,
        "messages": messages,
        max_tokens_field: request.max_tokens,
    }
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in request.tools
        ]
    return body


def _message(message: Message) -> dict[str, Any]:
    if message.role == "user":
        return {"role": "user", "content": message.content or ""}
    if message.role == "tool":
        # There is no error flag in this format; the text carries it.
        text = message.content or ""
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": f"Error: {text}" if message.is_error else text,
        }
    assistant: dict[str, Any] = {"role": "assistant", "content": message.content}
    if message.tool_calls:
        assistant["tool_calls"] = [_tool_call(call) for call in message.tool_calls]
    elif message.content is None:
        assistant["content"] = ""
    return assistant


def _tool_call(call: ToolCall) -> dict[str, Any]:
    wire: dict[str, Any] = {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
    }
    if "extra_content" in call.provider_metadata:
        wire["extra_content"] = json.loads(call.provider_metadata["extra_content"])
    return wire
