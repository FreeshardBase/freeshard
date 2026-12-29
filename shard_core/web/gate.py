from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from shard_core.service import pairing
from shard_core.service.freeshard_controller import (
    SharedSecretInvalid,
    validate_shared_secret,
)
from shard_core.util.signals import on_terminal_auth

TERMINAL_SCOPE_KEY = "shard_core.terminal"
CONTROLLER_SCOPE_KEY = "shard_core.controller_authenticated"


def _is_under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


class AuthGate:
    """Checks callers of /protected and /management before FastAPI reads the
    request body, so an unauthenticated upload is refused without being parsed.

    A verified terminal or controller is recorded in the ASGI scope; the
    routers' dependencies read it from there and verify on their own when it is
    absent, so a route is checked even if this gate is not in front of it.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] in ("http", "websocket"):
            path = scope["path"]
            connection = HTTPConnection(scope)
            if _is_under(path, "/protected"):
                if not await self._admit_terminal(scope, connection):
                    return await self._refuse(scope, receive, send)
            elif _is_under(path, "/management"):
                if not await self._admit_controller(scope, connection):
                    return await self._refuse(scope, receive, send)
        await self.app(scope, receive, send)

    @staticmethod
    async def _admit_terminal(scope: Scope, connection: HTTPConnection) -> bool:
        try:
            terminal = await pairing.verify_terminal_jwt(
                connection.cookies.get("authorization")
            )
        except pairing.InvalidJwt:
            return False
        scope[TERMINAL_SCOPE_KEY] = terminal
        await on_terminal_auth.send_async(terminal)
        return True

    @staticmethod
    async def _admit_controller(scope: Scope, connection: HTTPConnection) -> bool:
        secret = connection.headers.get("authorization")
        if not secret:
            return False
        try:
            await validate_shared_secret(secret)
        except SharedSecretInvalid:
            return False
        scope[CONTROLLER_SCOPE_KEY] = True
        return True

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "websocket":
            response = WebSocketClose(code=1008)
        else:
            response = Response(status_code=401)
        await response(scope, receive, send)
