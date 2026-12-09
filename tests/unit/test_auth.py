import base64

import httpx
import pytest
from fastapi import FastAPI

from replay.auth import TokenMiddleware, presented_token


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(TokenMiddleware)

    @app.get("/healthz")
    def healthz() -> str:
        return "ok"

    @app.get("/secret")
    def secret() -> str:
        return "data"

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
