import asyncio
import json
import logging
import time
from collections import defaultdict
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import Literal

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion

import shard_core.data_model.profile
from shard_core.database.connection import db_conn
from shard_core.database import installed_apps as db_installed_apps
from shard_core.service import app_networks, memory_pressure, pause_metrics
from shard_core.data_model.app_meta import (
    Status,
    AppMeta,
    InstalledApp,
    InstalledAppWithMeta,
)
from shard_core.settings import settings
from shard_core.util import signals
from shard_core.util.misc import get_freeshard_version, throttle
from shard_core.util.subprocess import subprocess, SubprocessError, app_compose_command

log = logging.getLogger(__name__)


def _app_compose(name: str) -> tuple[str, ...]:
    return app_compose_command(get_installed_apps_path() / name)


async def docker_create_app_containers(name: str):
    log.debug(f"creating containers for app {name}")
    await app_networks.assert_compose_allowed(name, _app_compose(name))
    await subprocess(*_app_compose(name), "up", "--no-start")


ContainerState = Literal["running", "paused", "exited", "missing"]

# Statuses a lifecycle revive may act on. Transitional/terminal ones
# (INSTALLING, *_QUEUED, UNINSTALLING, REINSTALLING, ERROR) must never be
# started, or the control tick recreates containers mid-uninstall/reinstall.
_REVIVABLE_STATUS = (Status.STOPPED, Status.RUNNING, Status.DOWN, Status.PAUSED)

# Per-app op lock serializing revive against teardown: start_app and the
# uninstall worker both take it, so a wake-on-access or control-tick revive can
# never recreate a container the uninstall worker just removed (issue #185).
_app_op_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def app_op_lock(name: str) -> asyncio.Lock:
    return _app_op_locks[name]


async def get_app_container_state(name: str) -> ContainerState:
    """Real docker state of an app's containers: running | paused | exited | missing.

    Reads the daemon rather than the stored app status, so a caller can revive an
    app whose containers changed state out-of-band (crash, OOM, core-upgrade
    converge stop) while the database still says PAUSED or RUNNING.
    """
    compose = _app_compose(name)
    try:
        ids_out = await subprocess(*compose, "ps", "-a", "-q")
        ids = [line.strip() for line in ids_out.splitlines() if line.strip()]
        if not ids:
            return "missing"
        states_out = await subprocess(
            "docker", "inspect", "--format", "{{.State.Status}}", *ids
        )
    except SubprocessError:
        return "missing"
    states = [line.strip() for line in states_out.splitlines() if line.strip()]
    if any(s == "paused" for s in states):
        return "paused"
    if states and all(s == "running" for s in states):
        return "running"
    return "exited"


async def _compose_up(name: str):
    await app_networks.assert_compose_allowed(name, _app_compose(name))
    try:
        await subprocess(*_app_compose(name), "up", "-d")
    except SubprocessError as e:
        if "network" in str(e) and "not found" in str(e):
            log.warning(
                f"stale network reference for app {name=}, recreating containers"
            )
            await subprocess(*_app_compose(name), "down")
            await subprocess(*_app_compose(name), "up", "-d")
        elif "Conflict" in str(e) and "already in use" in str(e):
            log.warning(f"stale containers for app {name=}, removing and recreating")
            await subprocess(*_app_compose(name), "down")
            await subprocess(*_app_compose(name), "up", "-d")
        else:
            raise


async def _do_unpause(name: str):
    unpause_started = time.monotonic()
    await subprocess(*_app_compose(name), "unpause")
    pause_metrics.record_unpause_latency((time.monotonic() - unpause_started) * 1000)
    pause_metrics.record_app_transition(name, Status.PAUSED, Status.RUNNING)


async def _mark_running(name: str):
    async with db_conn() as conn:
        await db_installed_apps.update_status(conn, name, Status.RUNNING)
    await signals.on_apps_update.send_async()


async def _refuse_app(name: str, violation: app_networks.ComposeRuleViolation):
    log.warning(f"refusing to start app {name=}: {violation}")
    async with db_conn() as conn:
        await db_installed_apps.update_status(
            conn, name, Status.ERROR, f"compose rule violated: {violation}"
        )
    await signals.on_apps_update.send_async()


