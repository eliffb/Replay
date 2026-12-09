"""One tiny request to see that a key and a model name work.

A list of models is not proof: a provider can keep listing a model that new
accounts can no longer use. Only a real request tells.
"""

import time
from dataclasses import dataclass

from replay.llm.client import LLMClient
from replay.llm.types import LLMRequest, Message

PROMPT = "Reply with the single word: ok"


@dataclass(frozen=True)
class CheckResult:
    provider: str
    model: str
    seconds: float
    input_tokens: int
    output_tokens: int
    answer: str


async def check_model(
    client: LLMClient, model: str, prompt: str = PROMPT
) -> CheckResult:
    """Raises a subclass of LLMError with the provider's own message."""
    # Room for a model that thinks before it answers.
    request = LLMRequest(
        model=model,
        max_tokens=512,
        messages=[Message(role="user", content=prompt)],
    )
    started = time.perf_counter()
    response = await client.complete(request)
    return CheckResult(
        provider=getattr(client, "provider", "?"),
        model=model,
        seconds=time.perf_counter() - started,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        answer=(response.content or "").strip(),
    )
