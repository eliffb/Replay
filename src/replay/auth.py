"""One shared token in front of the API and the panel.

REPLAY_API_TOKEN set: every request needs it, as `Authorization: Bearer <token>`
(the SDK and curl) or as the password of HTTP Basic auth (a browser asks for it
by itself; the user name is ignored). Not set: no check, which is right for a
process that only listens on this machine. /healthz stays open so that a
container health check works.

This is one secret for everybody, not accounts: it says who may use the engine,
not who did what.
"""

import base64
import binascii
import secrets

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from replay.settings import env

OPEN_PATHS = frozenset({"/healthz"})


def presented_token(header: str) -> str:
    scheme, _, value = header.partition(" ")
    value = value.strip()
    if scheme.lower() == "bearer":
        return value
    if scheme.lower() == "basic":
        try:
            decoded = base64.b64decode(value, validate=True).decode()
        except (binascii.Error, UnicodeDecodeError):
            return ""
        return decoded.partition(":")[2]
    return ""


class TokenMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = env("REPLAY_API_TOKEN", "")
        if scope["type"] != "http" or not token or scope["path"] in OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        given = presented_token(headers.get(b"authorization", b"").decode("latin-1"))
        if secrets.compare_digest(given.encode(), token.encode()):
            await self.app(scope, receive, send)
            return
        response = PlainTextResponse(
            "A token is needed.",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="replay"'},
        )
        await response(scope, receive, send)
