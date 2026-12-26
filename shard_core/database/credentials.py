"""Which password core uses to log in to its own database.

Candidates are tried in a fixed order: the password file, the pending file, then
the configured ``db.password``. The first that logs in wins and is used for both
yoyo and the connection pool. Both files live under ``<path_root>/core`` with
mode 0600. This module only reads them; the one write is promoting the pending
file to the password file.
"""

import logging
import os
from pathlib import Path

import psycopg
from psycopg.conninfo import make_conninfo

from shard_core.settings import settings

log = logging.getLogger(__name__)

PASSWORD_FILE_NAME = "db_password"
PENDING_FILE_NAME = "db_password.pending"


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


def _can_log_in(password: str) -> bool:
    try:
        with psycopg.connect(db_conninfo(password), connect_timeout=10):
            return True
    except (psycopg.OperationalError, ValueError) as e:
        log.warning(f"database login failed: {str(e).strip()}")
        return False


def resolve_db_password() -> str:
    """Return the first candidate password that logs in to the database.

    If the pending file is the one that works, it is renamed to the password
    file. Raises ``psycopg.OperationalError`` if no candidate logs in.
    """
    pwd_file, pend_file = password_file(), pending_file()

    from_file = _read_password(pwd_file)
    if from_file and _can_log_in(from_file):
        return from_file

    pending = _read_password(pend_file)
    if pending and _can_log_in(pending):
        try:
            os.replace(pend_file, pwd_file)
            log.info("database password promoted from pending file")
        except OSError as e:
            log.warning(f"cannot promote {pend_file.name}: {e}")
        return pending

    configured = settings().db.password
    if _can_log_in(configured):
        return configured

    raise psycopg.OperationalError(
        "could not log in to the database with the password file, the pending file or the configured password"
    )
