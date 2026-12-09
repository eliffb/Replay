import httpx
import pytest

from replay.idgen import FakeIdGen
from replay.llm.anthropic import AnthropicClient
from replay.llm.factory import (
    UnknownProviderError,
    build_client,
    http_base_url,
    provider_name,
    request_timeout,
)
from replay.llm.gemini import GeminiClient
from replay.llm.mock import MockClient
from replay.llm.openai_compat import OpenAIClient


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("mock", "mock"),
        (" Gemini ", "gemini"),
        ("OPENAI", "openai"),
        ("anthropic", "anthropic"),
    ],
)
def test_provider_name_is_normalised(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", raw)

    assert provider_name() == expected


def test_unknown_provider_lists_the_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "cohere")

    with pytest.raises(UnknownProviderError, match="anthropic"):
        provider_name()


def test_only_mock_has_a_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://mock.test")

    assert http_base_url("mock") == "http://mock.test"
    assert http_base_url("gemini") == ""


@pytest.mark.parametrize("raw", ["abc", "0", "-3"])
def test_bad_timeout_is_refused(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("REPLAY_LLM_TIMEOUT", raw)

    with pytest.raises(ValueError, match="REPLAY_LLM_TIMEOUT"):
        request_timeout()


def test_timeout_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_LLM_TIMEOUT", "12.5")

    assert request_timeout() == 12.5


@pytest.mark.parametrize(
    ("provider", "kind"),
    [
        ("mock", MockClient),
        ("gemini", GeminiClient),
        ("openai", OpenAIClient),
        ("anthropic", AnthropicClient),
    ],
)
def test_build_client(
    monkeypatch: pytest.MonkeyPatch, provider: str, kind: type
) -> None:
    monkeypatch.setenv("REPLAY_LLM_TIMEOUT", "30")
    http = httpx.AsyncClient()

    assert isinstance(build_client(provider, http, FakeIdGen()), kind)


def test_build_client_refuses_an_unknown_provider() -> None:
    with pytest.raises(UnknownProviderError):
        build_client("nope", httpx.AsyncClient(), FakeIdGen())
