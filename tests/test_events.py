from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from botocore.stub import Stubber
from textual.widgets import DataTable, Static

from src.app import ClusterDetailScreen, DocDBApp, ElasticClusterDetailScreen
from src.aws.events import MAX_EVENT_HOURS, list_events
from src.ui import events_dialog
from src.ui.events_dialog import ELASTIC_NO_EVENTS, EventsDialog, lookback_label
from src.ui.views import cluster_detail
from tests.test_cluster_views import _patch_aws
from tests.test_docdb import FakeSession, _client


def _utc(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 14, hour, minute, tzinfo=timezone.utc)


# --- AWS calls ---------------------------------------------------------------


def test_list_events_filters_by_source_paginates_and_sorts_newest_first():
    client = _client("docdb")
    params = {"SourceType": "db-instance", "SourceIdentifier": "alpha-1", "Duration": 2880}
    with Stubber(client) as stub:
        stub.add_response("describe_events", {"Events": [
            {"Date": _utc(9), "EventCategories": ["availability"],
             "Message": "DB instance shutdown"},
        ], "Marker": "m"}, params)
        stub.add_response("describe_events", {"Events": [
            {"Date": _utc(10), "Message": "DB instance restarted"},  # no categories
        ]}, {**params, "Marker": "m"})
        events = list_events(FakeSession({"docdb": client}), "db-instance", "alpha-1", 48)
        stub.assert_no_pending_responses()
    assert events == [
        {"time": _utc(10), "categories": [], "message": "DB instance restarted"},
        {"time": _utc(9), "categories": ["availability"], "message": "DB instance shutdown"},
    ]


def test_lookback_label():
    assert lookback_label(24) == "24 hours (1 day)"
    assert lookback_label(MAX_EVENT_HOURS) == "336 hours (14 days)"


# --- TUI flow ----------------------------------------------------------------


class EventRecorder:
    """Fake list_events that records each (source type, id, hours) request."""

    def __init__(self, monkeypatch) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self.error: Exception | None = None
        monkeypatch.setattr(events_dialog, "list_events", self._list)

    def _list(self, session, source_type, source_id, hours):
        self.calls.append((source_type, source_id, hours))
        if self.error:
            raise self.error
        return [
            {"time": _utc(19, 41), "categories": ["availability"],
             "message": f"{source_id} restarted"},
            {"time": _utc(18, 45), "categories": [], "message": "Updated parameter group"},
        ]


def run_app(test, size=(150, 45)):
    async def runner() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await test(app, pilot)
    asyncio.run(runner())


def _title(app) -> str:
    return str(app.screen.query_one("#events-title", Static).content)


def _summary(app) -> str:
    return str(app.screen.query_one("#events-summary", Static).content)


def _rows(app) -> list[list[str]]:
    table = app.screen.query_one("#events-table", DataTable)
    return [[str(c) for c in table.get_row_at(i)] for i in range(table.row_count)]


def _enabled(app, description: str) -> bool:
    return [b.enabled for b in app.screen.active_bindings.values()
            if b.binding.description == description][0]


def test_v_on_cluster_list_shows_last_24_hours_for_the_cluster(monkeypatch):
    _patch_aws(monkeypatch)
    rec = EventRecorder(monkeypatch)

    async def test(app, pilot):
        await pilot.press("v")  # highlighted: alpha
        await pilot.pause()
        assert isinstance(app.screen, EventsDialog)
        assert _title(app) == "Events for cluster alpha: last 24 hours (1 day)"
        table = app.screen.query_one("#events-table", DataTable)
        assert [str(c.label) for c in table.columns.values()] == [
            "Time", "Categories", "Message"]
        assert _rows(app) == [
            ["2026-12-14 19:41:00 UTC", "availability", "alpha restarted"],
            ["2026-12-14 18:45:00 UTC", "—", "Updated parameter group"],
        ]
        assert _summary(app).startswith("2 events, newest first.")
        assert rec.calls == [("db-cluster", "alpha", 24)]
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, EventsDialog)

    run_app(test)


