"""Talk to a Replay engine over its HTTP API.

    from replay.sdk import ReplayClient

    with ReplayClient("http://localhost:8000") as client:
        run_id = client.start_run("say hello", agent={"model": "single_tool"})
        run = client.wait(run_id)
        print(run.status, client.state(run_id).output)

`ReplayClient.local()` runs the same API inside this process, straight against
the database, so nothing has to be listening.
"""

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Any, Literal, Self
from uuid import UUID

import httpx
from pydantic import BaseModel, ValidationError

from replay.core.fold import InvalidEventError, RunState
from replay.events import AnyEvent, ApprovalChoice, parse_event
from replay.replay.diff import Diff, compare
from replay.replay.playback import play_back
from replay.replay.recording import Recording
from replay.sdk.rerun import rerun_locally
from replay.settings import env
from replay.state_machine import RunStatus
from replay.tools.registry import SideEffect
from replay.worker.agent_loop import AgentConfig

RunId = UUID | str
Mode = Literal["playback", "reexecute", "live"]

_SETTLED = (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.DEAD)


class ApiError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code


class NotFoundError(ApiError):
    pass


class ConflictError(ApiError):
    """The run is not in a state that allows this."""


class Run(BaseModel):
    id: UUID
    status: RunStatus
    agent_def: dict[str, object]
    input: dict[str, object] | None
    last_seq: int
    created_at: datetime
    updated_at: datetime


class ToolCallState(BaseModel):
    tool: str
    status: str
    attempt: int


class State(BaseModel):
    status: RunStatus
    step_no: int
    total_tokens: int
    output: str | None
    error_class: str | None
    error_message: str | None = None  # an API from before week 13 has none
    attempts: int
    retry_at: datetime | None
    tool_calls: list[ToolCallState]


class _InProcess(httpx.BaseTransport):
    """Hand a request to an ASGI app without a server or a socket."""

    def __init__(self, app: Any) -> None:
        self._asgi = httpx.ASGITransport(app, raise_app_exceptions=False)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def send() -> httpx.Response:
            response = await self._asgi.handle_async_request(request)
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                content=await response.aread(),
            )

        return asyncio.run(send())


@dataclass(frozen=True)
class Replay:
    """What `replay()` found. Which fields are set depends on the mode."""

    mode: Mode
    state: RunState | None = None  # playback: the state reached again
    diff: Diff | None = None  # reexecute: old against new behaviour
    stopped: str | None = None  # reexecute: why it could not go on
    run_id: str | None = None  # live: the new run


