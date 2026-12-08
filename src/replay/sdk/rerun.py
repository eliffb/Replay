"""Re-execution with the model and tool declarations a worker would use."""

from pathlib import Path

import httpx

from replay.idgen import SystemIdGen
from replay.llm.client import LLMClient
from replay.llm.gemini import GeminiClient
from replay.llm.mock import MockClient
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
    gemini = env("LLM_PROVIDER", "mock") == "gemini"
    base_url = "" if gemini else env("LLM_BASE_URL", "http://localhost:8001")
    async with httpx.AsyncClient(base_url=base_url) as http:
        llm: LLMClient = (
            GeminiClient(env("GEMINI_API_KEY", ""), http, SystemIdGen())
            if gemini
            else MockClient(http)
        )
        return await reexecute(recording, llm, config, tools)
