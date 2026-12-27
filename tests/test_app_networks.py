import json

import pytest

from shard_core.data_model.app_meta import InstallationReason, InstalledApp, Status
from shard_core.database import installed_apps as db_installed_apps
from shard_core.database.connection import db_conn
from shard_core.service import app_networks, identity
from shard_core.service.app_installation.util import render_docker_compose_template
from shard_core.service.app_networks import (
    ComposeRuleViolation,
    NetworkNames,
    check_resolved_compose,
)
from shard_core.service.app_installation.worker import _uninstall_app
from shard_core.service.app_tools import (
    docker_create_app_containers,
    get_installed_apps_path,
    start_app,
)
from shard_core.util.subprocess import app_compose_command


def _check(config: dict, app_name: str = "myapp"):
    check_resolved_compose(app_name, config)


def test_accessors_return_names_and_record_them():
    names = NetworkNames("cedalo")

    assert names.app == "freeshard-app-cedalo"
    assert names.link_to("mosquitto") == "freeshard-link-mosquitto"

    assert names.record() == app_networks.NetworkRecord(
        app_network="freeshard-app-cedalo",
        link_networks=frozenset({"freeshard-link-mosquitto"}),
    )


def test_link_is_the_apps_own_link_network():
    names = NetworkNames("mosquitto")

    assert names.link == "freeshard-link-mosquitto"
    assert names.record().link_networks == {"freeshard-link-mosquitto"}


def test_record_lists_only_what_the_template_asked_for():
    names = NetworkNames("myapp")

    assert names.record() == app_networks.NetworkRecord()
    assert not names.record().migrated


def test_own_app_network_is_allowed():
    _check(
        {
            "networks": {"app": {"name": "freeshard-app-myapp"}},
            "services": {"web": {"networks": {"app": None}}},
        }
    )


def test_foreign_app_network_is_refused():
    with pytest.raises(ComposeRuleViolation, match="freeshard-app-other"):
        _check({"networks": {"x": {"name": "freeshard-app-other"}}, "services": {}})


def test_app_network_of_a_longer_named_app_is_foreign():
    with pytest.raises(ComposeRuleViolation, match="another app's network"):
        _check({"networks": {"x": {"name": "freeshard-app-myapp2"}}, "services": {}})


def test_network_without_explicit_name_is_judged_by_its_key():
    with pytest.raises(ComposeRuleViolation, match="freeshard-app-other"):
        _check({"networks": {"freeshard-app-other": {}}, "services": {}})


def test_network_named_by_id_is_refused():
    with pytest.raises(ComposeRuleViolation, match="network ID"):
        _check({"networks": {"byid": {"name": "ab12" * 16}}, "services": {}})


def test_link_networks_and_plain_networks_are_allowed():
    _check(
        {
            "networks": {
                "mosq": {"name": "freeshard-link-mosquitto"},
                "internal": {"name": "myapp_internal"},
            },
            "services": {},
        }
    )


@pytest.mark.parametrize("mode", ["none", "service:db"])
def test_allowed_network_modes(mode):
    _check({"services": {"web": {"network_mode": mode}, "db": {}}})


@pytest.mark.parametrize(
    "mode", ["host", "bridge", "container:core", "service:elsewhere", "db", "web"]
)
def test_refused_network_modes(mode):
    with pytest.raises(ComposeRuleViolation, match="network_mode"):
        _check({"services": {"web": {"network_mode": mode}, "db": {}}})


@pytest.mark.parametrize(
    "service",
    [
        {"container_name": "freeshard-core-portal"},
        {"container_name": "freeshard-postgres"},
        {"hostname": "freeshard-core-portal"},
        {"networks": {"app": {"aliases": ["freeshard-postgres"]}}},
        {"networks": {"app": {"aliases": ["Freeshard-Core-Portal"]}}},
    ],
)
def test_reserved_names_are_refused(service):
    with pytest.raises(ComposeRuleViolation, match="reserved name"):
        _check({"services": {"web": service}})


def test_reserved_service_name_is_refused():
    with pytest.raises(ComposeRuleViolation, match="reserved name"):
        _check({"services": {"freeshard-postgres": {}}})


def test_other_aliases_are_allowed():
    _check({"services": {"web": {"networks": {"app": {"aliases": ["postgres"]}}}}})


@pytest.fixture
async def default_identity(db):
    await identity.init_default_identity()


