"""/protected and /management reject callers without a valid credential."""

import json
import re

import pytest
import responses
from fastapi import WebSocketException
from httpx import AsyncClient
from starlette.requests import HTTPConnection, Request
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from shard_core import app_factory
from shard_core.database import database
from shard_core.database import terminals as db_terminals
from shard_core.database.connection import db_conn
from shard_core.service import backup
from shard_core.settings import settings
from shard_core.web import management, protected
from shard_core.web.management._auth import authenticate_controller
from shard_core.web.protected._auth import authenticate_terminal
from tests.conftest import CONTROLLER_AUTH
from tests.util import pair_new_terminal

pytestmark = pytest.mark.anonymous

PROTECTED_READ_ROUTES = [
    "protected/apps",
    "protected/terminals",
    "protected/identities/default",
    "protected/backup/info",
    "protected/backup/passphrase",
    "protected/users/me",
    "protected/preferences",
    "protected/settings",
    "protected/management/profile",
    "protected/management/api/shards/self/prices",
]


@pytest.mark.parametrize("path", PROTECTED_READ_ROUTES)
async def test_protected_route_without_a_session_is_rejected(
    app_client: AsyncClient, path
):
    response = await app_client.get(path)

    assert response.status_code == 401


async def test_protected_write_without_a_session_is_rejected(app_client: AsyncClient):
    response = await app_client.post("protected/backup/start")

    assert response.status_code == 401


async def test_protected_route_with_a_tampered_session_is_rejected(
    app_client: AsyncClient,
):
    response = await pair_new_terminal(app_client)
    app_client.cookies.set(
        "authorization",
        response.cookies["authorization"][:-1],
        domain=app_client.base_url.host,
    )

    assert (await app_client.get("protected/terminals")).status_code == 401


async def test_protected_route_with_a_session_is_admitted(app_client: AsyncClient):
    await pair_new_terminal(app_client, "T1")

    response = await app_client.get("protected/terminals")

    assert response.status_code == 200
    assert [t["name"] for t in response.json()] == ["T1"]


async def test_unpairing_ends_the_session_on_the_next_protected_request(
    app_client: AsyncClient,
):
    await pair_new_terminal(app_client, "T1")
    await pair_new_terminal(app_client, "T2")
    async with db_conn() as conn:
        t2 = await db_terminals.get_paired_by_name(conn, "T2")
    assert (await app_client.get("protected/terminals")).status_code == 200

    response = await app_client.delete(f"protected/terminals/id/{t2['id']}")
    assert response.status_code == 204

    assert (await app_client.get("protected/terminals")).status_code == 401


async def test_protected_request_records_the_terminal_connection(
    app_client: AsyncClient,
):
    await pair_new_terminal(app_client, "T1")
    async with db_conn() as conn:
        terminal = await db_terminals.get_paired_by_name(conn, "T1")
        await db_terminals.update_paired(
            conn, terminal["id"], {"last_connection": None}
        )

    await app_client.get("protected/apps")

    async with db_conn() as conn:
        terminal = await db_terminals.get_paired_by_name(conn, "T1")
    assert terminal["last_connection"] is not None


async def test_backup_passphrase_is_attributed_to_the_session_not_a_header(
    app_client: AsyncClient,
):
    await backup.ensure_backup_passphrase()
    await pair_new_terminal(app_client, "T1")
    async with db_conn() as conn:
        terminal = await db_terminals.get_paired_by_name(conn, "T1")

    response = await app_client.get(
        "protected/backup/passphrase", headers={"X-Ptl-Client-Id": "someone-else"}
    )

    assert response.status_code == 200
    last_access = await database.get_value(
        backup.STORE_KEY_BACKUP_PASSPHRASE_LAST_ACCESS
    )
    assert last_access["terminal_id"] == terminal["id"]


async def test_every_protected_http_route_rejects_a_caller_without_a_session(
    app_client: AsyncClient,
):
    paths = app_factory.create_app().openapi()["paths"]
    checked = []

    for template, operations in paths.items():
        if not template.startswith("/protected"):
            continue
        path = re.sub(r"\{[^}]+\}", "x", template).lstrip("/")
        for method in operations:
            response = await app_client.request(method.upper(), path)
            assert response.status_code == 401, f"{method.upper()} {template}"
            checked.append((method, template))

    assert len(checked) > 30


def test_protected_and_management_routers_carry_their_auth_dependency():
    assert authenticate_terminal in [
        d.dependency for d in protected.router.dependencies
    ]
    assert authenticate_controller in [
        d.dependency for d in management.router.dependencies
    ]


