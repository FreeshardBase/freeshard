import asyncio
import logging
import shutil
from contextlib import suppress
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel

from shard_core.database.connection import db_conn
from shard_core.database import installed_apps as db_installed_apps
from shard_core.data_model.app_meta import Status
from shard_core.service import app_networks
from shard_core.service.app_tools import (
    app_op_lock,
    get_app_container_state,
    get_installed_apps_path,
    docker_create_app_containers,
    docker_stop_app,
    docker_shutdown_app,
)
from shard_core.settings import settings
from shard_core.util import signals
from shard_core.util.subprocess import ComposeFileNotFound
from .app_zip import extract_app_zip, validate_app_zip
from .exceptions import AppDoesNotExist, AppTeardownFailed
from .util import (
    update_app_status,
    render_docker_compose_template,
    write_traefik_dyn_config,
    get_app_from_db,
    assert_app_status,
)

log = logging.getLogger(__name__)


class InstallationTask(BaseModel):
    app_name: str
    task_type: Literal[
        "install from store", "install from zip", "uninstall", "reinstall"
    ]

    def __str__(self):
        return f'"{self.task_type}" task for {self.app_name}'


class InstallationWorker:
    def __init__(self):
        self._task_queue: asyncio.Queue[InstallationTask] = asyncio.Queue()
        self.is_started = False
        self.current_task = None
        self._task = None

    def enqueue(self, task: InstallationTask):
        self._task_queue.put_nowait(task)
        log.debug(f"enqueued {task}, queue size: {self._task_queue.qsize()}")

    def start(self):
        if not self.is_started:
            self.is_started = True
            self._task = asyncio.create_task(self._run(), name="InstallationWorker")
            log.debug("started InstallationWorker")

    def stop(self):
        if self.is_started:
            self.is_started = False
            self._task.cancel()
            log.debug("stopped InstallationWorker")

    async def wait(self):
        with suppress(asyncio.CancelledError):
            await self._task

    async def _run(self):
        while True:
            self.current_task = await self._task_queue.get()
            log.info(f"processing {self.current_task}")
            try:
                if self.current_task.task_type == "install from store":
                    await _install_app_from_store(self.current_task.app_name)
                elif self.current_task.task_type == "install from zip":
                    await _install_app_from_existing_zip(self.current_task.app_name)
                elif self.current_task.task_type == "uninstall":
                    await _uninstall_app(self.current_task.app_name)
                elif self.current_task.task_type == "reinstall":
                    await _reinstall_app(self.current_task.app_name)
                log.info(f"finished {self.current_task}")
            except Exception as e:
                log.error(f"Error during {self.current_task}: {e}")
            finally:
                self._task_queue.task_done()
                self.current_task = None


installation_worker = InstallationWorker()


async def _install_app_from_store(app_name: str):
    installed_app = await get_app_from_db(app_name)
    assert_app_status(installed_app, Status.INSTALLATION_QUEUED)
    await update_app_status(installed_app.name, Status.INSTALLING)
    try:
        zip_file = await _download_app_zip(installed_app.name)
        await _install_app_from_zip(installed_app, zip_file)
        await update_app_status(installed_app.name, Status.STOPPED)
    except Exception as e:
        await update_app_status(installed_app.name, Status.ERROR, message=repr(e))
        signals.on_app_install_error.send((e, app_name))


async def _install_app_from_existing_zip(app_name: str):
    installed_app = await get_app_from_db(app_name)
    assert_app_status(installed_app, Status.INSTALLATION_QUEUED)
    await update_app_status(installed_app.name, Status.INSTALLING)
    try:
        zip_file = (
            get_installed_apps_path() / installed_app.name / f"{installed_app.name}.zip"
        )
        await _install_app_from_zip(installed_app, zip_file)
        await update_app_status(installed_app.name, Status.STOPPED)
    except Exception as e:
        await update_app_status(installed_app.name, Status.ERROR, message=repr(e))
        signals.on_app_install_error.send((e, app_name))


