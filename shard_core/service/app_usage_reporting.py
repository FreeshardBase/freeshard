import asyncio
import logging
from datetime import datetime, date, timedelta

from requests import HTTPError
from starlette import status

from shard_core.database.connection import db_conn
from shard_core.database import installed_apps as db_installed_apps
from shard_core.database import app_usage as db_app_usage
from shard_core.data_model.app_meta import InstalledApp
from shard_core.data_model.app_usage import AppUsageTrack, AppUsageReport
from shard_core.settings import settings
from shard_core.service.freeshard_controller import post_json

log = logging.getLogger(__name__)

REPORTING_WINDOW_MONTHS = 12


async def track_currently_installed_apps():
    async with db_conn() as conn:
        all_apps_rows = await db_installed_apps.get_all(conn)
    all_apps = [InstalledApp.model_validate(a) for a in all_apps_rows]
    track = AppUsageTrack(
        timestamp=datetime.utcnow(), installed_apps=[app.name for app in all_apps]
    )
    async with db_conn() as conn:
        await db_app_usage.insert(conn, track.model_dump())
    log.debug(f"created app usage track for {len(track.installed_apps)} apps")


async def report_app_usage():
    if not settings().telemetry.enabled:
        return

    months_sent = 0
    month_end = date.today().replace(day=1)
    for _ in range(REPORTING_WINDOW_MONTHS):
        month_start = (month_end - timedelta(days=1)).replace(day=1)
        report = await _aggregate_month(month_start, month_end)
        if report is not None:
            if not await _send_report(report):
                break
            months_sent += 1
        month_end = month_start

    if months_sent:
        plural = "" if months_sent == 1 else "s"
        log.info(f"sent {months_sent} app usage report{plural}")


async def _aggregate_month(month_start: date, month_end: date) -> AppUsageReport | None:
    """Aggregate one month's tracks into a report, or None if the month is empty.

    `month_end` is exclusive — the first day of the following month.
    """
    start = datetime.combine(month_start, datetime.min.time())
    end = datetime.combine(month_end, datetime.min.time())

    async with db_conn() as conn:
        tracks = await db_app_usage.search_by_time_range(conn, start, end)

    if not tracks:
        return None

    report = AppUsageReport(year=month_start.year, month=month_start.month, usage={})
    for t in tracks:
        for app in t["installed_apps"]:
            report.usage[app] = report.usage.get(app, 0) + 1
    return report


async def _send_report(report: AppUsageReport) -> bool:
    """POST one month's report to the controller.

    Returns True to keep walking to the next older month, False to stop the
    walk. A 409 means the controller already holds this month (and therefore
    every month before it); a persistent send failure aborts the run so next
    month's run can try again. Both stop the walk.
    """
    label = f"{report.year}-{report.month:02d}"
    for i in range(10):
        response = await post_json("api/telemetry/app_usage", report.model_dump())
        if response.status_code == status.HTTP_409_CONFLICT:
            log.debug(f"controller already holds app usage for {label}, stopping walk")
            return False
        try:
            response.raise_for_status()
        except HTTPError:
            seconds_to_wait = i * 10
            log.info(
                f"error {response.status_code} while sending app usage report for "
                f"{label}, retrying in {seconds_to_wait}s"
            )
            await asyncio.sleep(seconds_to_wait)
            continue
        else:
            log.debug(f"sent app usage report for {label}")
            return True

    log.warning(f"giving up on app usage report for {label} after retries")
    return False
