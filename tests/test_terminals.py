import asyncio
from time import sleep

import responses
from httpx import AsyncClient
from starlette import status

from shard_core.data_model.backend.shard_model import ShardDb
from shard_core.database.connection import db_conn
from shard_core.database import terminals as db_terminals
from shard_core.database import users as db_users
from shard_core.data_model.terminal import Terminal, Icon
from shard_core.settings import settings
from tests.conftest import requests_mock_context, mock_shard
from tests.util import get_pairing_code, add_terminal, pair_new_terminal


async def _delete_terminal(app_client: AsyncClient, t_id):
    return await app_client.delete(f"protected/terminals/id/{t_id}")


async def test_add_delete(app_client: AsyncClient):
    t_name = "T1"
    await pair_new_terminal(app_client, t_name)

    response = await app_client.get(f"protected/terminals/name/{t_name}")
    assert response.status_code == 200
    t_id = response.json()["id"]

    response = await _delete_terminal(app_client, t_id)
    assert response.status_code == 204

    response = await app_client.get("protected/terminals")
    assert len(response.json()) == 0


async def test_edit(app_client: AsyncClient):
    t_name_1 = "T1"
    await pair_new_terminal(app_client, t_name_1)
    response = await app_client.get(f"protected/terminals/name/{t_name_1}")
    assert response.status_code == 200
    response_terminal = Terminal(**response.json())
    assert response_terminal.name == t_name_1
    assert response_terminal.icon == Icon.UNKNOWN

    response_terminal.name = "T2"
    response_terminal.icon = Icon.NOTEBOOK
    response = await app_client.put(
        f"protected/terminals/id/{response_terminal.id}",
        content=response_terminal.model_dump_json(),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200
    response = await app_client.get(f"protected/terminals/id/{response_terminal.id}")
    assert response.status_code == 200
    assert Terminal(**response.json()).name == response_terminal.name
    assert Terminal(**response.json()).icon == response_terminal.icon


async def test_pairing_happy(requests_mock, app_client: AsyncClient):
    t_name = "T1"
    await pair_new_terminal(app_client, t_name)

    response = await app_client.get("protected/terminals/name/T1")
    assert response.status_code == 200
    assert response.json()["name"] == t_name
    terminal_id = response.json()["id"]

    response = await app_client.get("internal/authenticate_terminal")
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["X-Ptl-Client-Type"] == "terminal"
    assert response.headers["X-Ptl-Client-Id"] == terminal_id
    assert response.headers["X-Ptl-Client-Name"] == t_name

    response = await app_client.get("public/meta/whoami")
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["type"] == "terminal"
    assert response.json()["id"] == terminal_id
    assert response.json()["name"] == t_name

    # one call to refresh the profile, one to send the real verification email
    # for the controller's signup address (see test_owner_email.py)
    assert len(requests_mock.calls) == 2
    response = await app_client.get("protected/identities/default")
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["name"] == "test owner"

    response = await app_client.get("protected/users/me")
    assert response.status_code == status.HTTP_200_OK
    # the controller's signup address was never verified, so it arrives as a
    # candidate rather than as the owner's address
    assert response.json()["email"] is None
    assert response.json()["pending_email"] == "testowner@foobar.com"


async def test_pairing_two(app_client: AsyncClient):
    t1_name = "T1"
    t2_name = "T2"
    await pair_new_terminal(app_client, t1_name)
    await pair_new_terminal(app_client, t2_name)

    response = await app_client.get("protected/terminals")
    assert len(response.json()) == 2


async def test_pairing_two_with_same_name(app_client: AsyncClient):
    t1_name = "T1"
    await pair_new_terminal(app_client, t1_name)
    await pair_new_terminal(app_client, t1_name)

    response = await app_client.get("protected/terminals")
    assert len(response.json()) == 2


async def test_pairing_no_code(app_client: AsyncClient):
    response = await add_terminal(app_client, "somecode", "T1")
    assert response.status_code == 401
    assert response.json()["detail"] == "This pairing code is not valid."

    response = await app_client.get("protected/terminals")
    assert len(response.json()) == 0


async def test_pairing_wrong_code(app_client: AsyncClient):
    pairing_code = await get_pairing_code(app_client)

    response = await add_terminal(app_client, f'wrong{pairing_code["code"][5:]}', "T1")
    assert response.status_code == 401
    assert (
        response.json()["detail"]
        == "This pairing code is not valid. 2 attempt(s) left before it is invalidated."
    )

    response = await app_client.get("protected/terminals")
    assert len(response.json()) == 0


def _wrong_code(code: str) -> str:
    return f"{(int(code[0]) + 1) % 10}{code[1:]}"


async def test_pairing_code_is_burned_after_three_wrong_guesses(
    app_client: AsyncClient,
):
    pairing_code = await get_pairing_code(app_client)
    wrong = _wrong_code(pairing_code["code"])

    for _ in range(3):
        response = await add_terminal(app_client, wrong, "T1")
        assert response.status_code == 401

    assert response.json()["detail"] == (
        "This pairing code is no longer valid. "
        "Generate a new code on your shard and try again."
    )

    response = await add_terminal(app_client, pairing_code["code"], "T1")
    assert response.status_code == 401
    response = await app_client.get("protected/terminals")
    assert len(response.json()) == 0


async def test_pairing_wrong_guess_response_counts_down_remaining_attempts(
    app_client: AsyncClient,
):
    pairing_code = await get_pairing_code(app_client)
    wrong = _wrong_code(pairing_code["code"])

    response = await add_terminal(app_client, wrong, "T1")
    assert response.json()["detail"] == (
        "This pairing code is not valid. 2 attempt(s) left before it is invalidated."
    )

    response = await add_terminal(app_client, wrong, "T1")
    assert response.json()["detail"] == (
        "This pairing code is not valid. 1 attempt(s) left before it is invalidated."
    )


async def test_pairing_code_survives_two_wrong_guesses(app_client: AsyncClient):
    pairing_code = await get_pairing_code(app_client)
    wrong = _wrong_code(pairing_code["code"])

    for _ in range(2):
        await add_terminal(app_client, wrong, "T1")

    response = await add_terminal(app_client, pairing_code["code"], "T1")
    assert response.status_code == 201


async def test_new_pairing_code_gets_its_own_attempt_budget(app_client: AsyncClient):
    first = await get_pairing_code(app_client)
    for _ in range(2):
        await add_terminal(app_client, _wrong_code(first["code"]), "T1")

    second = await get_pairing_code(app_client)
    for _ in range(2):
        await add_terminal(app_client, _wrong_code(second["code"]), "T1")

    response = await add_terminal(app_client, second["code"], "T1")
    assert response.status_code == 201


async def test_concurrent_wrong_guesses_cannot_exceed_the_attempt_budget(
    app_client: AsyncClient,
):
    pairing_code = await get_pairing_code(app_client)
    wrong = _wrong_code(pairing_code["code"])

    await asyncio.gather(*(add_terminal(app_client, wrong, "T1") for _ in range(3)))

    response = await add_terminal(app_client, pairing_code["code"], "T1")
    assert response.status_code == 401


async def test_pairing_is_rate_limited_after_repeated_failures(
    app_client: AsyncClient,
):
    for _ in range(10):
        response = await add_terminal(app_client, "000000", "T1")
        assert response.status_code == 401

    pairing_code = await get_pairing_code(app_client)
    response = await add_terminal(app_client, pairing_code["code"], "T1")
    assert response.status_code == 429


async def test_pairing_wrong_code_does_not_leak_valid_code(app_client: AsyncClient):
    pairing_code = await get_pairing_code(app_client)

    wrong_code = f'{(int(pairing_code["code"][0]) + 1) % 10}{pairing_code["code"][1:]}'
    response = await add_terminal(app_client, wrong_code, "T1")
    assert response.status_code == 401
    assert pairing_code["code"] not in response.text


async def test_pairing_expired_code(app_client: AsyncClient):
    pairing_code = await get_pairing_code(app_client, deadline=1)

    sleep(1.1)

    response = await add_terminal(app_client, pairing_code["code"], "T1")
    assert response.status_code == 401
    assert response.json()["detail"] == (
        "This pairing code has expired. Generate a new code on your shard and try again."
    )
    assert pairing_code["code"] not in response.text

    response = await app_client.get("protected/terminals")
    assert len(response.json()) == 0


async def test_authorization_missing_header(app_client: AsyncClient):
    response = await app_client.get("internal/authenticate_terminal")
    assert response.status_code == 401


async def test_authorization_wrong_header_prefix(app_client: AsyncClient):
    response = await app_client.get(
        "internal/authenticate_terminal", headers={"Authorization": "Beerer foobar"}
    )
    assert response.status_code == 401


async def test_authorization_invalid_token(app_client: AsyncClient):
    response = await pair_new_terminal(app_client)
    token = response.cookies["authorization"]
    invalid_token = token[:-1]
    app_client.cookies = {"authorization": invalid_token}
    response = await app_client.get("internal/authenticate_terminal")
    assert response.status_code == 401


async def test_authorization_deleted_terminal(app_client: AsyncClient):
    t_name = "T1"
    await pair_new_terminal(app_client, t_name)

    response = await app_client.get("internal/authenticate_terminal")
    assert response.status_code == status.HTTP_200_OK

    response = await app_client.get(f"protected/terminals/name/{t_name}")
    assert response.status_code == 200
    t_id = response.json()["id"]
    await _delete_terminal(app_client, t_id)

    response = await app_client.get("internal/authenticate_terminal")
    assert response.status_code == 401


async def test_pairing_with_profile_missing_owner(
    requests_mock, app_client: AsyncClient
):
    shard_without_owner = ShardDb.model_validate(
        mock_shard.model_dump(exclude={"owner_name"})
    )
    with requests_mock_context(shard=shard_without_owner):
        t_name = "T1"
        await pair_new_terminal(app_client, t_name)

        response = await app_client.get("protected/identities/default")
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["name"] == "Shard Owner"

        response = await app_client.get("protected/users/me")
        assert response.json()["pending_email"] == "testowner@foobar.com"


async def test_pairing_with_profile_missing_email(
    requests_mock, app_client: AsyncClient
):
    shard_without_email = ShardDb.model_validate(
        mock_shard.model_dump(exclude={"owner_email"})
    )
    with requests_mock_context(shard=shard_without_email):
        t_name = "T1"
        await pair_new_terminal(app_client, t_name)

        response = await app_client.get("protected/identities/default")
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["name"] == "test owner"

        response = await app_client.get("protected/users/me")
        assert response.json()["email"] is None
        assert response.json()["pending_email"] is None


async def test_pairing_still_succeeds_when_the_verification_send_fails(
    requests_mock, app_client: AsyncClient
):
    """async_on_first_terminal_add is awaited synchronously inside the pairing
    request (web/public/pair.py), so a controller that can't send mail right
    now must not stop pairing from completing. The owner still ends up with a
    pending candidate they can resend manually — see
    tests/test_owner_email.py's resend-recovery tests."""
    verify_url = f"{settings().freeshard_controller.base_url}/api/email_verification"
    requests_mock.replace(responses.POST, verify_url, status=500, body="nope")

    response = await pair_new_terminal(app_client)

    assert response.status_code == 201
    async with db_conn() as conn:
        owner = await db_users.get_owner(conn)
    assert owner.email is None
    assert owner.pending_email == "testowner@foobar.com"
    assert owner.email_token_hash is None
    assert owner.email_token_expires is None


async def test_last_connection(api_client: AsyncClient):
    t_name = "T1"
    await pair_new_terminal(api_client, t_name)
    last_connection_0 = Terminal(
        **(await api_client.get(f"protected/terminals/name/{t_name}")).json()
    ).last_connection

    response = await api_client.post("protected/apps/mock_app")
    response.raise_for_status()

    # Clear last_connection to test it gets set again on auth
    async with db_conn() as conn:
        await db_terminals.update_paired(
            conn,
            (await api_client.get(f"protected/terminals/name/{t_name}")).json()["id"],
            {"last_connection": None},
        )
    last_connection_missing = Terminal(
        **(await api_client.get(f"protected/terminals/name/{t_name}")).json()
    )
    assert not last_connection_missing.last_connection

    sleep(0.1)

    assert (
        await api_client.get(
            "internal/auth",
            headers={
                "X-Forwarded-Host": "mock_app.myshard.org",
                "X-Forwarded-Uri": "/foo",
            },
        )
    ).status_code == status.HTTP_200_OK
    last_connection_1 = Terminal(
        **(await api_client.get(f"protected/terminals/name/{t_name}")).json()
    ).last_connection

    sleep(0.1)

    last_connection_2 = Terminal(
        **(await api_client.get(f"protected/terminals/name/{t_name}")).json()
    ).last_connection

    sleep(0.1)

    assert (
        await api_client.get(
            "internal/auth",
            headers={
                "X-Forwarded-Host": "mock_app.myshard.org",
                "X-Forwarded-Uri": "/foo",
            },
        )
    ).status_code == status.HTTP_200_OK
    last_connection_3 = Terminal(
        **(await api_client.get(f"protected/terminals/name/{t_name}")).json()
    ).last_connection

    assert (
        last_connection_0 < last_connection_1 == last_connection_2 < last_connection_3
    )