async def _install(app_name: str, template: str, status=Status.STOPPED):
    app_dir = get_installed_apps_path() / app_name
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "docker-compose.yml.template").write_text(template)
    (app_dir / "app_meta.json").write_text(
        json.dumps(
            {
                "v": "1.3",
                "app_version": "0.1.0",
                "name": app_name,
                "pretty_name": app_name,
                "icon": "icon.svg",
                "entrypoints": [
                    {
                        "container_name": "web",
                        "container_port": 80,
                        "entrypoint_port": "http",
                    }
                ],
                "paths": {"": {"access": "private"}},
            }
        )
    )
    app = InstalledApp(
        name=app_name, installation_reason=InstallationReason.CUSTOM, status=status
    )
    async with db_conn() as conn:
        await db_installed_apps.insert(conn, app.model_dump())
    await render_docker_compose_template(app)
    return app


async def _status_of(app_name: str) -> tuple[str, str | None]:
    async with db_conn() as conn:
        row = await db_installed_apps.get_by_name(conn, app_name)
    return row["status"], row["status_message"]


async def test_render_records_the_networks_the_template_used(default_identity):
    template = """
networks:
  app:
    external: true
    name: "{{ network.app }}"
  mosquitto:
    external: true
    name: "{{ network.link_to('mosquitto') }}"
services:
  web:
    image: nginx:alpine
    networks: [app, mosquitto]
"""
    await _install("record_app", template)

    record = app_networks.latest_record("record_app")
    assert record.migrated
    assert record.app_network == "freeshard-app-record_app"
    assert record.link_networks == {"freeshard-link-mosquitto"}
    rendered = (get_installed_apps_path() / "record_app/docker-compose.yml").read_text()
    assert 'name: "freeshard-app-record_app"' in rendered


async def test_template_without_network_variables_is_unmigrated(default_identity):
    await _install("legacy_app", "services:\n  web:\n    image: nginx:alpine\n")

    assert not app_networks.latest_record("legacy_app").migrated


async def test_latest_render_replaces_the_record(default_identity):
    app = await _install(
        "rerender_app",
        'networks:\n  a:\n    name: "{{ network.app }}"\nservices:\n  web:\n    image: nginx:alpine\n',
    )
    assert app_networks.latest_record("rerender_app").migrated

    (get_installed_apps_path() / "rerender_app/docker-compose.yml.template").write_text(
        "services:\n  web:\n    image: nginx:alpine\n"
    )
    await render_docker_compose_template(app)

    assert not app_networks.latest_record("rerender_app").migrated


async def test_start_refuses_host_network_mode_through_extends(default_identity):
    app_dir = get_installed_apps_path() / "extends_app"
    app_dir.mkdir(parents=True)
    (app_dir / "base.yml").write_text(
        "services:\n  base:\n    image: nginx:alpine\n    network_mode: host\n"
    )
    template = """
services:
  web:
    extends:
      file: base.yml
      service: base
"""
    await _install("extends_app", template)

    await start_app("extends_app")

    status, message = await _status_of("extends_app")
    assert status == Status.ERROR
    assert "network_mode" in message


async def test_start_refuses_foreign_app_network(default_identity):
    template = """
networks:
  stolen:
    external: true
    name: freeshard-app-victim
services:
  web:
    image: nginx:alpine
    networks: [stolen]
"""
    await _install("thief_app", template)

    await start_app("thief_app")

    status, message = await _status_of("thief_app")
    assert status == Status.ERROR
    assert "freeshard-app-victim" in message


async def test_start_refuses_reserved_alias(default_identity):
    template = """
services:
  web:
    image: nginx:alpine
    container_name: freeshard-postgres
"""
    await _install("alias_app", template)

    await start_app("alias_app")

    status, message = await _status_of("alias_app")
    assert status == Status.ERROR
    assert "freeshard-postgres" in message


async def test_network_mode_none_passes_the_compose_check(default_identity):
    template = """
services:
  web:
    image: nginx:alpine
    network_mode: none
"""
    await _install("silent_app", template)

    await app_networks.assert_compose_allowed(
        "silent_app", app_compose_command(get_installed_apps_path() / "silent_app")
    )


async def test_install_creates_no_containers_for_a_foreign_network(default_identity):
    template = """
networks:
  stolen:
    external: true
    name: freeshard-app-victim
services:
  web:
    image: nginx:alpine
    networks: [stolen]
"""
    await _install("install_thief_app", template)

    with pytest.raises(ComposeRuleViolation, match="freeshard-app-victim"):
        await docker_create_app_containers("install_thief_app")


async def test_uninstall_forgets_the_record(default_identity):
    await _install(
        "gone_app",
        'networks:\n  a:\n    name: "{{ network.app }}"\nservices:\n  web:\n    image: nginx:alpine\n',
    )
    assert app_networks.latest_record("gone_app").migrated

    await _uninstall_app("gone_app")

    assert not app_networks.latest_record("gone_app").migrated
