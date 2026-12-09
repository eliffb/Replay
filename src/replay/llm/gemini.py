"""Adapter between our format and Gemini's generateContent REST API."""

from typing import Any

import httpx
from pydantic import ValidationError

from replay.idgen import IdGen
from replay.llm.errors import (
    LLMAuthError,
    LLMBadRequestError,
    LLMInvalidResponseError,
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

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_SIGNATURE = "thoughtSignature"


class GeminiClient:
    provider = "gemini"

    def __init__(
        self,
        api_key: str,
        http: httpx.AsyncClient,
        id_gen: IdGen,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key
        self._http = http
        self._id_gen = id_gen
        self._timeout = timeout

    async def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            data = await post_json(
                self._http,
                f"{BASE_URL}/models/{request.model}:generateContent",
                to_gemini_request(request),
                self._timeout,
                # Header, not ?key=..., so the key does not end up in URL logs.
                headers={"x-goog-api-key": self._api_key},
            )
        except LLMBadRequestError as exc:
            # A wrong key is answered with 400, not 401.
            if "API_KEY_INVALID" in str(exc) or "API key not valid" in str(exc):
                raise LLMAuthError(str(exc)) from exc
            raise
        return self._parse(data)

    def _parse(self, data: object) -> LLMResponse:
        try:
            body: Any = data
            candidate = body["candidates"][0]
            finish = candidate.get("finishReason")
            parts = candidate.get("content", {}).get("parts", [])

            texts: list[str] = []
            calls: list[ToolCall] = []
            metadata: dict[str, str] = {}
            for part in parts:
                signature = part.get(_SIGNATURE)
                if "functionCall" in part:
                    call = part["functionCall"]
                    extra: dict[str, str] = {}
                    if signature:
                        extra[_SIGNATURE] = signature
                    # Gemini may omit the id; we need one to pair results.
                    call_id = call.get("id")
                    if call_id:
                        extra["gemini_id"] = call_id
                    else:
                        call_id = self._id_gen.new_id()
                    calls.append(
                        ToolCall(
                            id=call_id,
                            name=call["name"],
                            arguments=call.get("args", {}),
                            provider_metadata=extra,
                        )
                    )
                    continue
                if signature:
                    metadata[_SIGNATURE] = signature
                if "text" in part and not part.get("thought"):
                    texts.append(part["text"])

            stop_reason: StopReason
            if finish == "MAX_TOKENS":
                stop_reason = "max_tokens"
            elif finish == "STOP":
                stop_reason = "tool_use" if calls else "end_turn"
            else:
                raise LLMInvalidResponseError(f"Gemini finishReason: {finish}")

            usage = body.get("usageMetadata", {})
            return LLMResponse(
                stop_reason=stop_reason,
                content="".join(texts) or None,
                tool_calls=calls,
                usage=Usage(
                    input_tokens=usage.get("promptTokenCount", 0),
                    # Thinking tokens are billed as output.
                    output_tokens=usage.get("candidatesTokenCount", 0)
                    + usage.get("thoughtsTokenCount", 0),
                ),
                provider_metadata=metadata,
            )
        except ValidationError as exc:
            raise LLMInvalidResponseError(f"Invalid Gemini response: {exc}") from exc
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMInvalidResponseError(
                f"Unexpected Gemini response: {str(data)[:500]}"
            ) from exc


def to_gemini_request(request: LLMRequest) -> dict[str, object]:
    # Tool results must name the function; look it up from the earlier call.
    calls_by_id: dict[str, ToolCall] = {}
    contents: list[dict[str, Any]] = []
    previous_role: str | None = None

    for message in request.messages:
        for tool_call in message.tool_calls:
            calls_by_id[tool_call.id] = tool_call

        if message.role == "tool":
            part = _function_response(message, calls_by_id)
            # All results of one model turn go into a single "user" content.
            if previous_role == "tool":
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})
        elif message.role == "user":
            contents.append({"role": "user", "parts": [{"text": message.content}]})
        else:
            contents.append({"role": "model", "parts": _model_parts(message)})
        previous_role = message.role

    body: dict[str, object] = {
        "contents": contents,
        "generationConfig": {"maxOutputTokens": request.max_tokens},
    }
    if request.system:
        body["systemInstruction"] = {"parts": [{"text": request.system}]}
    if request.tools:
        body["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "parametersJsonSchema": tool.parameters,
                    }
                    for tool in request.tools
                ]
            }
        ]
    return body


def _model_parts(message: Message) -> list[dict[str, object]]:
    parts: list[dict[str, object]] = []
    signature = message.provider_metadata.get(_SIGNATURE)
    if message.content is not None or signature:
        text_part: dict[str, object] = {"text": message.content or ""}
        if signature:
            text_part[_SIGNATURE] = signature
        parts.append(text_part)
    for call in message.tool_calls:
        function_call: dict[str, object] = {"name": call.name, "args": call.arguments}
        if "gemini_id" in call.provider_metadata:
            function_call["id"] = call.provider_metadata["gemini_id"]
        part: dict[str, object] = {"functionCall": function_call}
        if _SIGNATURE in call.provider_metadata:
            part[_SIGNATURE] = call.provider_metadata[_SIGNATURE]
        parts.append(part)
    return parts


def _function_response(
    message: Message, calls_by_id: dict[str, ToolCall]
) -> dict[str, object]:
    call = calls_by_id[message.tool_call_id or ""]
    key = "error" if message.is_error else "result"
    function_response: dict[str, object] = {
        "name": call.name,
        "response": {key: message.content},
    }
    if "gemini_id" in call.provider_metadata:
        function_response["id"] = call.provider_metadata["gemini_id"]
    return {"functionResponse": function_response}
