import json
import logging
import re
import shutil
from pathlib import Path

import pytest
import yaml

from shard_core.data_model.app_meta import (
    AppMeta,
    InstallationReason,
    InstalledApp,
    Status,
)
from shard_core.data_model.identity import SafeIdentity
from shard_core.database import installed_apps as db_installed_apps
from shard_core.database.connection import db_conn
from shard_core.service.app_installation.util import write_traefik_dyn_config
from shard_core.service.app_tools import get_installed_apps_path
from shard_core.service.traefik_dynamic_config import (
    MQTT_TLS_OPTIONS,
    AppInfo,
    compile_config,
)
from shard_core.settings import settings
from tests.conftest import settings_override

pytestmark = pytest.mark.asyncio


def _read_traefik_dyn() -> dict:
    with open(
        Path(settings().path_root) / "core" / "traefik_dyn" / "traefik_dyn.yml", "r"
    ) as f:
        return yaml.safe_load(f)


@pytest.mark.parametrize("status", [Status.UNINSTALLATION_QUEUED, Status.UNINSTALLING])
async def test_app_being_uninstalled_gets_no_router(api_client, status):
    async with db_conn() as conn:
        await db_installed_apps.update_status(conn, "filebrowser", status)
    shutil.rmtree(get_installed_apps_path() / "filebrowser")

    await write_traefik_dyn_config()

    output = _read_traefik_dyn()
    assert "filebrowser_http" not in output["http"]["routers"]
    assert "filebrowser_http" not in output["http"]["services"]


async def test_template_is_written(api_client):
    with open(
        Path(settings().path_root) / "core" / "traefik_dyn" / "traefik_dyn.yml", "r"
    ) as f:
        output = yaml.safe_load(f)
        out_middlewares: dict = output["http"]["middlewares"]

        assert set(out_middlewares.keys()) == {
            "app-error",
            "auth",
            "strip",
            "auth-public",
            "auth-private",
        }
        assert "authResponseHeadersRegex" in out_middlewares["auth"]["forwardAuth"]
        assert out_middlewares["auth"]["forwardAuth"]["authResponseHeaders"] == [
            "Cookie"
        ]

        out_services_http: dict = output["http"]["services"]
        assert set(out_services_http.keys()) == {
            "shard_core",
            "web-terminal",
            "sundial",
            "filebrowser_http",
            "paperless-ngx_http",
            "immich_http",
        }
        assert out_services_http["filebrowser_http"]["loadBalancer"]["servers"] == [
            {"url": "http://filebrowser:80"}
        ]
        assert out_services_http["sundial"]["loadBalancer"]["servers"] == [
            {"url": "http://sundial:80/"}
        ]

        out_routers_http: dict = output["http"]["routers"]
        assert set(out_routers_http.keys()) == {
            "shard_core_private",
            "shard_core_public",
            "shard_core_management",
            "web-terminal",
            "traefik",
            "filebrowser_http",
            "filebrowser_http_html",
            "paperless-ngx_http",
            "paperless-ngx_http_html",
            "immich_http",
            "immich_http_html",
        }
        assert out_routers_http["filebrowser_http"]["service"] == "filebrowser_http"
        assert (
            out_routers_http["filebrowser_http_html"]["service"] == "filebrowser_http"
        )
        assert out_routers_http["web-terminal"]["service"] == "web-terminal"


async def test_core_routers_leave_the_checks_to_core(api_client):
    routers = _read_traefik_dyn()["http"]["routers"]

    assert routers["shard_core_private"]["middlewares"] == ["strip"]
    assert routers["shard_core_management"]["middlewares"] == ["strip"]
    assert routers["traefik"]["middlewares"] == ["auth-private"]


def test_traefik_dashboard_is_not_served_on_an_open_port():
    for config in ("traefik.yml", "traefik_no_ssl.yml"):
        static = yaml.safe_load((Path("data") / config).read_text())
        assert static["api"]["insecure"] is False, config


async def test_sundial_enabled_swaps_root_router(api_client):
    """The flag replaces web-terminal at `/` with Sundial — it does not add a
    second path. Only the root router's target changes; no new router or
    middleware is involved, since Sundial also serves at root natively."""
    with settings_override({"sundial": {"enabled": True}}):
        await write_traefik_dyn_config()
        output = _read_traefik_dyn()

    out_routers_http: dict = output["http"]["routers"]
    assert out_routers_http["web-terminal"]["service"] == "sundial"
    assert out_routers_http["web-terminal"]["rule"] == "PathPrefix(`/`)"
    assert (
        "sundial" not in out_routers_http
    ), "the flag swaps the root router, it does not add a second one"


def _write_app_meta(app_name: str):
    app_path = get_installed_apps_path() / app_name
    app_path.mkdir(parents=True, exist_ok=True)
    (app_path / "app_meta.json").write_text(
        json.dumps(
            {
                "v": "1.0",
                "app_version": "0.1.0",
                "name": app_name,
                "pretty_name": app_name,
                "icon": "icon.svg",
                "entrypoints": [
                    {
                        "container_name": app_name,
                        "container_port": 80,
                        "entrypoint_port": "http",
                    }
                ],
                "paths": {"": {"access": "public"}},
            }
        )
    )


