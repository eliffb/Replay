from typing import Protocol

from replay.llm.types import LLMRequest, LLMResponse


class LLMClient(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Send one request. Raises a subclass of LLMError on failure."""
        ...
