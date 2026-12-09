import httpx
import pytest

from replay.idgen import FakeIdGen
from replay.llm.check import check_model
from replay.llm.errors import LLMNotFoundError
from replay.llm.gemini import GeminiClient


def _client(handler: object) -> GeminiClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return GeminiClient("k", http, FakeIdGen())


async def test_check_model_reports_answer_and_usage() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"role": "model", "parts": [{"text": " ok \n"}]},
                    }
                ],
                "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 1},
            },
        )

    result = await check_model(_client(handler), "some-model")

    assert result.answer == "ok"
    assert (result.input_tokens, result.output_tokens) == (5, 1)
    assert result.model == "some-model"


async def test_check_model_lets_the_provider_error_through() -> None:
    client = _client(lambda _: httpx.Response(404, json={"error": {"message": "gone"}}))

    with pytest.raises(LLMNotFoundError):
        await check_model(client, "old-model")
