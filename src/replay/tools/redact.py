"""Keep secrets and oversized data out of what is stored about tool calls."""

import re

REDACTED = "[redacted]"
MAX_RESULT_CHARS = 20_000

_SECRET_NAMES = re.compile(
    r"password|passwd|secret|token|api[_-]?key|authorization|cookie", re.IGNORECASE
)
# Shapes of common credentials. A safety net, not a guarantee.
_SECRET_VALUES = re.compile(
    r"\bsk-[A-Za-z0-9_-]{16,}"  # API keys
    r"|\bAKIA[0-9A-Z]{16}\b"  # AWS access key id
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}"  # GitHub tokens
    r"|(?<=Bearer )[A-Za-z0-9._~+/=-]{12,}"
)


# Characters a person cannot see but a model reads: Unicode "tags" can spell
# out hidden instructions, bidi overrides reorder what is shown.
_INVISIBLE = re.compile("[\U000e0000-\U000e007f\u202a-\u202e\u2066-\u2069]")


def redact_arguments(value: object) -> object:
    """A copy with the values of secret-looking names hidden, at any depth."""
    if isinstance(value, dict):
        return {
            key: REDACTED
            if _SECRET_NAMES.search(str(key))
            else redact_arguments(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_arguments(item) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUES.sub(REDACTED, value)
    return value


def clean_result(content: str, limit: int = MAX_RESULT_CHARS) -> str:
    """What the model gets and the log keeps of a tool's output."""
    content = _INVISIBLE.sub("", content)
    # Postgres jsonb cannot store NUL characters.
    content = _SECRET_VALUES.sub(REDACTED, content.replace("\x00", "�"))
    if len(content) <= limit:
        return content
    return content[:limit] + f"\n[cut: {len(content) - limit} more characters]"
