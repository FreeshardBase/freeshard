"""One app's unreadable manifest costs only that app (root CONCEPTS.md)."""

import json

import pytest

from shard_core.data_model.app_meta import InstallationReason, InstalledApp, Status
from shard_core.database import installed_apps as db_installed_apps
from shard_core.database.connection import db_conn
from shard_core.service import identity
from shard_core.service.app_installation.util import render_all_docker_compose_templates
from shard_core.service.app_tools import (
    MetadataNotFound,
    enrich_installed_app_with_meta,
    get_app_metadata,
    get_installed_apps_path,
)

pytestmark = pytest.mark.asyncio

_VALID_MANIFEST = {
    "v": "1.3",
    "app_version": "0.1.0",
    "pretty_name": "x",
    "icon": "icon.svg",
    "entrypoints": [
        {"container_name": "x", "container_port": 80, "entrypoint_port": "http"}
    ],
    "paths": {"": {"access": "private"}},
}
_TEMPLATE = "services:\n  app:\n    image: nginx:alpine\n"


def _write_manifest(name: str, manifest: dict) -> None:
    app_dir = get_installed_apps_path() / name
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "docker-compose.yml.template").write_text(_TEMPLATE)
    (app_dir / "app_meta.json").write_text(json.dumps(manifest))


_REJECTED_BY_MODEL = {**_VALID_MANIFEST, "name": "x", "entrypoints": "not-a-list"}
_UNKNOWN_VERSION = {**_VALID_MANIFEST, "name": "x", "v": "99.0"}


@pytest.mark.parametrize("manifest", [_REJECTED_BY_MODEL, _UNKNOWN_VERSION])
async def test_get_app_metadata_raises_metadata_not_found_for_any_bad_manifest(
    db, manifest
):
    _write_manifest("x", manifest)
    with pytest.raises(MetadataNotFound):
        get_app_metadata("x")


async def test_enrich_lists_app_without_manifest_when_model_rejects_it(db):
    _write_manifest("x", _REJECTED_BY_MODEL)
    enriched = enrich_installed_app_with_meta(
        InstalledApp(name="x", status=Status.STOPPED)
    )
    assert enriched.meta is None


async def test_boot_re_render_skips_bad_app_and_renders_the_rest(db):
    await identity.init_default_identity()
    _write_manifest("bad", _REJECTED_BY_MODEL)
    _write_manifest("good", {**_VALID_MANIFEST, "name": "good"})
    async with db_conn() as conn:
        for name in ("bad", "good"):
            await db_installed_apps.insert(
                conn,
                InstalledApp(
                    name=name,
                    installation_reason=InstallationReason.CUSTOM,
                    status=Status.STOPPED,
                ).model_dump(),
            )

    await render_all_docker_compose_templates()

    assert (get_installed_apps_path() / "good" / "docker-compose.yml").exists()
    assert not (get_installed_apps_path() / "bad" / "docker-compose.yml").exists()
