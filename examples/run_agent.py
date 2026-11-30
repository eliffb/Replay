"""Run the agent once and print every event.

Mock (start the server first):  uv run python examples/run_agent.py
Another scenario:               uv run python examples/run_agent.py max_steps
Real Gemini (needs the GEMINI_API_KEY env var; never send private data):
    uv run python examples/run_agent.py <gemini-model-name> --gemini
"""

import argparse
import asyncio
import os
import tempfile
from pathlib import Path

import httpx

from replay.idgen import SystemIdGen
from replay.llm.client import LLMClient
from replay.llm.gemini import GeminiClient
from replay.llm.mock import MockClient
from replay.tools.builtin import default_registry
from replay.worker.agent_loop import AgentConfig, run_agent

MOCK_URL = "http://localhost:8001"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model", nargs="?", default="single_tool")
    parser.add_argument("--prompt", default="Use the echo tool to say hello.")
    parser.add_argument("--gemini", action="store_true")
    args = parser.parse_args()

    id_gen = SystemIdGen()
    tools = default_registry(Path(tempfile.mkdtemp(prefix="replay-sandbox-")), {})

    async with httpx.AsyncClient(base_url="" if args.gemini else MOCK_URL) as http:
        llm: LLMClient
        if args.gemini:
            llm = GeminiClient(os.environ["GEMINI_API_KEY"], http, id_gen)
        else:
            llm = MockClient(http)

        result = await run_agent(
            id_gen.new_id(),
            args.prompt,
            llm,
            tools,
            AgentConfig(model=args.model, max_steps=5),
        )

    for number, event in enumerate(result.events, start=1):
        print(number, event.model_dump_json(exclude={"run_id", "request"}))
    print(f"\nstatus={result.status} tokens={result.total_tokens}")
    print(f"output={result.output} error={result.error_class}")


if __name__ == "__main__":
    asyncio.run(main())
