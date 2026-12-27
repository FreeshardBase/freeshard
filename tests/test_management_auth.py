import pytest
from httpx import AsyncClient

from shard_core.database import database
from shard_core.service import freeshard_controller
from shard_core.service.freeshard_controller import (
    STORE_KEY_FREESHARD_CONTROLLER_SHARED_KEY,
)
from tests.conftest import CONTROLLER_AUTH


async def test_refresh_shared_secret(app_client: AsyncClient, requests_mock):
    with pytest.raises(KeyError):
        await database.get_value(STORE_KEY_FREESHARD_CONTROLLER_SHARED_KEY)

    await freeshard_controller.refresh_shared_secret()

    assert await database.get_value(STORE_KEY_FREESHARD_CONTROLLER_SHARED_KEY)


async def test_management_call_succeeds_with_shared_secret(
    app_client: AsyncClient, requests_mock
):
    response = await app_client.get("management/pairing_code", headers=CONTROLLER_AUTH)
    response.raise_for_status()


async def test_management_call_fails_with_wrong_shared_secret(
    app_client: AsyncClient, requests_mock
):
    response = await app_client.get(
        "management/pairing_code", headers={"authorization": "failingSecret"}
    )
    assert response.status_code == 401


async def test_management_call_fails_without_shared_secret(
    app_client: AsyncClient, requests_mock
):
    response = await app_client.get("management/pairing_code")
    assert response.status_code == 401


async def test_authenticate_management_route_is_gone(
    app_client: AsyncClient, requests_mock
):
    response = await app_client.get(
        "internal/authenticate_management", headers=CONTROLLER_AUTH
    )
    assert response.status_code == 404
