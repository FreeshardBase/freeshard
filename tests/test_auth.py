import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from starlette import status

from shard_core.data_model.app_meta import Access, Path as AppMetaPath
from shard_core.web.internal import auth as auth_module
from tests.util import install_app, pair_new_terminal, wait_until_app_installed


async def test_default(api_client: AsyncClient):
    app_name = "mock_app"

    response = await api_client.post(f"protected/apps/{app_name}")
    assert response.status_code == status.HTTP_201_CREATED

    await wait_until_app_installed(api_client, app_name)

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
    print(default_identity)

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


_AUTH_HEADERS = {
    "X-Forwarded-Host": "mock_app.myshard.org",
    "X-Forwarded-Uri": "/private",
}


@pytest.mark.parametrize(
    "incoming, expected",
    [
        (None, ""),
        ("", ""),
        ("authorization=jwt", ""),
        ("authorization=a; authorization=b", ""),
        ("a=1; authorization=jwt", "a=1"),
        ("authorization=jwt; a=1", "a=1"),
        ("a=1; authorization=jwt; b=2;c=3", "a=1; b=2;c=3"),
        ('a=1;authorization=jwt;b="x y"', 'a=1;b="x y"'),
        (
            "Authorization=keep; xauthorization=keep",
            "Authorization=keep; xauthorization=keep",
        ),
        (
            "authorizationx=keep; a=authorization=1",
            "authorizationx=keep; a=authorization=1",
        ),
        (" authorization =jwt; a=1", "a=1"),
    ],
)
def test_without_terminal_cookie(incoming, expected):
    assert auth_module._without_terminal_cookie(incoming) == expected


async def test_terminal_cookie_is_stripped_but_still_authorizes(
    api_client: AsyncClient,
):
    await install_app(api_client, "mock_app")
    await pair_new_terminal(api_client)
    jwt = api_client.cookies["authorization"]

    response = await api_client.get(
        "internal/auth",
        headers={
            **_AUTH_HEADERS,
            "Cookie": f"session=abc; authorization={jwt}; theme=dark",
        },
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["X-Ptl-Client-Type"] == "terminal"
    assert response.headers["Cookie"] == "session=abc; theme=dark"
    assert jwt not in response.headers["Cookie"]


async def test_cookies_split_over_several_headers_are_all_kept_and_stripped(
    api_client: AsyncClient,
):
    await install_app(api_client, "mock_app")
    await pair_new_terminal(api_client)
    jwt = api_client.cookies["authorization"]
    api_client.cookies.clear()

    response = await api_client.get(
        "internal/auth",
        headers=[
            *_AUTH_HEADERS.items(),
            ("Cookie", f"authorization={jwt}"),
            ("Cookie", "a=1"),
        ],
    )

    assert response.headers["Cookie"] == "a=1"


async def test_terminal_cookie_alone_leaves_no_cookie_header(api_client: AsyncClient):
    await install_app(api_client, "mock_app")
    await pair_new_terminal(api_client)

    response = await api_client.get("internal/auth", headers=_AUTH_HEADERS)

    assert response.status_code == status.HTTP_200_OK
    assert "Cookie" not in response.headers


async def test_cookie_is_stripped_on_a_websocket_upgrade(api_client: AsyncClient):
    await install_app(api_client, "mock_app")
    await pair_new_terminal(api_client)
    jwt = api_client.cookies["authorization"]

    response = await api_client.get(
        "internal/auth",
        headers={
            **_AUTH_HEADERS,
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Cookie": f"authorization={jwt}; a=1",
        },
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["Cookie"] == "a=1"


async def test_other_cookies_pass_on_a_public_path(api_client: AsyncClient):
    await install_app(api_client, "mock_app")

    response = await api_client.get(
        "internal/auth",
        headers={**_AUTH_HEADERS, "X-Forwarded-Uri": "/pub", "Cookie": "a=1; b=2"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["Cookie"] == "a=1; b=2"


async def test_fail_unknown_app(api_client: AsyncClient):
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
    await install_app(api_client, "mock_app")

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
    await install_app(api_client, "mock_app")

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
    await install_app(api_client, "mock_app")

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
    await install_app(api_client, "mock_app")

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
