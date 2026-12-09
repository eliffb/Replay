"""Run the agent once and print every event.

Mock (start the server first):  uv run python examples/run_agent.py
Another scenario:               uv run python examples/run_agent.py max_steps
A real model (LLM_PROVIDER and its key in .env or the environment; never send
private data):
    LLM_PROVIDER=anthropic uv run python examples/run_agent.py <model-name>
"""

import argparse
import asyncio
import tempfile
from pathlib import Path

import httpx

from replay.idgen import SystemIdGen
from replay.llm.factory import build_client, http_base_url, provider_name
from replay.tools.builtin import default_registry
from replay.worker.agent_loop import AgentConfig, run_agent


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model", nargs="?", default="single_tool")
    parser.add_argument("--prompt", default="Use the echo tool to say hello.")
    args = parser.parse_args()

    id_gen = SystemIdGen()
    tools = default_registry(Path(tempfile.mkdtemp(prefix="replay-sandbox-")), {})

    provider = provider_name()
    async with httpx.AsyncClient(base_url=http_base_url(provider)) as http:
        llm = build_client(provider, http, id_gen)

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
