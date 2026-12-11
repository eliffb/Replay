import base64

import httpx
import pytest
from fastapi import FastAPI, Request

from replay.auth import TokenMiddleware, configured_tokens, presented_token, who


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(TokenMiddleware)

    @app.get("/healthz")
    def healthz() -> str:
        return "ok"

    @app.get("/secret")
    def secret() -> str:
        return "data"

    @app.get("/panel")
    @app.get("/panel/diff")
    @app.get("/panel/runs/{run_id}")
    @app.post("/panel/runs/{run_id}")
    def panel(run_id: str = "") -> str:
        return "page"

    @app.post("/runs")
    def create() -> str:
        return "created"

    return app


async def _get(path: str, **headers: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.get(path, headers=headers)


def _basic(password: str, user: str = "anyone") -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


async def test_no_token_set_means_no_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "")

    assert (await _get("/secret")).status_code == 200


async def test_token_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "s3cret")

    refused = await _get("/secret")
    assert refused.status_code == 401
    assert "Basic" in refused.headers["www-authenticate"]
    assert (await _get("/secret", Authorization="Bearer wrong")).status_code == 401
    assert (await _get("/secret", Authorization=_basic("wrong"))).status_code == 401
    assert (await _get("/secret", Authorization="Basic !!!")).status_code == 401


async def test_bearer_and_basic_both_work(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "s3cret")

    assert (await _get("/secret", Authorization="Bearer s3cret")).status_code == 200
    assert (await _get("/secret", Authorization=_basic("s3cret"))).status_code == 200


async def test_health_check_stays_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "s3cret")

    assert (await _get("/healthz")).status_code == 200


def test_presented_token() -> None:
    assert presented_token("") == ""
    assert presented_token("Bearer abc") == "abc"
    assert presented_token(_basic("pw:with:colons")) == "pw:with:colons"
    assert presented_token("Digest x") == ""


LONG_A = "a" * 20
LONG_B = "b" * 20


def test_named_tokens_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "")
    monkeypatch.setenv("REPLAY_API_TOKENS", f"alice:{LONG_A}, bob:{LONG_B}")

    tokens = configured_tokens()

    assert tokens == [("alice", LONG_A), ("bob", LONG_B)]
    assert who(LONG_B, tokens) == "bob"
    assert who("nope", tokens) is None


def test_no_token_configured_means_no_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "")
    monkeypatch.setenv("REPLAY_API_TOKENS", "")

    assert configured_tokens() is None


def test_a_broken_entry_never_opens_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "")
    monkeypatch.setenv("REPLAY_API_TOKENS", "alice:short,bad name:" + LONG_A)

    assert configured_tokens() == []  # configured, nobody usable: everyone refused


async def test_the_name_reaches_the_route(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "")
    monkeypatch.setenv("REPLAY_API_TOKENS", f"alice:{LONG_A},bob:{LONG_B}")
    app = FastAPI()
    app.add_middleware(TokenMiddleware)

    @app.get("/me")
    def me(request: Request) -> str:
        return str(request.state.user)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        bob = await c.get("/me", headers={"Authorization": f"Bearer {LONG_B}"})
        basic = await c.get("/me", headers={"Authorization": _basic(LONG_A)})
        none = await c.get("/me")

    assert (bob.text, basic.text, none.status_code) == ('"bob"', '"alice"', 401)


_RUN = "/panel/runs/123e4567-e89b-12d3-a456-426614174000"


async def test_public_panel_is_closed_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "s3cret")
    monkeypatch.delenv("REPLAY_PUBLIC_PANEL", raising=False)

    assert (await _get("/panel")).status_code == 401
    assert (await _get(_RUN)).status_code == 401


async def test_public_panel_opens_only_the_read_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "s3cret")
    monkeypatch.setenv("REPLAY_PUBLIC_PANEL", "1")

    for path in ("/panel", "/panel/diff", _RUN):
        assert (await _get(path)).status_code == 200, path
    # The framework redirects /panel/ to /panel: it got past the token check.
    assert (await _get("/panel/")).status_code == 307
    for path in (
        "/secret",
        "/panel/../secret",
        "/panel/runs/not-a-uuid",
        _RUN + "/x",
        "/panelx",
        "/panel%2f..%2fsecret",
    ):
        assert (await _get(path)).status_code in (401, 404), path
    assert (await _get("/secret")).status_code == 401


async def test_public_panel_never_opens_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_API_TOKEN", "s3cret")
    monkeypatch.setenv("REPLAY_PUBLIC_PANEL", "1")
    transport = httpx.ASGITransport(app=_app())

    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        assert (await client.post(_RUN)).status_code == 401
        assert (await client.post("/runs")).status_code == 401
        assert (await client.delete(_RUN)).status_code == 401
