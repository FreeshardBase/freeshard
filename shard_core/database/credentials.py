"""Which password core uses to log in to its own database.

Candidates are tried in a fixed order: the password file, the pending file, then
the configured ``db.password``. The first that logs in wins and is used for both
yoyo and the connection pool. Both files live under ``<path_root>/core``.

With ``db.rotate_password`` on, a login with the configured password is followed
by a rotation to a random one.
"""

import logging
import os
import secrets
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from shard_core.settings import settings

log = logging.getLogger(__name__)

PASSWORD_FILE_NAME = "db_password"
PENDING_FILE_NAME = "db_password.pending"
CONNECT_TIMEOUT_SECONDS = 10


def password_file() -> Path:
    return Path(settings().path_root) / "core" / PASSWORD_FILE_NAME


def pending_file() -> Path:
    return Path(settings().path_root) / "core" / PENDING_FILE_NAME


def db_conninfo(password: str) -> str:
    db = settings().db
    return make_conninfo(
        host=db.host,
        port=db.port,
        dbname=db.dbname,
        user=db.user,
        password=password,
    )


def _read_password(path: Path) -> str | None:
    try:
        content = path.read_text().strip()
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.warning(f"cannot read {path.name}: {e}")
        return None
    return content or None


def _login_error(password: str) -> str | None:
    try:
        with psycopg.connect(db_conninfo(password), connect_timeout=CONNECT_TIMEOUT_SECONDS):
            return None
    except (psycopg.OperationalError, ValueError) as e:
        return str(e).strip()


def _fsync_directory(path: Path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_secret_durably(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    _fsync_directory(path.parent)


def _promote_pending_file():
    try:
        os.replace(pending_file(), password_file())
        _fsync_directory(password_file().parent)
        log.info("database password promoted from pending file")
    except OSError as e:
        log.warning(f"promoting {PENDING_FILE_NAME} did not complete: {e}")


def _set_role_password(current_password: str, new_password: str):
    user = settings().db.user
    with psycopg.connect(
        db_conninfo(current_password), autocommit=True, connect_timeout=CONNECT_TIMEOUT_SECONDS
    ) as conn:
        verifier = conn.pgconn.encrypt_password(
            new_password.encode(), user.encode(), b"scram-sha-256"
        ).decode()
        conn.execute(
            sql.SQL("ALTER USER {} PASSWORD {}").format(
                sql.Identifier(user), sql.Literal(verifier)
            )
        )


def _rotate_password(current_password: str) -> str:
    """Give the database role a random password and return the one now in effect.

    The pending file must be on disk before the database learns the password.
    If it cannot be written, nothing changes and ``current_password`` is returned.
    Raises ``psycopg.Error`` if the change or the login that verifies it fails.
    """
    new_password = secrets.token_urlsafe(32)
    try:
        _write_secret_durably(pending_file(), new_password)
    except OSError as e:
        log.warning(f"not rotating the database password: {e}")
        return current_password

    _set_role_password(current_password, new_password)
    error = _login_error(new_password)
    if error is not None:
        raise psycopg.OperationalError(
            f"database login with the rotated password failed: {error}"
        )
    log.info("database password rotated")
    _promote_pending_file()
    return new_password


def resolve_db_password() -> str:
    """Return the first candidate password that logs in to the database.

    If the pending file is the one that works, it is renamed to the password
    file. If the configured password is the one that works and rotation is on,
    a new password is set and returned instead. Raises
    ``psycopg.OperationalError`` if no candidate logs in.
    """
    pwd_file, pend_file = password_file(), pending_file()

    from_file = _read_password(pwd_file)
    if from_file:
        error = _login_error(from_file)
        if error is None:
            return from_file
        else:
            log.warning(f"database login with password file failed: {error}")

    pending = _read_password(pend_file)
    if pending:
        error = _login_error(pending)
        if error is None:
            _promote_pending_file()
            return pending
        else:
            log.warning(f"database login with pending file failed: {error}")

    configured = settings().db.password
    error = _login_error(configured)
    if error is None:
        if settings().db.rotate_password:
            return _rotate_password(configured)
        return configured
    else:
        log.warning(f"database login with configured password failed: {error}")

    raise psycopg.OperationalError(
        "could not log in to the database with the password file, the pending file or the configured password"
    )