async def _add_app_to_db(app_name: str, status: Status):
    async with db_conn() as conn:
        await db_installed_apps.insert(
            conn,
            {
                "name": app_name,
                "installation_reason": InstallationReason.CUSTOM.value,
                "status": status.value,
                "last_access": None,
            },
        )


def _read_traefik_dyn_config() -> dict:
    with open(
        Path(settings().path_root) / "core" / "traefik_dyn" / "traefik_dyn.yml", "r"
    ) as f:
        return yaml.safe_load(f)


async def test_app_with_missing_metadata_is_skipped(app_client, memory_logger):
    _write_app_meta("healthy_app")
    await _add_app_to_db("healthy_app", Status.RUNNING)
    await _add_app_to_db("broken_app", Status.RUNNING)

    await write_traefik_dyn_config()

    routers = _read_traefik_dyn_config()["http"]["routers"]
    assert "healthy_app_http" in routers
    assert "broken_app_http" not in routers
    assert [
        r
        for r in memory_logger.records
        if r.levelno == logging.WARNING and "broken_app" in r.getMessage()
    ]


async def test_uninstalling_app_is_not_routed(app_client):
    _write_app_meta("uninstalling_app")
    await _add_app_to_db("uninstalling_app", Status.UNINSTALLING)

    await write_traefik_dyn_config()

    assert "uninstalling_app_http" not in _read_traefik_dyn_config()["http"]["routers"]


def _covers(status_spec: list[str], code: int) -> bool:
    for entry in status_spec:
        if "-" in entry:
            low, high = (int(part) for part in entry.split("-"))
            if low <= code <= high:
                return True
        elif int(entry) == code:
            return True
    return False


async def test_app_error_leaves_client_errors_to_the_app(api_client):
    """The splash replaces the upstream body, so it may only claim statuses it renders
    something meaningful for: a server error, a container that is not up yet, and the
    forwardAuth rejection."""
    status_spec = _read_traefik_dyn()["http"]["middlewares"]["app-error"]["errors"][
        "status"
    ]

    for code in (500, 502, 503, 401):
        assert _covers(status_spec, code), code
    for code in (400, 403, 404, 409, 422):
        assert not _covers(status_spec, code), code


def _winning_router(routers: dict, app: str, accept: str | None) -> dict:
    """Return the app router Traefik would pick for this Accept header.

    Models Traefik's selection among the two routers that share an app's host
    rule: a router is a candidate when its Host matches (both do here) and,
    where its rule carries a HeadersRegexp(`Accept`, ...) clause, the Accept
    header is present and the regex is found in its value. The highest-priority
    candidate wins; priority 0 would mean rule-length sorting, but both app
    routers set an explicit priority.
    """
    candidates = []
    for key, router in routers.items():
        if key not in (f"{app}_http", f"{app}_http_html"):
            continue
        header_clause = re.search(
            r"HeadersRegexp\(`Accept`, `([^`]*)`\)", router["rule"]
        )
        if header_clause and (
            accept is None or not re.search(header_clause.group(1), accept)
        ):
            continue
        candidates.append(router)
    assert candidates, f"no router matched Accept={accept!r}"
    return max(candidates, key=lambda r: r["priority"])


async def test_router_choice_by_accept(api_client):
    """A browser navigation (Accept offers text/html) takes the splash chain;
    every other client — */*, a missing Accept, an API Accept — takes the
    auth-only router and keeps the app's own response. Also guards the exact
    v2.11 matcher spelling the whole split depends on."""
    routers = _read_traefik_dyn()["http"]["routers"]

    # The deployed proxy is Traefik v2.11, whose header matcher is the plural
    # HeadersRegexp; the singular HeaderRegexp is v3-only and would be dropped
    # as an unknown matcher, collapsing both Accept cases onto the catch-all.
    assert "HeadersRegexp(`Accept`" in routers["filebrowser_http_html"]["rule"]

    browser_accept = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    assert _winning_router(routers, "filebrowser", browser_accept)["middlewares"] == [
        "app-error",
        "auth",
    ]

    for accept in ("*/*", None, "application/json"):
        assert _winning_router(routers, "filebrowser", accept)["middlewares"] == [
            "auth"
        ], accept


async def test_mqtt_router_only_admits_mqtt_clients():
    app_meta_file = Path(__file__).parent / "mock_app_store/mock_app/app_meta.json"
    app_meta = AppMeta.model_validate(json.loads(app_meta_file.read_text()))
    portal = SafeIdentity(domain="myshard.org", id="abcdef123456", public_key_pem="")
    app_info = AppInfo(app_meta=app_meta, installed_app=InstalledApp(name="mock_app"))

    output = compile_config([app_info], portal).model_dump(exclude_none=True)

    router = output["tcp"]["routers"]["mock_app_mqtt"]
    assert router["tls"]["options"] == MQTT_TLS_OPTIONS
    assert output["tls"]["options"][MQTT_TLS_OPTIONS] == {"alpnProtocols": ["mqtt"]}
