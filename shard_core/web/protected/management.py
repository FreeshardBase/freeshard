import logging

from fastapi import APIRouter, Response, Request

from shard_core.data_model import profile
from shard_core.service import freeshard_controller as mngt_service, portal_controller
from shard_core.web.util import ALL_HTTP_METHODS

log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/management",
)

# The method and path pairs the terminal UIs send to the controller through
# this passthrough; everything else is not lent the shard's signature.
_FORWARDED = {
    ("GET", "api/shards/self/prices"),
    ("POST", "api/shards/self/resize"),
    ("POST", "api/shards/self/resize/cancel"),
    ("POST", "api/shards/self/subscribe"),
}


@router.get("/profile", response_model=profile.Profile)
async def get_profile(refresh: bool = False):
    if refresh:
        p = await portal_controller.refresh_profile()
    else:
        try:
            p = await profile.get_profile()
        except KeyError:
            p = await portal_controller.refresh_profile()
    if p:
        return p
    else:
        return Response(status_code=404, content="profile not found")


@router.api_route("/{rest:path}", methods=ALL_HTTP_METHODS)
async def call_management(rest: str, request: Request):
    if (request.method, rest) not in _FORWARDED:
        return Response(status_code=404)
    body = await request.body()
    response = await mngt_service.call_freeshard_controller(
        rest, request.method, body=body
    )
    return Response(status_code=response.status_code, content=response.content)
