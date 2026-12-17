import asyncio
import logging
import random
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

import jwt
from pydantic import BaseModel

from shard_core.database import database
from shard_core.database.connection import db_conn
from shard_core.database import terminals as db_terminals
from shard_core.settings import settings
from shard_core.data_model.terminal import Terminal

STORE_KEY_JWT_SECRET = "terminal_jwt_secret"
STORE_KEY_PAIRING_CODE = "pairing_code"
MAX_FAILED_ATTEMPTS = 3

# Serialises the read-modify-write of the stored code so concurrent guesses
# cannot each read the same attempt count. Process-local, like the shard's
# single uvicorn worker.
_redeem_lock = asyncio.Lock()

log = logging.getLogger(__name__)


class PairingCode(BaseModel):
    code: str
    created: datetime
    valid_until: datetime


async def make_pairing_code(deadline: int = None):
    now = datetime.now(timezone.utc)
    pairing_code = PairingCode(
        code=("".join(random.choices(string.digits, k=6))),
        created=now,
        valid_until=now + timedelta(seconds=deadline or settings().terminal.pairing_code_deadline),
    )
    async with _redeem_lock:
        await database.set_value(STORE_KEY_PAIRING_CODE, {**pairing_code.model_dump(), "failed_attempts": 0})
    return pairing_code


async def redeem_pairing_code(incoming_code: str):
    """Spend the active pairing code, or raise.

    A wrong guess counts against the active code; the MAX_FAILED_ATTEMPTS-th
    one deletes it, so a guesser gets that many tries per code the owner
    generates. The attempt count is stored with the code and updated under
    _redeem_lock.
    """
    async with _redeem_lock:
        try:
            stored = await database.get_value(STORE_KEY_PAIRING_CODE)
        except KeyError:
            raise InvalidPairingCode("no pairing code was issued yet")
        existing_pairing_code = PairingCode(**stored)
        if not secrets.compare_digest(existing_pairing_code.code.encode(), incoming_code.encode()):
            failed_attempts = stored.get("failed_attempts", 0) + 1
            if failed_attempts >= MAX_FAILED_ATTEMPTS:
                await database.remove_value(STORE_KEY_PAIRING_CODE)
                raise InvalidPairingCode(
                    f"wrong code, {failed_attempts} failed attempt(s) on the active code (code burned)",
                    attempts_remaining=0,
                    burned=True,
                )
            await database.set_value(
                STORE_KEY_PAIRING_CODE,
                {**stored, "failed_attempts": failed_attempts},
            )
            raise InvalidPairingCode(
                f"wrong code, {failed_attempts} failed attempt(s) on the active code (code still active)",
                attempts_remaining=MAX_FAILED_ATTEMPTS - failed_attempts,
            )
        if datetime.now(timezone.utc) > existing_pairing_code.valid_until:
            raise PairingCodeExpired("the active pairing code is expired")
        await database.remove_value(STORE_KEY_PAIRING_CODE)


async def create_terminal_jwt(terminal_id, **kwargs) -> str:
    jwt_secret = await _ensure_jwt_secret()
    payload = {
        "sub": terminal_id,
        "iat": int(datetime.now(timezone.utc).timestamp()),
        **kwargs,
    }
    return jwt.encode(payload, jwt_secret, algorithm="HS256")


class TerminalSession(NamedTuple):
    terminal: Terminal
    # the JWT's `iat`, seconds since the epoch: when this device was paired,
    # which is when the user authenticated on it. See verify_terminal_session.
    paired_at: int


async def verify_terminal_jwt(token: str = None) -> Terminal:
    """Verify the terminal session cookie and return the terminal.

    See verify_terminal_session for the variant that also exposes the pairing
    time."""
    return (await verify_terminal_session(token)).terminal


async def verify_terminal_session(token: str = None) -> TerminalSession:
    """Verify the terminal session cookie and return the terminal together with
    its pairing time (the JWT's `iat`, seconds since the epoch). A token with no
    `iat` is treated as invalid rather than having one fabricated for it.
    """
    if not token:
        raise InvalidJwt("Missing JWT")

    jwt_secret = await _ensure_jwt_secret()

    bearer = "Bearer "
    if token.startswith(bearer):
        token = token[len(bearer) :]

    try:
        decoded_token = jwt.decode(token, jwt_secret, algorithms=["HS256"])
    except jwt.InvalidTokenError as e:
        raise InvalidJwt from e

    paired_at = decoded_token.get("iat")
    if paired_at is None:
        raise InvalidJwt

    async with db_conn() as conn:
        terminal = await db_terminals.get_paired_by_id(conn, decoded_token["sub"])
        if terminal:
            return TerminalSession(Terminal(**terminal), int(paired_at))
        else:
            raise InvalidJwt


async def _ensure_jwt_secret():
    try:
        return await database.get_value(STORE_KEY_JWT_SECRET)
    except KeyError:
        jwt_secret = secrets.token_urlsafe(settings().terminal.jwt_secret_length)
        await database.set_value(STORE_KEY_JWT_SECRET, jwt_secret)
        return jwt_secret


class InvalidPairingCode(Exception):
    def __init__(self, message, *, attempts_remaining: int = None, burned: bool = False):
        super().__init__(message)
        self.attempts_remaining = attempts_remaining
        self.burned = burned


class PairingCodeExpired(Exception):
    pass


class InvalidJwt(Exception):
    pass