class ReplayClient:
    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        *,
        timeout: float = 10.0,
        http: httpx.Client | None = None,
    ) -> None:
        token = env("REPLAY_API_TOKEN", "")
        self._http = http or httpx.Client(
            base_url=base_url,
            timeout=timeout,
            headers={"Authorization": f"Bearer {token}"} if token else {},
        )
        self._local = False

    @classmethod
    def local(cls) -> Self:
        """The API in this process; it uses DATABASE_URL.

        Not for use inside a running event loop.
        """
        from fastapi import FastAPI

        from replay.routes import router

        app = FastAPI()
        app.include_router(router)
        transport = _InProcess(app)
        client = cls(http=httpx.Client(transport=transport, base_url="http://local"))
        client._local = True
        return client

    @classmethod
    def from_env(cls) -> Self:
        """REPLAY_API_URL if set, otherwise local."""
        url = env("REPLAY_API_URL", "")
        return cls(url) if url else cls.local()

    def close(self) -> None:
        self._http.close()
        if self._local:
            from replay.routes import close_pool

            close_pool()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._http.request(method, path, **kwargs)
        if response.is_success:
            return response.json()
        try:
            detail = str(response.json()["detail"])
        except (ValueError, KeyError, TypeError):
            detail = response.text or response.reason_phrase
        kind = {404: NotFoundError, 409: ConflictError}.get(
            response.status_code, ApiError
        )
        raise kind(response.status_code, detail)

    # Runs ---------------------------------------------------------------------

    def start_run(
        self, prompt: str, agent: AgentConfig | dict[str, object]
    ) -> str:
        """Queue a run and return its id. A worker executes it."""
        definition = (
            agent.model_dump(mode="json")
            if isinstance(agent, AgentConfig)
            else agent
        )
        body = {"agent_def": definition, "input": {"prompt": prompt}}
        return str(self._call("POST", "/runs", json=body)["id"])

    def get_run(self, run_id: RunId) -> Run:
        return Run.model_validate(self._call("GET", f"/runs/{run_id}"))

    def list_runs(self, limit: int = 20) -> list[Run]:
        rows = self._call("GET", "/runs", params={"limit": limit})
        return [Run.model_validate(row) for row in rows]

    def state(self, run_id: RunId) -> State:
        return State.model_validate(self._call("GET", f"/runs/{run_id}/state"))

    def events(self, run_id: RunId) -> list[AnyEvent]:
        rows = self._call("GET", f"/runs/{run_id}/events")
        try:
            return [parse_event(row["payload"]) for row in rows]
        except ValidationError as exc:
            raise InvalidEventError(f"Unreadable event in run {run_id}") from exc

    def wait(
        self, run_id: RunId, timeout: float = 60.0, poll_seconds: float = 0.2
    ) -> Run:
        """Until the run ends or waits for a person; check `.status`."""
        deadline = time.monotonic() + timeout
        while True:
            run = self.get_run(run_id)
            if run.status in _SETTLED or run.status is RunStatus.WAITING_APPROVAL:
                return run
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Run {run_id} is still {run.status.value}")
            time.sleep(poll_seconds)

    # People -------------------------------------------------------------------

    def approvals(
        self, run_id: RunId | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Open questions: of one run, or all of them."""
        path = f"/runs/{run_id}/approvals" if run_id else "/approvals"
        rows: list[dict[str, Any]] = self._call(
            "GET", path, params={"limit": limit}
        )
        return rows

    def decide(
        self,
        run_id: RunId,
        decision: ApprovalChoice,
        by: str,
        comment: str = "",
    ) -> None:
        """Answer the run's open question: approve, reject or mark_done."""
        waiting = self.approvals(run_id)
        if not waiting:
            raise ConflictError(409, f"Run {run_id} is not waiting for approval")
        body = {
            "tool_call_id": waiting[0]["tool_call_id"],
            "decision": decision,
            "decided_by": by,
            "comment": comment,
        }
        self._call("POST", f"/runs/{run_id}/approvals", json=body)

    def dead_letters(self, limit: int = 50) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = self._call(
            "GET", "/dlq", params={"limit": limit}
        )
        return rows

    def requeue(self, run_id: RunId) -> None:
        self._call("POST", f"/runs/{run_id}/requeue")

    # Replay -------------------------------------------------------------------

    def recording(self, run_id: RunId) -> Recording:
        return Recording(
            agent_def=self.get_run(run_id).agent_def, events=self.events(run_id)
        )

    def replay(
        self,
        source: RunId | Recording,
        mode: Mode = "playback",
        agent: AgentConfig | None = None,
    ) -> Replay:
        """Replay a run (an id, or a recording).

        playback: the same events again, offline; raises DivergenceError.
        reexecute: a new agent version on the recorded tool results; the model
        is called from this process, no tool is run.
        live: queue a new run; whatever writes waits for approval.

        Not for use inside a running event loop.
        """
        recording = (
            source if isinstance(source, Recording) else self.recording(source)
        )
        if mode == "playback":
            return Replay(mode, state=asyncio.run(play_back(recording)))
        config = agent or recording.config()
        if mode == "reexecute":
            result = asyncio.run(rerun_locally(recording, config))
            return Replay(
                mode,
                diff=compare(recording.events, result.events),
                stopped=result.stopped,
            )
        if mode == "live":
            # Anything that writes waits for a person, whatever the original said.
            risks = {*config.approval_risks, SideEffect.WRITE, SideEffect.DESTRUCTIVE}
            config = config.model_copy(update={"approval_risks": sorted(risks)})
            prompt = str((recording.created.input or {}).get("prompt", ""))
            return Replay(mode, run_id=self.start_run(prompt, config))
        raise ValueError(f"Unknown mode: {mode}")
