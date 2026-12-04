import datetime

import pytest
from fastapi import status
from httpx import AsyncClient

from shard_core.data_model.app_meta import InstallationReason, InstalledApp, Status
from shard_core.database import installed_apps as db_installed_apps
from shard_core.database.connection import db_conn

pytest_plugins = ("pytest_asyncio",)
pytestmark = pytest.mark.asyncio


async def _insert_app(name: str):
    async with db_conn() as conn:
        await db_installed_apps.insert(
            conn,
            InstalledApp(
                name=name,
                installation_reason=InstallationReason.CUSTOM,
                status=Status.STOPPED,
            ).model_dump(),
        )


async def _set_installed_at(name: str, installed_at: datetime.datetime):
    async with db_conn() as conn:
        await conn.execute(
            "UPDATE installed_apps SET installed_at = %s WHERE name = %s",
            (installed_at, name),
        )


async def _names_in_order() -> list[str]:
    async with db_conn() as conn:
        return [row["name"] for row in await db_installed_apps.get_all(conn)]


async def test_insert_populates_installed_at(db):
    await _insert_app("solo")

    async with db_conn() as conn:
        row = await db_installed_apps.get_by_name(conn, "solo")

    assert isinstance(row["installed_at"], datetime.datetime)


async def test_get_all_orders_by_install_time_oldest_first(db):
    base = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
    # Insertion order, name order and install-time order are all different, so
    # a correct result can only come from ordering on installed_at.
    await _insert_app("banana")
    await _insert_app("apple")
    await _insert_app("cherry")
    await _set_installed_at("banana", base + datetime.timedelta(minutes=2))
    await _set_installed_at("apple", base + datetime.timedelta(minutes=3))
    await _set_installed_at("cherry", base + datetime.timedelta(minutes=1))

    assert await _names_in_order() == ["cherry", "banana", "apple"]


async def test_get_all_breaks_install_time_ties_by_name(db):
    same_time = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
    await _insert_app("zebra")
    await _insert_app("alpha")
    await _set_installed_at("zebra", same_time)
    await _set_installed_at("alpha", same_time)

    assert await _names_in_order() == ["alpha", "zebra"]


async def test_list_endpoint_exposes_installed_at_in_install_order(
    app_client: AsyncClient,
):
    base = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
    await _insert_app("second")
    await _insert_app("first")
    await _set_installed_at("second", base + datetime.timedelta(minutes=2))
    await _set_installed_at("first", base + datetime.timedelta(minutes=1))

    response = await app_client.get("protected/apps")

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert [app["name"] for app in body] == ["first", "second"]
    assert all(app["installed_at"] is not None for app in body)
