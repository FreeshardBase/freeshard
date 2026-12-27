from fastapi import Cookie, Depends, HTTPException, WebSocketException, status
from starlette.requests import HTTPConnection

from shard_core.data_model.terminal import Terminal
from shard_core.data_model.user import User
from shard_core.database import users as db_users
from shard_core.database.connection import db_conn
from shard_core.service import pairing
from shard_core.util.signals import on_terminal_auth
from shard_core.web.gate import TERMINAL_SCOPE_KEY


async def authenticate_terminal(
    connection: HTTPConnection, authorization: str | None = Cookie(None)
) -> Terminal:
    """The terminal behind the session cookie of a /protected request.

    Runs as a dependency of the whole /protected router, websocket included, so
    no route under it is reachable without a paired terminal. A handler that
    needs the terminal declares this dependency too; FastAPI resolves it once
    per request, so the cookie is verified once. When shard_core.web.gate.AuthGate
    has already admitted the request, its result is reused.
    """
    if TERMINAL_SCOPE_KEY in connection.scope:
        return connection.scope[TERMINAL_SCOPE_KEY]
    try:
        terminal = await pairing.verify_terminal_jwt(authorization)
    except pairing.InvalidJwt:
        if connection.scope["type"] == "websocket":
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    await on_terminal_auth.send_async(terminal)
    return terminal


async def session_user(terminal: Terminal = Depends(authenticate_terminal)) -> User:
    """The user behind the terminal session a /protected request carries.

    Today every terminal binds to the owner, so this resolves to the owner; once
    members exist each resolves to themselves.

    Shared by every /protected route that needs the acting user, so the mapping
    from terminal to user, and its failure modes, live in exactly one place.
    """
    async with db_conn() as conn:
        user = await db_users.get_by_id(conn, terminal.user_id)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    if user.disabled:
        # authenticated, but not allowed — re-authenticating would not help
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    return user