def test_websocket_route_without_a_session_is_refused_through_the_app():
    client = TestClient(app_factory.create_app())

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/protected/ws/updates"):
            pass

    assert exc_info.value.code == 1008


@pytest.mark.parametrize("cookie", ["", "garbage", "Bearer garbage"])
async def test_protected_route_with_a_malformed_session_is_rejected(
    app_client: AsyncClient, cookie
):
    app_client.cookies.set("authorization", cookie, domain=app_client.base_url.host)

    assert (await app_client.get("protected/terminals")).status_code == 401


async def test_management_route_with_the_secret_is_admitted(
    app_client: AsyncClient, requests_mock
):
    response = await app_client.post(
        "management/notify", json={"type": "x"}, headers=CONTROLLER_AUTH
    )

    assert response.status_code == 204


async def test_websocket_without_a_session_is_closed_with_policy_violation(db):
    connection = HTTPConnection(
        {"type": "websocket", "headers": [], "query_string": b""}
    )

    with pytest.raises(WebSocketException) as exc_info:
        await authenticate_terminal(connection, None)

    assert exc_info.value.code == 1008


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "management/pairing_code"),
        ("POST", "management/notify"),
        ("POST", "management/apps/mock_app"),
    ],
)
async def test_management_route_without_the_secret_is_rejected(
    app_client: AsyncClient, requests_mock, method, path
):
    assert (await app_client.request(method, path)).status_code == 401


def _forwarded_calls(requests_mock: responses.RequestsMock):
    base = settings().freeshard_controller.base_url
    return [
        c
        for c in requests_mock.calls
        if c.request.url.startswith(f"{base}/api/shards/self/")
        and c.request.url != f"{base}/api/shards/self"
    ]


@pytest.mark.parametrize(
    "method, rest",
    [
        ("GET", "api/shards/self/prices"),
        ("POST", "api/shards/self/resize/cancel"),
        ("POST", "api/shards/self/subscribe"),
    ],
)
async def test_management_passthrough_forwards_what_the_uis_call(
    app_client: AsyncClient, requests_mock, method, rest
):
    base = settings().freeshard_controller.base_url
    requests_mock.add(method, f"{base}/{rest}", status=200, body="{}")
    await pair_new_terminal(app_client)

    response = await app_client.request(method, f"protected/management/{rest}")

    assert response.status_code == 200
    assert [
        (c.request.method, c.request.url) for c in _forwarded_calls(requests_mock)
    ] == [(method, f"{base}/{rest}")]


@pytest.mark.parametrize(
    "method, rest",
    [
        ("GET", "api/shards/self"),
        ("PUT", "api/shards/self/owner-email"),
        ("GET", "api/foo"),
        ("POST", "api/shards/self/prices"),
        ("GET", "api/shards/self/resize"),
        ("DELETE", "api/shards/self/subscribe"),
        ("POST", "api/shards/self/resize/"),
        ("POST", "api/shards/self/resize/%2e%2e/subscribe"),
        ("GET", "api/shards/self/prices/extra"),
        ("POST", "api/telemetry"),
    ],
)
async def test_management_passthrough_refuses_everything_else(
    app_client: AsyncClient, requests_mock, method, rest
):
    await pair_new_terminal(app_client)
    calls_before = len(requests_mock.calls)

    response = await app_client.request(method, f"protected/management/{rest}")

    assert response.status_code == 404
    assert len(requests_mock.calls) == calls_before


async def test_management_passthrough_forwards_the_resize_body(
    app_client: AsyncClient, requests_mock
):
    await pair_new_terminal(app_client)

    response = await app_client.post(
        "protected/management/api/shards/self/resize", json={"new_vm_size": "m"}
    )

    assert response.status_code == 204
    resize = next(c for c in requests_mock.calls if c.request.url.endswith("/resize"))
    assert json.loads(resize.request.body) == {"new_vm_size": "m"}


async def test_unauthenticated_upload_is_refused_before_its_body_is_parsed(
    app_client: AsyncClient, mocker
):
    parse_form = mocker.spy(Request, "form")

    response = await app_client.post(
        "protected/apps", files={"file": ("app.zip", b"x" * 1024)}
    )

    assert response.status_code == 401
    parse_form.assert_not_called()


async def test_unauthenticated_management_body_is_refused_before_it_is_parsed(
    app_client: AsyncClient, requests_mock, mocker
):
    read_body = mocker.spy(Request, "body")

    response = await app_client.post("management/notify", json={"type": "x"})

    assert response.status_code == 401
    read_body.assert_not_called()
