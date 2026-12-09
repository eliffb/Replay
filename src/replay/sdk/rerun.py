"""Re-execution with the model and tool declarations a worker would use."""

from pathlib import Path

import httpx

from replay.idgen import SystemIdGen
from replay.llm.factory import build_client, http_base_url, provider_name
from replay.replay.recording import Recording
from replay.replay.reexecute import Reexecution, reexecute
from replay.settings import env
from replay.tools.builtin import default_registry
from replay.tools.mcp import load_config, register_mcp_tools
from replay.worker.agent_loop import AgentConfig


async def rerun_locally(recording: Recording, config: AgentConfig) -> Reexecution:
    tools = default_registry(Path(env("REPLAY_SANDBOX", ".sandbox")), {})
    if mcp_config := env("REPLAY_MCP_CONFIG", ""):
        await register_mcp_tools(tools, load_config(Path(mcp_config)))
    provider = provider_name()
    async with httpx.AsyncClient(base_url=http_base_url(provider)) as http:
        llm = build_client(provider, http, SystemIdGen())
        return await reexecute(recording, llm, config, tools)