async def _uninstall_app(app_name: str):
    # Held across the whole teardown so a concurrent wake/control-tick revive
    # (start_app) can't recreate a container between our stop and row removal.
    async with app_op_lock(app_name):
        try:
            await update_app_status(app_name, Status.UNINSTALLING)
        except KeyError:
            log.warning(
                f"during uninstallation of {app_name}: app not found in database"
            )

        try:
            await docker_stop_app(app_name)
            await docker_shutdown_app(app_name)
        except Exception as e:
            log.error(f"Error while shutting down app {app_name}: {e!r}")

        log.debug(f"deleting app data for {app_name}")
        shutil.rmtree(Path(get_installed_apps_path() / app_name), ignore_errors=True)
        app_networks.forget_record(app_name)
        log.debug(f"removing app {app_name} from database")
        async with db_conn() as conn:
            # cascades to the app's oidc client and its codes and tokens
            await db_installed_apps.remove(conn, app_name)
        await write_traefik_dyn_config()
        await signals.on_apps_update.send_async()
        log.info(f"uninstalled {app_name}")


async def _teardown_left_containers(app_name: str) -> bool:
    try:
        return await get_app_container_state(app_name) != "missing"
    except ComposeFileNotFound:
        return False


async def _reinstall_app(app_name: str):
    # Held across teardown and rmtree for the same reason as _uninstall_app: a
    # concurrent wake/control-tick revive must not recreate what we removed.
    async with app_op_lock(app_name):
        installed_app = await get_app_from_db(app_name)
        assert_app_status(installed_app, Status.REINSTALLATION_QUEUED)
        await update_app_status(installed_app.name, Status.REINSTALLING)

        try:
            # force, because the status is REINSTALLING by now and no teardown
            # gate accepts it (issue #199)
            await docker_shutdown_app(app_name, set_status=False, force=True)
        except ComposeFileNotFound:
            log.warning(f"app {app_name} has no compose file, nothing to tear down")
        except Exception as e:
            log.error(f"Error while shutting down app {app_name}: {e!r}")

        try:
            if await _teardown_left_containers(app_name):
                raise AppTeardownFailed(app_name)

            log.debug(f"deleting app data for {app_name}")
            shutil.rmtree(
                Path(get_installed_apps_path() / app_name), ignore_errors=True
            )
            zip_file = await _download_app_zip(installed_app.name)
            await _install_app_from_zip(installed_app, zip_file)
            await update_app_status(installed_app.name, Status.STOPPED)
        except Exception as e:
            await update_app_status(installed_app.name, Status.ERROR, message=repr(e))
            signals.on_app_install_error.send((e, app_name))


async def _install_app_from_zip(installed_app, zip_file):
    # Every install path funnels through here, so this is the one place that
    # guarantees the gate runs for a store app too, not just a custom upload
    # (the upload endpoint already calls validate_app_zip once, earlier, to
    # fail the HTTP request fast — this is belt-and-suspenders for that path,
    # and the only gate at all for store installs and reinstalls).
    validate_app_zip(zip_file)
    extract_app_zip(zip_file, zip_file.parent)
    await signals.on_apps_update.send_async()
    zip_file.unlink()

    await render_docker_compose_template(installed_app)
    await docker_create_app_containers(installed_app.name)
    await write_traefik_dyn_config()


async def _download_app_zip(name: str) -> Path:
    app_store = settings().apps.app_store
    url = f"{app_store.base_url}/{app_store.container_name}/master/all_apps/{name}/{name}.zip"
    async with httpx.AsyncClient() as client:
        response = await client.get(url)
        if response.status_code != 200:
            raise AppDoesNotExist(url)
        zip_file = get_installed_apps_path() / name / f"{name}.zip"
        zip_file.parent.mkdir(parents=True, exist_ok=True)
        with open(zip_file, "wb") as f:
            f.write(response.content)
    log.debug(f"downloaded {name} to {zip_file}")
    return zip_file
