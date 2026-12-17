import logging

from fastapi import APIRouter, HTTPException, status, Response

from shard_core.database.connection import db_conn
from shard_core.database import terminals as db_terminals
from shard_core.database import identities as db_identities
from shard_core.database import users as db_users
from shard_core.data_model.identity import Identity
from shard_core.data_model.terminal import Terminal, InputTerminal
from shard_core.service import pairing
from shard_core.util.misc import SlidingWindow
from shard_core.util.signals import (
    async_on_first_terminal_add,
    on_terminals_update,
    on_terminal_add,
)

log = logging.getLogger(__name__)

# Shard-wide cap on failed redemptions, across codes: burning a code after a few
# failures bounds guesses per code, this bounds how fast new codes can be probed.
_failed_redemptions = SlidingWindow(limit=10, window=60)

router = APIRouter(
    prefix="/pair",
)


@router.post("/terminal", status_code=status.HTTP_201_CREATED)
async def add_terminal(code: str, terminal: InputTerminal, response: Response):
    if _failed_redemptions.exhausted():
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS)
    try:
        await pairing.redeem_pairing_code(code)
    except pairing.PairingCodeExpired as e:
        log.info(e)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            detail="This pairing code has expired. Generate a new code on your shard and try again.",
        ) from e
    except pairing.InvalidPairingCode as e:
        _failed_redemptions.try_acquire()
        log.info(e)
        if e.burned:
            detail = "This pairing code is no longer valid. Generate a new code on your shard and try again."
        elif e.attempts_remaining is not None:
            detail = f"This pairing code is not valid. {e.attempts_remaining} attempt(s) left before it is invalidated."
        else:
            detail = "This pairing code is not valid."
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=detail) from e

    async with db_conn() as conn:
        # the owner user always exists here — created at startup, before pairing
        owner = await db_users.get_owner(conn)
        new_terminal = Terminal.create(terminal.name, user_id=owner.id)
        await db_terminals.insert(conn, new_terminal.model_dump())
        is_first_terminal = await db_terminals.count_paired(conn) == 1

    async with db_conn() as conn:
        default_row = await db_identities.get_default(conn)
    default_identity = Identity(**default_row)

    jwt = await pairing.create_terminal_jwt(new_terminal.id)
    response.set_cookie(
        "authorization",
        jwt,
        domain=default_identity.domain,
        secure=True,
        httponly=True,
        expires=60 * 60 * 24 * 356 * 10,
    )

    await on_terminals_update.send_async()
    on_terminal_add.send(new_terminal)
    if is_first_terminal:
        await async_on_first_terminal_add.send_async(new_terminal)

    log.info(f"added {new_terminal}")
