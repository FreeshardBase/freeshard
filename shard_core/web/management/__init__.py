from fastapi import APIRouter, Depends

from . import apps, notify, pairing_code
from ._auth import authenticate_controller

router = APIRouter(
    prefix="/management",
    tags=["/management"],
    dependencies=[Depends(authenticate_controller)],
)

router.include_router(apps.router)
router.include_router(notify.router)
router.include_router(pairing_code.router)
