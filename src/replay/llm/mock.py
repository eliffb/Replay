"""Client for the mock LLM server, which speaks our own format."""

import httpx
from pydantic import ValidationError

from replay.llm.errors import LLMInvalidResponseError
from replay.llm.http import post_json
from replay.llm.types import LLMRequest, LLMResponse


class MockClient:
    provider = "mock"

    def __init__(self, http: httpx.AsyncClient, timeout: float = 30.0) -> None:
        # The caller owns `http` (base_url, connection pool, closing).
        self._http = http
        self._timeout = timeout

    async def complete(self, request: LLMRequest) -> LLMResponse:
        data = await post_json(
            self._http,
            "/v1/generate",
            request.model_dump(mode="json"),
            self._timeout,
        )
        try:
            return LLMResponse.model_validate(data)
        except ValidationError as exc:
            raise LLMInvalidResponseError(f"Unexpected response: {exc}") from exc
