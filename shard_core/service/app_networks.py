import json
import re
from dataclasses import dataclass

from shard_core.util.subprocess import subprocess

APP_NETWORK_PREFIX = "freeshard-app-"
LINK_NETWORK_PREFIX = "freeshard-link-"

CORE_PORTAL_ALIAS = "freeshard-core-portal"
DB_ALIAS = "freeshard-postgres"
_NETWORK_ID_RE = re.compile(r"[0-9a-f]{64}")
RESERVED_NAMES = frozenset({CORE_PORTAL_ALIAS, DB_ALIAS})


def app_network_name(app_name: str) -> str:
    return f"{APP_NETWORK_PREFIX}{app_name}"


def link_network_name(app_name: str) -> str:
    return f"{LINK_NETWORK_PREFIX}{app_name}"


@dataclass(frozen=True)
class NetworkRecord:
    """The network names one render of an app's template asked for.

    An empty record means the template does not use the `network` variables:
    the app is unmigrated and stays on `portal`.
    """

    app_network: str | None = None
    link_networks: frozenset[str] = frozenset()

    @property
    def migrated(self) -> bool:
        return self.app_network is not None


class NetworkNames:
    """Jinja `network` context variable of one render.

    Reading `app` or `link` records the name, it is not a plain read. Every accessor returns a name and writes it into this render's record, so
    the record lists exactly the networks the template referred to.
    """

    def __init__(self, app_name: str):
        self._app_name = app_name
        self._app_network: str | None = None
        self._link_networks: set[str] = set()

    @property
    def app(self) -> str:
        self._app_network = app_network_name(self._app_name)
        return self._app_network

    @property
    def link(self) -> str:
        return self.link_to(self._app_name)

    def link_to(self, app_name: str) -> str:
        name = link_network_name(app_name)
        self._link_networks.add(name)
        return name

    def record(self) -> NetworkRecord:
        return NetworkRecord(self._app_network, frozenset(self._link_networks))


_latest_records: dict[str, NetworkRecord] = {}


def remember_record(app_name: str, record: NetworkRecord) -> None:
    _latest_records[app_name] = record


def latest_record(app_name: str) -> NetworkRecord:
    """The record of the app's most recent render in this process; empty until it has been rendered since the process started."""
    return _latest_records.get(app_name, NetworkRecord())


def forget_record(app_name: str) -> None:
    _latest_records.pop(app_name, None)


class ComposeRuleViolation(Exception):
    """An app's resolved compose file breaks a rule core enforces on every app."""


def check_resolved_compose(app_name: str, config: dict) -> None:
    """Raise ComposeRuleViolation if `config`, the output of `docker compose
    config --format json`, breaks an isolation rule. The rule is named in the
    message."""
    own_network = app_network_name(app_name)
    services: dict = config.get("services") or {}

    for key, network in (config.get("networks") or {}).items():
        name = (network or {}).get("name") or key
        if _NETWORK_ID_RE.fullmatch(name):
            raise ComposeRuleViolation(
                f"network {key!r} is named by a network ID; networks must be named"
            )
        if name.startswith(APP_NETWORK_PREFIX) and name != own_network:
            raise ComposeRuleViolation(
                f"network {name!r} is another app's network; "
                f"an app may only join its own {own_network!r}"
            )

    for service_name, service in services.items():
        service = service or {}
        mode = service.get("network_mode")
        if mode and not _network_mode_allowed(mode, services):
            raise ComposeRuleViolation(
                f"service {service_name!r} sets network_mode {mode!r}; "
                "only 'none' or 'service:<service of this app>' is allowed"
            )

        claimed = {
            service_name,
            service.get("container_name"),
            service.get("hostname"),
        }
        for attachment in (service.get("networks") or {}).values():
            claimed.update((attachment or {}).get("aliases") or [])
        reserved = {c for c in claimed if c and c.lower() in RESERVED_NAMES}
        if reserved:
            raise ComposeRuleViolation(
                f"service {service_name!r} uses reserved name {sorted(reserved)[0]!r} "
                "as a service name, container name, hostname or network alias"
            )


def _network_mode_allowed(mode: str, services: dict) -> bool:
    if mode == "none":
        return True
    return mode.startswith("service:") and mode.removeprefix("service:") in services


async def assert_compose_allowed(app_name: str, compose: tuple[str, ...]) -> None:
    output = await subprocess(*compose, "config", "--format", "json")
    check_resolved_compose(app_name, json.loads(output))
