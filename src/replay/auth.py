"""Tokens in front of the API and the panel.

REPLAY_API_TOKEN: one shared secret. REPLAY_API_TOKENS: one secret per person,
`alice:<token>,bob:<token>`; the name is who is acting. Either set: every request
needs a token, as `Authorization: Bearer <token>` (the SDK and curl) or as the
password of HTTP Basic auth (a browser asks for it by itself; the user name
typed there is ignored). Neither set: no check, which is right for a process
that only listens on this machine. /healthz stays open so that a container
health check works. REPLAY_PUBLIC_PANEL=1 also opens the read-only panel pages
(GET /panel, /panel/runs/<id>, /panel/diff) for a public demo; nothing else.

These are named secrets, not accounts: no passwords to reset, no roles, no
expiry. What the name buys is a record of who answered an approval, because the
server takes the name from the token and not from what the client says.
"""

import base64
import binascii
import logging
import re
import secrets

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from replay.settings import env

logger = logging.getLogger(__name__)

OPEN_PATHS = frozenset({"/healthz"})
# REPLAY_PUBLIC_PANEL=1 opens exactly these read-only pages, and only for GET and
# HEAD. Every other path, and every other method, still needs a token.
PUBLIC_PANEL = re.compile(
    r"/panel/?|/panel/diff|/panel/runs/[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"
)
SHARED_NAME = "shared"
MIN_TOKEN_LENGTH = 16
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,40}")


def configured_tokens() -> list[tuple[str, str]] | None:
    """(name, token) pairs, or None when no token is configured at all.

    A broken entry is skipped and logged. If entries were configured but none
    is usable the list is empty and nobody gets in: a typo must not open the API.
    """
    shared = env("REPLAY_API_TOKEN", "")
    named = env("REPLAY_API_TOKENS", "")
    if not shared and not named:
        return None
    pairs: list[tuple[str, str]] = []
    if shared:
        pairs.append((SHARED_NAME, shared))
    for entry in filter(None, (part.strip() for part in named.split(","))):
        name, _, token = entry.partition(":")
        if _NAME.fullmatch(name) and len(token) >= MIN_TOKEN_LENGTH:
            pairs.append((name, token))
        else:
            logger.error(
                "REPLAY_API_TOKENS: ignoring an entry (name %r, or a token under "
                "%d characters)",
                name,
                MIN_TOKEN_LENGTH,
            )
    return pairs


def who(given: str, tokens: list[tuple[str, str]]) -> str | None:
    """The name behind a token. Every entry is compared, so timing tells nothing."""
    found: str | None = None
    for name, token in tokens:
        if secrets.compare_digest(given.encode(), token.encode()):
            found = name
    return found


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


def is_public_panel(scope: Scope) -> bool:
    """True for a read-only panel page when the operator has opted in."""
    return (
        env("REPLAY_PUBLIC_PANEL", "") == "1"
        and scope["method"] in ("GET", "HEAD")
        and PUBLIC_PANEL.fullmatch(scope["path"]) is not None
    )


class TokenMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        tokens = configured_tokens()
        if (
            scope["type"] != "http"
            or tokens is None
            or scope["path"] in OPEN_PATHS
            or is_public_panel(scope)
        ):
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        given = presented_token(headers.get(b"authorization", b"").decode("latin-1"))
        name = who(given, tokens)
        if name is not None:
            scope.setdefault("state", {})["user"] = name
            await self.app(scope, receive, send)
            return
        response = PlainTextResponse(
            "A token is needed.",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="replay"'},
        )
        await response(scope, receive, send)
