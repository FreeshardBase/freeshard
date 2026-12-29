from fastapi import Header, HTTPException, status

from starlette.requests import HTTPConnection

from shard_core.service.freeshard_controller import (
    SharedSecretInvalid,
    validate_shared_secret,
)
from shard_core.web.gate import CONTROLLER_SCOPE_KEY


async def authenticate_controller(
    connection: HTTPConnection, authorization: str | None = Header(None)
):
    """Admit only a caller that presents the controller's shared secret.

    Runs as a dependency of the whole /management router.
    """
    if connection.scope.get(CONTROLLER_SCOPE_KEY):
        return
    if not authorization:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    try:
        await validate_shared_secret(authorization)
    except SharedSecretInvalid:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
