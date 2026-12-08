"""Named crash points for fault-injection tests.

REPLAY_CRASH_AT=after:LlmRequested makes the process die right there, like
`kill -9`: no cleanup, no `finally` blocks, no commit.

REPLAY_SLOW_AT=after:side-effect with REPLAY_SLOW_SECONDS holds that moment
open, so that a chaos test can kill the process inside it.
"""

import asyncio
import os


def crash_point(name: str) -> None:
    if os.environ.get("REPLAY_CRASH_AT") == name:
        os._exit(137)


async def slow_point(name: str) -> None:
    if os.environ.get("REPLAY_SLOW_AT") == name:
        await asyncio.sleep(float(os.environ.get("REPLAY_SLOW_SECONDS", "1")))
