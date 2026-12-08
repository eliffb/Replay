"""A fake LLM: replays scripted YAML scenarios, with optional delays and errors.

The request's `model` field picks the scenario file. The turn is derived from
the request (number of assistant messages), so the server keeps no
conversation state: resending the same request gives the same turn.
"""

import asyncio
import math
import os
import random
from pathlib import Path
from typing import Literal, Self

import yaml
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from replay.llm.types import LLMRequest, LLMResponse, ToolCall, Usage

SCENARIOS_DIR = Path(__file__).parent / "scenarios"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Latency(_Strict):
    distribution: Literal["fixed", "uniform", "lognormal"] = "fixed"
    ms: float = Field(default=0, ge=0)  # fixed value, or lognormal median
    min_ms: float = Field(default=0, ge=0)
    max_ms: float = Field(default=0, ge=0)
    sigma: float = Field(default=0.5, ge=0)

    def sample_seconds(self, rng: random.Random) -> float:
        if self.distribution == "uniform":
            return rng.uniform(self.min_ms, self.max_ms) / 1000
        if self.distribution == "lognormal" and self.ms > 0:
            return rng.lognormvariate(math.log(self.ms), self.sigma) / 1000
        return self.ms / 1000


class Errors(_Strict):
    """Probabilities (0..1) of failing a request."""

    rate_429: float = Field(default=0, ge=0, le=1)
    rate_500: float = Field(default=0, ge=0, le=1)
    rate_timeout: float = Field(default=0, ge=0, le=1)
    timeout_s: float = Field(default=60, ge=0)


class Turn(_Strict):
    content: str | None = None
    tool_calls: list[dict[str, object]] = Field(default_factory=list)
    # Scripted failure for this turn, for deterministic tests.
    error: Literal[429, 500] | None = None
    input_tokens: int = Field(default=100, ge=0)
    output_tokens: int = Field(default=20, ge=0)


class Variant(_Strict):
    """Another behaviour when the system prompt or the first user message
    contains some text, to stand in for a model that reacts to what it reads."""

    system_contains: str | None = Field(default=None, min_length=1)
    user_contains: str | None = Field(default=None, min_length=1)
    turns: list[Turn] = Field(min_length=1)

    @model_validator(mode="after")
    def needs_a_condition(self) -> Self:
        if self.system_contains is None and self.user_contains is None:
            raise ValueError("A variant needs system_contains or user_contains")
        return self

    def matches(self, request: LLMRequest) -> bool:
        asked = next((m.content for m in request.messages if m.role == "user"), "")
        return (
            self.system_contains is None
            or self.system_contains in (request.system or "")
        ) and (self.user_contains is None or self.user_contains in (asked or ""))


class Scenario(_Strict):
    turns: list[Turn] = Field(min_length=1)
    variants: list[Variant] = Field(default_factory=list)
    repeat_last: bool = False
    latency: Latency = Field(default_factory=Latency)
    errors: Errors = Field(default_factory=Errors)
    # Extra characters appended to text answers, to simulate large responses.
    pad_content_chars: int = Field(default=0, ge=0)


def load_scenarios(directory: Path) -> dict[str, Scenario]:
    return {
        path.stem: Scenario.model_validate(
            yaml.safe_load(path.read_text(encoding="utf-8"))
        )
        for path in sorted(directory.glob("*.yaml"))
    }


def build_response(scenario: Scenario, turn: Turn, index: int) -> LLMResponse:
    # Default ids include the turn number, so repeated turns stay unique.
    calls = [
        ToolCall.model_validate({"id": f"call_{index + 1}_{n}", **call})
        for n, call in enumerate(turn.tool_calls, start=1)
    ]
    content = turn.content
    if content is not None:
        content += "x" * scenario.pad_content_chars
    return LLMResponse(
        stop_reason="tool_use" if calls else "end_turn",
        content=content,
        tool_calls=calls,
        usage=Usage(
            input_tokens=turn.input_tokens, output_tokens=turn.output_tokens
        ),
    )


def create_app(scenarios_dir: Path = SCENARIOS_DIR, seed: int | None = None) -> FastAPI:
    scenarios = load_scenarios(scenarios_dir)
    rng = random.Random(seed)
    app = FastAPI(title="Mock LLM")

    @app.post("/v1/generate")
    async def generate(request: LLMRequest) -> LLMResponse:
        scenario = scenarios.get(request.model)
        if scenario is None:
            raise HTTPException(404, f"Unknown scenario: {request.model}")

        await asyncio.sleep(scenario.latency.sample_seconds(rng))

        errors = scenario.errors
        roll = rng.random()
        if roll < errors.rate_429:
            raise HTTPException(429, "Rate limited", headers={"Retry-After": "1"})
        if roll < errors.rate_429 + errors.rate_500:
            raise HTTPException(500, "Injected server error")
        if roll < errors.rate_429 + errors.rate_500 + errors.rate_timeout:
            # Answer too late; the client is expected to give up first.
            await asyncio.sleep(errors.timeout_s)
            raise HTTPException(504, "Injected timeout")

        turns = next(
            (v.turns for v in scenario.variants if v.matches(request)),
            scenario.turns,
        )
        index = sum(1 for m in request.messages if m.role == "assistant")
        if index < len(turns):
            turn = turns[index]
        elif scenario.repeat_last:
            turn = turns[-1]
        else:
            raise HTTPException(400, f"Scenario has no turn {index + 1}")

        if turn.error is not None:
            raise HTTPException(turn.error, "Scripted error")
        return build_response(scenario, turn, index)

    return app


_seed = os.environ.get("MOCK_SEED")
app = create_app(seed=int(_seed) if _seed else None)
