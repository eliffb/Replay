import json
import logging
import sys

from replay.logging import JsonFormatter


def test_exception_details_are_logged() -> None:
    try:
        raise ValueError("the reason")
    except ValueError:
        record = logging.LogRecord(
            "t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info()
        )

    data = json.loads(JsonFormatter().format(record))

    assert data["message"] == "failed"
    assert "ValueError: the reason" in data["exception"]
