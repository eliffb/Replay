"""The run queue on Redis Streams (ADR-004).

A message only says "run X may need work". It carries no state: the worker
reads everything from Postgres, so a lost, late or repeated message is
harmless. Its optional `traceparent` is for telemetry only.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from redis import Redis
from redis import asyncio as aioredis
from redis.exceptions import ResponseError

STREAM = "replay:runs"
GROUP = "workers"
# Upper bound on the stream length; old entries are trimmed approximately.
MAX_LEN = 100_000


@dataclass(frozen=True)
class Message:
    id: str
    run_id: UUID | None  # None: the message is unreadable
    traceparent: str | None = None


def xadd_all(redis: Redis, messages: Sequence[dict[str, str]]) -> None:
    """Append all messages in one round trip (the publisher's `send`)."""
    pipe = redis.pipeline(transaction=False)
    for fields in messages:
        pipe.xadd(STREAM, fields, maxlen=MAX_LEN, approximate=True)  # type: ignore[arg-type]
    pipe.execute()


async def ensure_group(redis: aioredis.Redis) -> None:
    """Create the consumer group (and the stream) if they do not exist yet."""
    try:
        await redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def _parse(raw: Sequence[tuple[object, dict[object, object]]]) -> list[Message]:
    messages = []
    for message_id, fields in raw:
        try:
            run_id = UUID(_text(fields.get(b"run_id") or fields.get("run_id")))
        except (TypeError, ValueError):
            run_id = None
        try:
            traceparent = _text(
                fields.get(b"traceparent") or fields.get("traceparent")
            )
        except (TypeError, ValueError):
            traceparent = None
        messages.append(
            Message(id=_text(message_id), run_id=run_id, traceparent=traceparent)
        )
    return messages


def _text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode()
    if isinstance(value, str):
        return value
    raise TypeError(f"Unexpected field value {value!r}")


async def read_new(
    redis: aioredis.Redis, consumer: str, block_ms: int, count: int = 1
) -> list[Message]:
    """Messages never delivered to anyone in the group."""
    # The stubs mix the RESP2 and RESP3 shapes; with RESP2 (the default) the
    # answer is [[stream, [(id, fields), ...]]].
    response: Any = await redis.xreadgroup(
        GROUP, consumer, {STREAM: ">"}, count=count, block=block_ms
    )
    if not response:
        return []
    _stream, raw = response[0]
    return _parse(raw)


async def claim_stale(
    redis: aioredis.Redis, consumer: str, min_idle_ms: int, count: int = 1
) -> list[Message]:
    """Messages delivered to a consumer that did not acknowledge them in time,
    usually because it died. They become ours."""
    # RESP2 answer: [next_start_id, [(id, fields), ...], deleted_ids]
    response: Any = await redis.xautoclaim(
        STREAM, GROUP, consumer, min_idle_time=min_idle_ms, start_id="0", count=count
    )
    raw = [entry for entry in response[1] if entry is not None]
    return _parse(raw)


async def ack(redis: aioredis.Redis, message: Message) -> None:
    await redis.xack(STREAM, GROUP, message.id)
