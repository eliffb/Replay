"""When to try again: exponential backoff with full jitter.

The chosen time is recorded in a RetryScheduled event, so the randomness never
has to be repeated during a replay.
"""

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from replay.clock import Clock, SystemClock


def backoff_seconds(
    attempt: int, base: float, cap: float, rng: random.Random
) -> float:
    """Full jitter: anywhere between 0 and base * 2^(attempt-1), at most cap.

    Many runs that failed together therefore do not come back together.
    """
    ceiling = min(cap, base * 2.0 ** min(attempt - 1, 60))
    return rng.uniform(0, ceiling)


@dataclass
class RetryPolicy:
    clock: Clock = field(default_factory=SystemClock)
    rng: random.Random = field(default_factory=random.Random)

    def retry_at(
        self,
        attempt: int,
        base: float,
        cap: float,
        retry_after: float | None = None,
    ) -> datetime:
        delay = backoff_seconds(attempt, base, cap, self.rng)
        if retry_after is not None:
            # The server said when; never come back earlier than that.
            delay = max(delay, retry_after)
        return self.clock.now() + timedelta(seconds=delay)
