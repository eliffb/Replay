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


class LLMNotFoundError(LLMBadRequestError):
    """HTTP 404: the model (or the address) does not exist for this key.

    Providers retire models and keep listing them; only a real request tells.
    """


class LLMAuthError(NonRetryableLLMError):
    """HTTP 401/403, or what a provider says with another code about a bad key."""


class LLMQuotaError(NonRetryableLLMError):
    """The account has no credit or quota left.

    Some providers answer this with HTTP 429, like a rate limit, but waiting
    does not help: someone has to add credit.
    """


class LLMInvalidResponseError(NonRetryableLLMError):
    """The provider answered with something we cannot understand."""
