"""The mock LLM inside the test process: no server, no network."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

from mock_llm.server import create_app
from replay.llm.mock import MockClient


@asynccontextmanager
async def mock_llm_client() -> AsyncIterator[MockClient]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as http:
        yield MockClient(http)
