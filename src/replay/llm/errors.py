"""LLM errors, split by whether trying the same request again can help."""


class LLMError(Exception):
    retryable: bool = False


class RetryableLLMError(LLMError):
    retryable = True


class LLMTimeoutError(RetryableLLMError):
    pass


class LLMConnectionError(RetryableLLMError):
    pass


class LLMRateLimitError(RetryableLLMError):
    """HTTP 429."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LLMServerError(RetryableLLMError):
    """HTTP 5xx."""


class NonRetryableLLMError(LLMError):
    pass


class LLMBadRequestError(NonRetryableLLMError):
    """HTTP 4xx other than 429: the request itself is wrong."""


class LLMAuthError(NonRetryableLLMError):
    """HTTP 401/403."""


class LLMInvalidResponseError(NonRetryableLLMError):
    """The provider answered with something we cannot understand."""