def test_plus_and_minus_change_lookback_by_a_day_within_14_days(monkeypatch):
    _patch_aws(monkeypatch)
    rec = EventRecorder(monkeypatch)

    async def test(app, pilot):
        await pilot.press("v")
        await pilot.pause()
        assert not _enabled(app, "24h less")  # already at the minimum
        await pilot.press("minus")
        await pilot.pause()
        assert rec.calls == [("db-cluster", "alpha", 24)]  # no refetch

        await pilot.press("plus", "plus")
        await pilot.pause()
        assert _title(app) == "Events for cluster alpha: last 72 hours (3 days)"
        await pilot.press("minus")
        await pilot.pause()
        assert [c[2] for c in rec.calls] == [24, 48, 72, 48]

        await pilot.press(*["plus"] * 20)  # past the 14-day maximum
        await pilot.pause()
        assert _title(app) == "Events for cluster alpha: last 336 hours (14 days)"
        assert rec.calls[-1][2] == MAX_EVENT_HOURS
        assert max(c[2] for c in rec.calls) == MAX_EVENT_HOURS
        assert not _enabled(app, "24h more") and _enabled(app, "24h less")

    run_app(test)


def test_no_events_and_errors_are_explained(monkeypatch):
    _patch_aws(monkeypatch)
    rec = EventRecorder(monkeypatch)
    monkeypatch.setattr(rec, "_list", lambda *a: [])
    monkeypatch.setattr(events_dialog, "list_events", rec._list)

    async def test(app, pilot):
        await pilot.press("v")
        await pilot.pause()
        assert _rows(app) == []
        assert _summary(app).startswith("No events in this period.")
        await pilot.press("escape")
        await pilot.pause()

        def boom(*args):
            raise RuntimeError("AccessDenied: rds:DescribeEvents")

        monkeypatch.setattr(events_dialog, "list_events", boom)
        await pilot.press("v")
        await pilot.pause()
        assert _summary(app) == "Could not load events: AccessDenied: rds:DescribeEvents"
        assert _rows(app) == []

    run_app(test)


def test_v_on_elastic_cluster_explains_there_are_no_events(monkeypatch):
    _patch_aws(monkeypatch)
    rec = EventRecorder(monkeypatch)

    async def test(app, pilot):
        await pilot.press("down", "v")  # beta-elastic on the list
        await pilot.pause()
        assert not isinstance(app.screen, EventsDialog)
        await pilot.press("enter")  # its detail screen
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        await pilot.press("v")
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        messages = [n.message for n in app._notifications]
        assert messages.count(ELASTIC_NO_EVENTS) == 2
        assert rec.calls == []

    run_app(test)


def test_v_on_detail_screen_shows_highlighted_instance(monkeypatch):
    _patch_aws(monkeypatch)
    rec = EventRecorder(monkeypatch)
    monkeypatch.setattr(cluster_detail, "list_instances", lambda s, cid: [
        {"id": "alpha-1", "status": "available", "role": "Writer", "az": "a",
         "instance_class": "db.r6g.large"},
        {"id": "alpha-2", "status": "available", "role": "Reader", "az": "b",
         "instance_class": "db.r6g.large"},
    ])

    async def test(app, pilot):
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        await pilot.press("down", "v")
        await pilot.pause()
        assert isinstance(app.screen, EventsDialog)
        assert _title(app) == "Events for instance alpha-2: last 24 hours (1 day)"
        assert rec.calls == [("db-instance", "alpha-2", 24)]
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)

    run_app(test, size=(180, 45))


def test_v_on_detail_screen_without_instances_notifies(monkeypatch):
    _patch_aws(monkeypatch)  # the patched cluster has no instances
    rec = EventRecorder(monkeypatch)

    async def test(app, pilot):
        await pilot.press("enter", "v")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert any(n.message == "No instance to show events for" for n in app._notifications)
        assert rec.calls == []

    run_app(test)
