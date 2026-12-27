import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from starlette import status

from shard_core.data_model.app_meta import Access, Path as AppMetaPath
from shard_core.web.internal import auth as auth_module
from tests.util import (
    install_app,
    install_app_then_sign_out,
    pair_new_terminal,
    wait_until_app_installed,
)

async def test_default(api_client: AsyncClient):
    app_name = "mock_app"

    response = await api_client.post(f"protected/apps/{app_name}")
    assert response.status_code == status.HTTP_201_CREATED

    await wait_until_app_installed(api_client, app_name)
    api_client.cookies.clear()

    assert (
        await api_client.get(
            "internal/auth",
            headers={
                "X-Forwarded-Host": f"{app_name}.myshard.org",
                "X-Forwarded-Uri": "/pub",
            },
        )
    ).status_code == status.HTTP_200_OK
    assert (
        await api_client.get(
            "internal/auth",
            headers={
                "X-Forwarded-Host": f"{app_name}.myshard.org",
                "X-Forwarded-Uri": "/private1",
            },
        )
    ).status_code == status.HTTP_401_UNAUTHORIZED

    await pair_new_terminal(api_client)

    assert (
        await api_client.get(
            "internal/auth",
            headers={
                "X-Forwarded-Host": f"{app_name}.myshard.org",
                "X-Forwarded-Uri": "/private1",
            },
        )
    ).status_code == status.HTTP_200_OK


async def test_headers(api_client: AsyncClient):
    await install_app(api_client, "mock_app")

    default_identity = (await api_client.get("protected/identities/default")).json()
    api_client.cookies.clear()

    response_public = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": "/public",
        },
    )
    assert response_public.status_code == status.HTTP_200_OK
    assert response_public.headers["X-Ptl-Client-Type"] == "anonymous"
    assert response_public.headers["X-Ptl-Client-Id"] == ""
    assert response_public.headers["X-Ptl-Client-Name"] == ""
    assert response_public.headers["X-Ptl-ID"] == default_identity["id"]
    assert response_public.headers["X-Ptl-Foo"] == "baz"

    response_private = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": "/private",
        },
    )
    assert response_private.status_code == status.HTTP_401_UNAUTHORIZED

    t_name = "T1"
    await pair_new_terminal(api_client, t_name)

    response_public_auth = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": "/public",
        },
    )
    assert response_public_auth.status_code == status.HTTP_200_OK
    assert response_public_auth.headers["X-Ptl-Client-Type"] == "terminal"
    assert response_public_auth.headers["X-Ptl-Client-Name"] == t_name
    assert response_public_auth.headers["X-Ptl-ID"] == default_identity["id"]
    assert response_public_auth.headers["X-Ptl-Foo"] == "baz"

    response_auth = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": "/private",
        },
    )
    assert response_auth.status_code == status.HTTP_200_OK
    assert response_auth.headers["X-Ptl-Client-Type"] == "terminal"
    assert response_auth.headers["X-Ptl-Client-Name"] == t_name
    assert response_auth.headers["X-Ptl-ID"] == default_identity["id"]
    assert response_auth.headers["X-Ptl-Foo"] == "bar"


async def test_fail_unknown_app(api_client: AsyncClient):
    api_client.cookies.clear()
    assert (
        await api_client.get(
            "internal/auth",
            headers={
                "X-Forwarded-Host": "unknown.myshard.org",
                "X-Forwarded-Uri": "/pub",
            },
        )
    ).status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize(
    "uri",
    [
        "/pub/..%2fprivate1",
        "/pub/..%2Fprivate1",
        "/pub/x%5c..%5cprivate1",
        "/pub/x%5C..%5Cprivate1",
        "/pub#%2f../private1",
    ],
)
async def test_encoded_path_separator_is_rejected(api_client: AsyncClient, uri):
    await install_app_then_sign_out(api_client, "mock_app")

    response = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": uri,
        },
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


