"""Named crash points for fault-injection tests.

REPLAY_CRASH_AT=after:LlmRequested makes the process die right there, like
`kill -9`: no cleanup, no `finally` blocks, no commit.
"""

import os


def crash_point(name: str) -> None:
    if os.environ.get("REPLAY_CRASH_AT") == name:
        os._exit(137)
