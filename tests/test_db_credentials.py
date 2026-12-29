import logging
from pathlib import Path

import psycopg
import psycopg.conninfo
import psycopg.sql
import pytest

from shard_core.database import database
from shard_core.database.migration import migrate
from shard_core.database.credentials import (
    password_file,
    pending_file,
    resolve_db_password,
)
from shard_core.settings import settings
from tests.conftest import settings_override

ROLE = "shard_core_login_test"
ROLE_PASSWORD = "pa ss'w@rd/with:odd#chars"
WRONG_PASSWORD = "not-the-password"


@pytest.fixture
def login_role(postgres_db):
    """A login role whose password only the files know, backed by the test db's privileges."""
    conninfo = psycopg.conninfo.make_conninfo(**postgres_db)
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute(
            psycopg.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}").format(
                psycopg.sql.Identifier(ROLE),
                psycopg.sql.Literal(ROLE_PASSWORD),
                psycopg.sql.Identifier(postgres_db["user"]),
            )
        )
    with settings_override({"db": {"user": ROLE, "password": WRONG_PASSWORD}}):
        yield
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute(
            psycopg.sql.SQL("REASSIGN OWNED BY {} TO {}").format(
                psycopg.sql.Identifier(ROLE),
                psycopg.sql.Identifier(postgres_db["user"]),
            )
        )
        conn.execute(
            psycopg.sql.SQL("DROP ROLE {}").format(psycopg.sql.Identifier(ROLE))
        )


def _write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def test_configured_password_when_no_files(postgres_db):
    assert resolve_db_password() == postgres_db["password"]


def test_password_file_beats_pending_file_and_configured(login_role):
    _write(password_file(), ROLE_PASSWORD + "\n")
    _write(pending_file(), WRONG_PASSWORD)

    assert resolve_db_password() == ROLE_PASSWORD
    assert pending_file().read_text() == WRONG_PASSWORD


def test_pending_file_is_promoted_when_it_is_the_one_that_works(login_role):
    _write(password_file(), WRONG_PASSWORD)
    _write(pending_file(), ROLE_PASSWORD)

    assert resolve_db_password() == ROLE_PASSWORD

    assert not pending_file().exists()
    assert password_file().read_text() == ROLE_PASSWORD


def test_pending_file_used_when_password_file_is_absent(login_role):
    _write(pending_file(), ROLE_PASSWORD)

    assert resolve_db_password() == ROLE_PASSWORD
    assert password_file().read_text() == ROLE_PASSWORD
    assert not pending_file().exists()


def test_configured_password_when_files_are_stale(postgres_db):
    _write(password_file(), WRONG_PASSWORD)
    _write(pending_file(), WRONG_PASSWORD)

    assert resolve_db_password() == postgres_db["password"]
    assert password_file().read_text() == WRONG_PASSWORD
    assert pending_file().exists()


def test_empty_password_file_is_skipped(postgres_db):
    _write(password_file(), "\n")

    assert resolve_db_password() == postgres_db["password"]


def test_no_files_are_created_when_none_exist(postgres_db):
    resolve_db_password()

    assert not password_file().exists()
    assert not pending_file().exists()


def test_raises_and_names_each_rejected_source(login_role, caplog):
    _write(password_file(), WRONG_PASSWORD)
    _write(pending_file(), WRONG_PASSWORD)

    with pytest.raises(psycopg.OperationalError):
        resolve_db_password()

    for source in ("password file", "pending file", "configured password"):
        assert f"database login with {source} failed: " in caplog.text
    assert "password authentication failed" in caplog.text
    assert WRONG_PASSWORD not in caplog.text


async def test_init_database_logs_in_with_password_file(login_role):
    _write(password_file(), ROLE_PASSWORD)

    await database.init_database()
    try:
        await database.set_value("k", "v")
        assert await database.get_value("k") == "v"
    finally:
        await database.shutdown_database()


def test_migrate_failure_logs_no_password(login_role, caplog):
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(psycopg.OperationalError):
            migrate(WRONG_PASSWORD)

    assert "failed to connect" in caplog.text
    assert WRONG_PASSWORD not in caplog.text


def test_migrate_accepts_password_needing_url_quoting(login_role):
    migrate(ROLE_PASSWORD)


def test_unreadable_password_file_falls_through(postgres_db):
    password_file().parent.mkdir(parents=True, exist_ok=True)
    password_file().write_bytes(b"\xff\xfe")

    assert resolve_db_password() == postgres_db["password"]


def test_failed_promotion_still_returns_working_password(login_role, mocker):
    _write(pending_file(), ROLE_PASSWORD)
    mocker.patch("os.replace", side_effect=PermissionError("read-only"))

    assert resolve_db_password() == ROLE_PASSWORD
    assert pending_file().exists()


def test_password_file_that_is_a_directory_falls_through(postgres_db):
    password_file().mkdir(parents=True)

    assert resolve_db_password() == postgres_db["password"]


def test_file_locations_under_core():
    core = Path(settings().path_root) / "core"

    assert password_file() == core / "db_password"
    assert pending_file() == core / "db_password.pending"


def test_password_file_with_nul_byte_falls_through(postgres_db):
    _write(password_file(), "abc\0def")

    assert resolve_db_password() == postgres_db["password"]