@throttle(5)
async def start_app(name: str) -> None:
    """Bring a revivable app up, deciding from the real container state.

    The single revive primitive for wake-on-access and the always-on control
    tick. It acts only on a revivable app (see _REVIVABLE_STATUS) and dispatches
    on the real container state, not the stored status, so an app that exited
    out-of-band while the database still says PAUSED still starts (via up) rather
    than erroring on unpause. Idempotent: an already-running stack is a no-op.

    Holds the per-app op lock so a revive can never race the uninstall worker's
    teardown and recreate a container it just removed (issue #185).
    """
    async with app_op_lock(name):
        async with db_conn() as conn:
            app = await db_installed_apps.get_by_name(conn, name)
        db_status = app["status"] if app else None
        if db_status not in _REVIVABLE_STATUS:
            log.debug(f"app {name=} has {db_status=}, skipping start")
            return

        try:
            await _revive(name, db_status)
        except app_networks.ComposeRuleViolation as violation:
            await _refuse_app(name, violation)


async def _revive(name: str, db_status: Status) -> None:
    state = await get_app_container_state(name)

    if state == "running":
        if db_status != Status.RUNNING:
            log.warning(
                f"app {name=} container is running but db says {db_status=}; reconciling"
            )
            await _mark_running(name)
        return

    if state == "paused":
        if db_status != Status.PAUSED:
            log.warning(
                f"app {name=} container is paused but db says {db_status=}; unpausing"
            )
        log.debug(f"unpausing app {name=}")
        try:
            await _do_unpause(name)
        except SubprocessError:
            # a partially-paused stack (some containers already exited) can't
            # be revived by unpause — fall back to a plain start
            log.warning(f"unpause failed for {name=}, starting instead")
            await _compose_up(name)
        await _mark_running(name)
        return

    # exited / created / missing
    if db_status in (Status.RUNNING, Status.PAUSED):
        log.warning(
            f"app {name=} container is {state} but db says {db_status=}; starting it"
        )
    log.debug(f"starting app {name=}")
    await _compose_up(name)
    await _mark_running(name)


async def docker_pause_app(name: str):
    """Freeze a RUNNING app's containers and page their memory out to swap."""
    async with db_conn() as conn:
        app = await db_installed_apps.get_by_name(conn, name)
        app_status = app["status"] if app else None
    if app_status == Status.RUNNING:
        log.debug(f"pausing app {name=}")
        pause_started = time.monotonic()
        await subprocess(*_app_compose(name), "pause")
        await memory_pressure.reclaim_compose_stack(name)
        pause_metrics.record_pause_latency((time.monotonic() - pause_started) * 1000)
        pause_metrics.record_app_transition(name, Status.RUNNING, Status.PAUSED)
        async with db_conn() as conn:
            await db_installed_apps.update_status(conn, name, Status.PAUSED)
        await signals.on_apps_update.send_async()
    else:
        log.debug(f"app {name=} has {app_status=}, skipping pause")


async def docker_unpause_app(name: str):
    async with db_conn() as conn:
        app = await db_installed_apps.get_by_name(conn, name)
        app_status = app["status"] if app else None
    if app_status == Status.PAUSED:
        log.debug(f"unpausing app {name=}")
        await _do_unpause(name)
        await _mark_running(name)
    else:
        log.debug(f"app {name=} has {app_status=}, skipping unpause")


async def _unfreeze_for_teardown(name: str):
    """Unpause the stack if the daemon says it is frozen.

    Decided from the real container state rather than the stored status: a frozen
    container can be neither stopped nor removed, and the status the teardown sees
    is often not PAUSED — during a reinstall it reads REINSTALLING, and on a shard
    already tripped up by that it reads ERROR (issue #199). Costs one daemon
    round-trip per teardown.

    Deliberately not _do_unpause: this stack is on its way down, not to RUNNING,
    so it must not enter the pause-tier transition metrics.
    """
    if await get_app_container_state(name) != "paused":
        return
    try:
        await subprocess(*_app_compose(name), "unpause")
    except SubprocessError as e:
        # a partially-paused stack rejects unpause; the teardown still has to run
        log.warning(f"unpause before teardown failed for {name=}: {e!r}")


async def docker_stop_app(name: str, set_status: bool = True):
    async with db_conn() as conn:
        app = await db_installed_apps.get_by_name(conn, name)
        app_status = app["status"] if app else None
    if app_status in [Status.RUNNING, Status.PAUSED, Status.UNINSTALLING]:
        await _unfreeze_for_teardown(name)
        await subprocess(*_app_compose(name), "stop")
        if set_status:
            pause_metrics.record_app_transition(
                name, Status(app_status), Status.STOPPED
            )
            async with db_conn() as conn:
                await db_installed_apps.update_status(conn, name, Status.STOPPED)
        await signals.on_apps_update.send_async()
    else:
        log.debug(f"app {name=} has {app_status=}, skipping stop")


