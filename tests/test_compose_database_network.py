from pathlib import Path

import pytest
import yaml

from shard_core.settings import DatabaseSettings, Settings

REPO_ROOT = Path(__file__).parent.parent


@pytest.fixture(scope="module")
def compose() -> dict:
    return yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())


def _networks(compose: dict, service: str) -> list[str]:
    return list(compose["services"][service]["networks"])


def test_only_postgres_and_shard_core_join_the_internal_db_network(compose):
    members = [s for s in compose["services"] if "db" in _networks(compose, s)]

    assert compose["networks"]["db"]["internal"] is True
    assert sorted(members) == ["postgres", "shard_core"]
    assert _networks(compose, "postgres") == ["db"]


def test_core_addresses_postgres_by_its_db_network_alias(compose):
    aliases = compose["services"]["postgres"]["networks"]["db"]["aliases"]

    configured_host = Settings().db.host
    code_default_host = DatabaseSettings().host

    assert configured_host in aliases
    assert code_default_host in aliases


def test_postgres_publishes_no_port(compose):
    assert "ports" not in compose["services"]["postgres"]


def test_shard_core_stays_on_portal(compose):
    assert "portal" in _networks(compose, "shard_core")


def test_both_services_get_the_same_database_password_variable(compose):
    postgres = compose["services"]["postgres"]["environment"]
    shard_core = compose["services"]["shard_core"]["environment"]

    assert "POSTGRES_PASSWORD=${DB_PASSWORD:-shard_core}" in postgres
    assert "FREESHARD_DB__PASSWORD=${DB_PASSWORD:-shard_core}" in shard_core
