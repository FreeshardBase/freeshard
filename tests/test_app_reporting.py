from contextlib import contextmanager
from datetime import date, timedelta, datetime, time
from unittest.mock import AsyncMock

import responses

from shard_core.database.connection import db_conn
from shard_core.database import app_usage as db_app_usage
from shard_core.data_model.app_usage import AppUsageTrack, AppUsageReport
from shard_core.service import app_usage_reporting
from tests.conftest import settings_override

CONTROLLER_BASE_URL = "https://freeshard-controller-mock"
APP_USAGE_URL = f"{CONTROLLER_BASE_URL}/api/telemetry/app_usage"


def _month_start(months_ago: int) -> date:
    """First day of the month `months_ago` completed months before this one."""
    d = date.today().replace(day=1)
    for _ in range(months_ago):
        d = (d - timedelta(days=1)).replace(day=1)
    return d


def _track_in(month_start: date, installed_apps: list[str]) -> AppUsageTrack:
    return AppUsageTrack(
        timestamp=datetime.combine(month_start, time(hour=1)),
        installed_apps=installed_apps,
    )


async def _insert(*tracks: AppUsageTrack):
    async with db_conn() as conn:
        await db_app_usage.truncate(conn)
        for t in tracks:
            await db_app_usage.insert(conn, t.model_dump())


class _Recorder:
    """Records the reports a run POSTs and drives the controller's responses.

    `status_for_call` maps the 1-based call index to the HTTP status to return,
    so a test can make e.g. the second month conflict.
    """

    def __init__(self, status_for_call):
        self._status_for_call = status_for_call
        self.urls: list[str] = []
        self.content_types: list[str | None] = []
        self.reports: list[AppUsageReport] = []

    def __call__(self, request):
        self.urls.append(request.url)
        self.content_types.append(request.headers.get("Content-Type"))
        self.reports.append(AppUsageReport.model_validate_json(request.body))
        return self._status_for_call(len(self.reports)), {}, ""

    @property
    def months(self) -> list[tuple[int, int]]:
        return [(r.year, r.month) for r in self.reports]


@contextmanager
def _controller_mock(status_for_call=lambda n: 201):
    recorder = _Recorder(status_for_call)
    with settings_override({"freeshard_controller": {"base_url": CONTROLLER_BASE_URL}}):
        with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
            rsps.add_callback(responses.POST, APP_USAGE_URL, callback=recorder)
            yield recorder


async def test_reports_to_the_controller_telemetry_path(app_client):
    last_month = _month_start(1)
    current_month = _month_start(0)
    await _insert(
        _track_in(last_month, ["foo", "bar"]),
        _track_in(last_month, ["foo"]),
        # a track in the still-running current month is never reported
        AppUsageTrack(
            timestamp=datetime.combine(current_month, time(hour=1)),
            installed_apps=["late"],
        ),
    )

    with _controller_mock() as recorder:
        await app_usage_reporting.report_app_usage()

        assert recorder.urls == [APP_USAGE_URL]
        # the controller parses the body as JSON, so the send must declare it
        assert recorder.content_types[0] == "application/json"
        report = recorder.reports[0]
        assert (report.year, report.month) == (last_month.year, last_month.month)
        assert report.usage["foo"] == 2
        assert report.usage["bar"] == 1
        assert "late" not in report.usage


async def test_backfills_missing_months_newest_first(app_client):
    months = [_month_start(1), _month_start(2), _month_start(3)]
    await _insert(*[_track_in(m, ["foo"]) for m in months])

    with _controller_mock() as recorder:
        await app_usage_reporting.report_app_usage()

        assert recorder.months == [(m.year, m.month) for m in months]


async def test_conflict_stops_the_walk(app_client):
    months = [_month_start(1), _month_start(2), _month_start(3)]
    await _insert(*[_track_in(m, ["foo"]) for m in months])

    # the second month conflicts, so the third (older) month is never attempted
    with _controller_mock(lambda n: 409 if n == 2 else 201) as recorder:
        await app_usage_reporting.report_app_usage()

        assert recorder.months == [
            (months[0].year, months[0].month),
            (months[1].year, months[1].month),
        ]


async def test_retries_a_transient_failure_then_continues(app_client):
    last_month = _month_start(1)
    await _insert(_track_in(last_month, ["foo"]))

    with _controller_mock(lambda n: 500 if n == 1 else 201) as recorder:
        await app_usage_reporting.report_app_usage()

        # first attempt fails, the retry succeeds — same month, sent twice
        assert recorder.months == [
            (last_month.year, last_month.month),
            (last_month.year, last_month.month),
        ]


async def test_sends_nothing_when_telemetry_disabled(app_client):
    await _insert(_track_in(_month_start(1), ["foo"]))

    with settings_override({"telemetry": {"enabled": False}}):
        with _controller_mock() as recorder:
            await app_usage_reporting.report_app_usage()

            assert recorder.reports == []


async def test_walk_stops_at_the_twelve_month_window(app_client):
    in_window = _month_start(12)
    out_of_window = _month_start(13)
    await _insert(
        _track_in(in_window, ["foo"]),
        _track_in(out_of_window, ["foo"]),
    )

    with _controller_mock() as recorder:
        await app_usage_reporting.report_app_usage()

        # the twelfth completed month is reported; the thirteenth is never reached
        assert recorder.months == [(in_window.year, in_window.month)]


async def test_persistent_failure_aborts_the_run(app_client, mocker):
    mocker.patch(
        "shard_core.service.app_usage_reporting.asyncio.sleep", new=AsyncMock()
    )
    last_month = _month_start(1)
    month_before = _month_start(2)
    await _insert(
        _track_in(last_month, ["foo"]),
        _track_in(month_before, ["foo"]),
    )

    with _controller_mock(lambda n: 500) as recorder:
        await app_usage_reporting.report_app_usage()

        # the first month retries the fixed number of times, then the run aborts
        # without reaching the older month
        assert recorder.months == [(last_month.year, last_month.month)] * 10
