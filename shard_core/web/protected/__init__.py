from fastapi import APIRouter, Depends

from . import (
    apps,
    backup,
    feedback,
    identities,
    peers,
    preferences,
    terminals,
    help,
    management,
    settings,
    stats,
    users,
    ws,
)
from ._auth import authenticate_terminal

router = APIRouter(
    prefix="/protected",
    tags=["/protected"],
    dependencies=[Depends(authenticate_terminal)],
)

router.include_router(apps.router)
router.include_router(backup.router)
router.include_router(feedback.router)
router.include_router(identities.router)
router.include_router(peers.router)
router.include_router(preferences.router)
router.include_router(terminals.router)
router.include_router(help.router)
router.include_router(management.router)
router.include_router(settings.router)
router.include_router(stats.router)
router.include_router(users.router)
router.include_router(ws.router)
