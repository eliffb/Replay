"""Which model service a process talks to, from the environment.

    LLM_PROVIDER      mock (default), gemini, openai or anthropic
    GEMINI_API_KEY    gemini
    OPENAI_API_KEY    openai (empty for a local server)
    OPENAI_BASE_URL   openai: https://api.openai.com/v1, or e.g. Ollama's
                      http://localhost:11434/v1
    ANTHROPIC_API_KEY anthropic
    REPLAY_LLM_TIMEOUT seconds one request may take (60)

`openai` means "the OpenAI Chat Completions format", which many servers speak.
"""

import httpx

from replay.idgen import IdGen
from replay.llm.anthropic import AnthropicClient
from replay.llm.client import LLMClient
from replay.llm.gemini import GeminiClient
from replay.llm.mock import MockClient
from replay.llm.openai_compat import OPENAI_URL, OpenAIClient
from replay.settings import env

PROVIDERS = ("mock", "gemini", "openai", "anthropic")


class UnknownProviderError(ValueError):
    pass


def provider_name() -> str:
    name = env("LLM_PROVIDER", "mock").strip().lower()
    if name not in PROVIDERS:
        raise UnknownProviderError(
            f"LLM_PROVIDER is {name!r}; it must be one of: {', '.join(PROVIDERS)}"
        )
    return name


def http_base_url(provider: str) -> str:
    """Base URL for the shared HTTP client: only the mock server uses one."""
    return env("LLM_BASE_URL", "http://localhost:8001") if provider == "mock" else ""


def request_timeout() -> float:
    raw = env("REPLAY_LLM_TIMEOUT", "60")
    try:
        seconds = float(raw)
    except ValueError:
        raise ValueError(f"REPLAY_LLM_TIMEOUT is {raw!r}, not a number") from None
    if seconds <= 0:
        raise ValueError("REPLAY_LLM_TIMEOUT must be above 0")
    return seconds


def build_client(provider: str, http: httpx.AsyncClient, id_gen: IdGen) -> LLMClient:
    timeout = request_timeout()
    if provider == "gemini":
        return GeminiClient(env("GEMINI_API_KEY", ""), http, id_gen, timeout)
    if provider == "openai":
        return OpenAIClient(
            env("OPENAI_API_KEY", ""),
            http,
            id_gen,
            env("OPENAI_BASE_URL", OPENAI_URL),
            timeout,
            env("OPENAI_MAX_TOKENS_FIELD", "") or None,
        )
    if provider == "anthropic":
        return AnthropicClient(env("ANTHROPIC_API_KEY", ""), http, timeout=timeout)
    if provider == "mock":
        return MockClient(http)
    raise UnknownProviderError(f"Unknown LLM provider {provider!r}")
