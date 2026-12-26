import logging
from pathlib import Path
from urllib.parse import quote

import psycopg
from yoyo import get_backend, read_migrations

from shard_core.settings import settings

log = logging.getLogger(__name__)


def migrate(password: str):
    db = settings().db
    conn_string = (
        f"postgresql+psycopg://{quote(db.user, safe='')}:{quote(password, safe='')}"
        f"@{db.host}:{db.port}/{quote(db.dbname, safe='')}"
    )
    try:
        backend = get_backend(conn_string)
    except psycopg.OperationalError:
        log.error(f"failed to connect to {db.host}:{db.port}/{db.dbname} as {db.user}")
        raise
    migrations_path = Path.cwd() / "migrations"
    migrations = read_migrations(str(migrations_path))
    log.debug(f"reading migrations: {migrations}")
    with backend.lock():
        backend.apply_migrations(backend.to_apply(migrations))
    log.info("database migrations applied")
