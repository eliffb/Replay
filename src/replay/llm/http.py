"""HTTP plumbing shared by all adapters: send JSON, classify failures."""

import httpx

from replay.llm.errors import (
    LLMAuthError,
    LLMBadRequestError,
    LLMConnectionError,
    LLMInvalidResponseError,
    LLMNotFoundError,
    LLMRateLimitError,
    LLMServerError,
    LLMTimeoutError,
)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


async def post_json(
    client: httpx.AsyncClient,
    url: str,
    body: dict[str, object],
    timeout: float,
    headers: dict[str, str] | None = None,
) -> object:
    try:
        response = await client.post(url, json=body, headers=headers, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise LLMTimeoutError(f"LLM request timed out after {timeout}s") from exc
    except httpx.TransportError as exc:
        raise LLMConnectionError(f"Could not reach the LLM: {exc}") from exc

    status = response.status_code
    if status != 200:
        message = f"LLM returned HTTP {status}: {response.text[:500]}"
        if status == 429:
            raise LLMRateLimitError(message, retry_after=_retry_after(response))
        if status >= 500:
            raise LLMServerError(message)
        if status in (401, 403):
            raise LLMAuthError(message)
        if status == 404:
            raise LLMNotFoundError(message)
        raise LLMBadRequestError(message)

    try:
        return response.json()
    except ValueError as exc:
        raise LLMInvalidResponseError("LLM response is not valid JSON") from exc
