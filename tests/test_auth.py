import pytest
from httpx import AsyncClient
from starlette import status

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


@pytest.mark.parametrize("uri", ["//private1/pub", "///private1/pub", "//x/peer"])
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