async def test_encoded_path_separator_is_rejected_even_when_authenticated(
    api_client: AsyncClient,
):
    # _match_path runs before the auth-state lookup in authenticate_and_authorize;
    # a paired terminal must not get a pass on an otherwise-malformed path.
    await install_app(api_client, "mock_app")
    await pair_new_terminal(api_client)

    response = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": "/pub/..%2fprivate1",
        },
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.parametrize(
    "uri", ["/pub/../private1", "/pub/%2e%2e/private1", "/pub#/../private1"]
)
async def test_plain_or_decoded_traversal_still_denied(api_client: AsyncClient, uri):
    await install_app_then_sign_out(api_client, "mock_app")

    response = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": uri,
        },
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize("uri", ["//private1/pub", "//y/pub"])
async def test_leading_double_slash_does_not_smuggle_a_path_segment(
    api_client: AsyncClient, uri
):
    await install_app_then_sign_out(api_client, "mock_app")

    response = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": uri,
        },
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize("uri", ["/pub", "/pub/", "/pub/some-file.js"])
async def test_public_path_matching_unaffected(api_client: AsyncClient, uri):
    await install_app_then_sign_out(api_client, "mock_app")

    response = await api_client.get(
        "internal/auth",
        headers={
            "X-Forwarded-Host": "mock_app.myshard.org",
            "X-Forwarded-Uri": uri,
        },
    )
    assert response.status_code == status.HTTP_200_OK


class _FakeApp:
    name = "fake"


def _patch_app_meta(monkeypatch, paths: dict):
    class _FakeMeta:
        pass

    meta = _FakeMeta()
    meta.paths = paths
    monkeypatch.setattr(auth_module, "get_app_metadata", lambda name: meta)


@pytest.mark.parametrize("uri", ["pub", "", "pub/../private"])
def test_match_path_rejects_a_uri_without_a_leading_slash(monkeypatch, uri):
    _patch_app_meta(monkeypatch, {"": AppMetaPath(access=Access.PRIVATE)})

    with pytest.raises(HTTPException) as exc_info:
        auth_module._match_path(uri, _FakeApp())
    assert exc_info.value.status_code == status.HTTP_400_BAD_REQUEST


def test_match_path_keeps_a_trailing_slash_public_prefix_public(monkeypatch):
    _patch_app_meta(
        monkeypatch,
        {
            "": AppMetaPath(access=Access.PRIVATE),
            "/assets/": AppMetaPath(access=Access.PUBLIC),
        },
    )

    assert auth_module._match_path("/assets/", _FakeApp()).access == Access.PUBLIC
    assert (
        auth_module._match_path("/assets/app.js", _FakeApp()).access
        == Access.PUBLIC
    )
    assert auth_module._match_path("/assets", _FakeApp()).access == Access.PRIVATE


def test_match_path_is_case_insensitive(monkeypatch):
    _patch_app_meta(
        monkeypatch,
        {
            "": AppMetaPath(access=Access.PUBLIC),
            "/admin-auth/": AppMetaPath(access=Access.PRIVATE),
        },
    )

    for uri in ["/admin-auth/", "/ADMIN-AUTH/", "/Admin-Auth/x"]:
        assert auth_module._match_path(uri, _FakeApp()).access == Access.PRIVATE
    assert auth_module._match_path("/other", _FakeApp()).access == Access.PUBLIC


def test_match_path_is_case_insensitive_for_declared_prefix(monkeypatch):
    _patch_app_meta(
        monkeypatch,
        {
            "": AppMetaPath(access=Access.PUBLIC),
            "/Admin": AppMetaPath(access=Access.PRIVATE),
        },
    )

    assert auth_module._match_path("/admin", _FakeApp()).access == Access.PRIVATE


def test_match_path_orders_rules_by_folded_length(monkeypatch):
    _patch_app_meta(
        monkeypatch,
        {
            "": AppMetaPath(access=Access.PUBLIC),
            "/ss-open/": AppMetaPath(access=Access.PUBLIC),
            "/ß-admin/": AppMetaPath(access=Access.PRIVATE),
        },
    )

    assert auth_module._match_path("/ss-admin/x", _FakeApp()).access == Access.PRIVATE