async def docker_shutdown_app(name: str, set_status: bool = True, force: bool = False):
    async with db_conn() as conn:
        app = await db_installed_apps.get_by_name(conn, name)
        app_status = app["status"] if app else None
    if force or app_status in [Status.STOPPED, Status.UNINSTALLING]:
        await _unfreeze_for_teardown(name)
        await subprocess(*_app_compose(name), "down")
        if set_status:
            async with db_conn() as conn:
                await db_installed_apps.update_status(conn, name, Status.DOWN)
        await signals.on_apps_update.send_async()
    else:
        log.debug(f"app {name=} has {app_status=}, skipping shutdown")


async def docker_stop_all_apps():
    async with db_conn() as conn:
        all_apps = await db_installed_apps.get_all(conn)
    apps = [InstalledApp.model_validate(a) for a in all_apps]
    tasks = [docker_stop_app(app.name) for app in apps]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for app, result in zip(apps, results):
        if isinstance(result, Exception):
            log.error(f"Error stopping app {app.name}: {result}")


async def docker_shutdown_all_apps(force: bool = False):
    async with db_conn() as conn:
        all_apps = await db_installed_apps.get_all(conn)
    apps = [InstalledApp.model_validate(a) for a in all_apps]
    tasks = [docker_shutdown_app(app.name, force=force) for app in apps]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for app, result in zip(apps, results):
        if isinstance(result, Exception):
            log.error(f"Error shutting down app {app.name}: {result}")


def get_installed_apps_path() -> Path:
    return Path(settings().path_root) / "core" / "installed_apps"


def get_app_metadata(app_name: str) -> AppMeta:
    app_path = get_installed_apps_path() / app_name
    if not app_path.exists():
        raise MetadataNotFound(app_name)
    try:
        with open(app_path / "app_meta.json") as f:
            return AppMeta.model_validate(json.load(f))
    except (OSError, ValueError, KeyError) as e:
        # ValueError covers undecodable files and pydantic's ValidationError;
        # KeyError is an unknown format version from the migration loop.
        raise MetadataNotFound(f"{app_name}: {e!r}") from e


def freeshard_version_is_compatible(
    minimum_freeshard_version: SpecifierSet | None,
) -> bool:
    """Whether the running shard satisfies an app's minimum_freeshard_version.

    The requirement is a PEP 440 specifier set (e.g. ">=0.41.0"), so an app can
    in principle express more than a floor. None (no declared requirement) is
    always compatible. AppMeta already guarantees the specifier itself is
    valid (validated at install time, see validate_app_zip), so the only
    remaining failure mode is an unreadable running version, which we treat as
    incompatible: we cannot confirm the shard satisfies the requirement, so we
    fail safe rather than run an app that may be broken.
    """
    if not minimum_freeshard_version:
        return True
    try:
        return get_freeshard_version() in minimum_freeshard_version
    except (InvalidVersion, PackageNotFoundError) as e:
        log.warning(
            "cannot compare freeshard version against requirement %r (%s); "
            "treating app as incompatible",
            minimum_freeshard_version,
            e,
        )
        return False


async def size_is_compatible(app_size) -> bool:
    try:
        profile = await shard_core.data_model.profile.get_profile()
    except KeyError:
        return False
    if profile is None:
        return True
    vm_size = profile.vm_size
    return vm_size >= app_size


def enrich_installed_app_with_meta(installed_app: InstalledApp) -> InstalledAppWithMeta:
    try:
        metadata = get_app_metadata(installed_app.name)
    except MetadataNotFound:
        metadata = None
    return InstalledAppWithMeta(**installed_app.model_dump(), meta=metadata)


async def docker_prune_images(apply_filter=True):
    command = ["docker", "image", "prune", "-fa"]
    if apply_filter:
        command.extend(["--filter", f"until={settings().apps.pruning.max_age}h"])
    try:
        stdout = await subprocess(*command)
    except SubprocessError as e:
        log.error(f"failed to prune docker images: {e}")
        return
    lines = stdout.splitlines()
    log.info(f"docker images pruned, {lines[-1]}")
    return lines[-1]


async def scheduled_docker_prune_images():
    if not settings().apps.pruning.enabled:
        log.info("docker image pruning is disabled, skipping")
        return
    await docker_prune_images()


class MetadataNotFound(Exception):
    pass
