"""A token bucket in Redis, shared by all workers.

It protects the LLM provider's quota. It is an optimisation, not a safety
rule: without Redis the calls go through and the provider's 429 is handled by
the normal retry.
"""

import asyncio
import logging

from redis import asyncio as aioredis
from redis.exceptions import RedisError

from replay.llm.client import LLMClient
from replay.llm.types import LLMRequest, LLMResponse

logger = logging.getLogger(__name__)

# Refill by the time passed, then take one token. Runs atomically inside Redis
# and uses Redis's clock, so the workers' clocks do not matter.
# Returns "0" when granted, otherwise the seconds until a token is there.
_SCRIPT = """
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local time = redis.call('TIME')
local now = time[1] + time[2] / 1000000
local saved = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = tonumber(saved[1]) or burst
local at = tonumber(saved[2]) or now
tokens = math.min(burst, tokens + math.max(0, now - at) * rate)
local wait = 0
if tokens >= 1 then
    tokens = tokens - 1
else
    wait = (1 - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'at', tostring(now))
redis.call('PEXPIRE', KEYS[1], math.ceil(burst / rate * 1000) + 1000)
return tostring(wait)
"""


class TokenBucket:
    def __init__(
        self, redis: aioredis.Redis, key: str, rate: float, burst: int
    ) -> None:
        if rate <= 0 or burst < 1:
            raise ValueError("rate must be positive and burst at least 1")
        self._script = redis.register_script(_SCRIPT)
        self._key = key
        self._rate = rate
        self._burst = burst

    async def take(self) -> float:
        """0 if a token was taken, else how long to wait before asking again."""
        answer = await self._script(keys=[self._key], args=[self._rate, self._burst])
        return float(answer)


class RateLimitedClient:
    def __init__(self, inner: LLMClient, bucket: TokenBucket) -> None:
        self._inner = inner
        self._bucket = bucket
        self.provider: str = getattr(inner, "provider", "")

    async def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            while (wait := await self._bucket.take()) > 0:
                await asyncio.sleep(wait)
        except RedisError as exc:
            logger.warning("Rate limiter unavailable (%s); not limiting", exc)
        return await self._inner.complete(request)
