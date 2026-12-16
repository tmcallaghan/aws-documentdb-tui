from __future__ import annotations

import asyncio

from botocore.stub import Stubber
from textual.widgets import DataTable, Static

from src.app import ClusterDetailScreen, DocDBApp, ElasticClusterDetailScreen
from src.aws.docdb import get_cluster_state
from src.ui import cluster_actions, operations
from src.ui.operations import Operation, format_elapsed, is_done
from src.ui.status import TRANSITIONAL_STYLE
from src.ui.views import cluster_detail, cluster_list
from tests.test_cluster_views import _patch_aws
from tests.test_docdb import ARN, FakeSession, _client

# --- rules and formatting ----------------------------------------------------


def test_format_elapsed_is_minutes_and_seconds():
    assert format_elapsed(0) == "00:00"
    assert format_elapsed(59.9) == "00:59"
    assert format_elapsed(462) == "07:42"
    assert format_elapsed(4503) == "75:03"  # minutes keep counting past an hour


def test_done_only_when_cluster_and_every_member_got_there():
    assert is_done("start", "available", {"i-1": "available", "i-2": "available"})
    assert not is_done("start", "available", {"i-1": "available", "i-2": "starting"})
    assert is_done("start", "active", {"shard-a": "active"})  # elastic
    assert not is_done("start", "starting", {})
    assert is_done("stop", "stopped", {"i-1": "stopped"})
    # right after the call the old status may still be reported: not done
    assert not is_done("stop", "available", {"i-1": "available"})


def test_elapsed_stops_when_finished():
    op = Operation(cluster={"type": "elastic", "id": "e"}, action="stop", started=100.0)
    assert op.elapsed(now=130.0) == 30.0
    op.finished = 145.0
    assert op.elapsed(now=999.0) == 45.0


# --- AWS call ----------------------------------------------------------------


def test_get_cluster_state_instance_based_and_elastic():
    docdb = _client("docdb")
    elastic = _client("docdb-elastic")
    with Stubber(docdb) as stub, Stubber(elastic) as estub:
        stub.add_response("describe_db_clusters", {"DBClusters": [
            {"DBClusterIdentifier": "prod", "Status": "starting"}]},
            {"DBClusterIdentifier": "prod"})
        stub.add_response("describe_db_instances", {"DBInstances": [
            {"DBInstanceIdentifier": "prod-1", "DBInstanceStatus": "available"},
            {"DBInstanceIdentifier": "prod-2", "DBInstanceStatus": "starting"},
        ]}, {"Filters": [{"Name": "db-cluster-id", "Values": ["prod"]}]})
        estub.add_response("get_cluster", {"cluster": {
            "clusterName": "e1", "clusterArn": ARN, "status": "STOPPING",
            "adminUserName": "a", "authType": "PLAIN_TEXT", "clusterEndpoint": "e",
            "createTime": "t", "kmsKeyId": "k", "preferredMaintenanceWindow": "w",
            "shardCapacity": 2, "shardCount": 1, "subnetIds": [], "vpcSecurityGroupIds": [],
            "shards": [{"shardId": "s1", "createTime": "t", "status": "STOPPED"}],
        }}, {"clusterArn": ARN})
        session = FakeSession({"docdb": docdb, "docdb-elastic": elastic})
        assert get_cluster_state(session, {"type": "instance-based", "id": "prod"}) == (
            "starting", {"prod-1": "available", "prod-2": "starting"})
        assert get_cluster_state(session, {"type": "elastic", "id": "e1", "arn": ARN}) == (
            "stopping", {"s1": "stopped"})
        stub.assert_no_pending_responses()
        estub.assert_no_pending_responses()


# --- TUI flow ----------------------------------------------------------------


class Cloud:
    """Fake live cluster states, a fake clock, and fast polling."""

    def __init__(self, monkeypatch, states: dict[str, tuple[str, dict[str, str]]]) -> None:
        self.states = states
        self.polls: list[str] = []
        self.clock = 1000.0
        self.fail = False
        monkeypatch.setattr(operations, "POLL_SECONDS", 0.05)
        monkeypatch.setattr(operations, "_now", lambda: self.clock)
        monkeypatch.setattr(operations, "get_cluster_state", self._state)
        monkeypatch.setattr(cluster_actions, "get_cluster_status",
                            lambda s, c: self.states[c["id"]][0])
        monkeypatch.setattr(cluster_actions, "start_cluster", lambda s, c: None)
        monkeypatch.setattr(cluster_actions, "stop_cluster", lambda s, c: None)

    def _state(self, session, cluster):
        self.polls.append(cluster["id"])
        if self.fail:
            raise RuntimeError("Throttling")
        return self.states[cluster["id"]]


def run_app(test):
    async def runner() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=(200, 50)) as pilot:
            await pilot.pause()
            await test(app, pilot)
    asyncio.run(runner())


async def _settle(app, pilot, seconds: float = 0.2) -> None:
    """Let a few polls run, then let the screen show them."""
    await asyncio.sleep(seconds)
    await app.workers.wait_for_complete()
    await pilot.pause()
    for name in ("ClusterListView", "ClusterDetailView", "ElasticClusterDetailView"):
        for view in app.screen.query(name):
            view._show_operations()
    await pilot.pause()


def _row(app, cluster_id: str) -> list:
    table = app.screen.query_one("#cluster-table", DataTable)
    rows = [table.get_row_at(i) for i in range(table.row_count)]
    return next(r for r in rows if str(r[0]) == cluster_id)


def _info(app, panel_id: str) -> str:
    return str(app.screen.query_one(panel_id, Static).content)


def test_stop_polls_only_that_cluster_and_times_it_until_done(monkeypatch):
    _patch_aws(monkeypatch)
    loads = []
    real_list = cluster_list.list_clusters
    monkeypatch.setattr(cluster_list, "list_clusters",
                        lambda s: loads.append(1) or real_list(s))
    cloud = Cloud(monkeypatch, {"Zeta": ("available", {"z-1": "available"})})

    async def test(app, pilot):
        assert len(loads) == 1
        await pilot.press("down", "down", "s", "y")  # Zeta
        cloud.states["Zeta"] = ("stopping", {"z-1": "stopping"})
        await _settle(app, pilot)
        row = _row(app, "Zeta")
        assert str(row[2]) == "stopping"
        assert str(row[3]) == "00:00" and str(row[3].style) == TRANSITIONAL_STYLE
        # only Zeta is polled, and the list isn't reloaded
        assert set(cloud.polls) == {"Zeta"} and len(cloud.polls) >= 2
        assert len(loads) == 1
        # the highlight stays on Zeta
        assert app.screen.query_one("#cluster-table", DataTable).cursor_row == 2

        cloud.clock += 65
        await _settle(app, pilot, 0)
        assert str(_row(app, "Zeta")[3]) == "01:05"

        cloud.states["Zeta"] = ("stopped", {"z-1": "stopped"})
        await _settle(app, pilot)
        row = _row(app, "Zeta")
        assert str(row[2]) == "stopped" and str(row[3]) == "01:05"
        assert str(row[3].style) == ""  # no longer running
        assert any(n.message == "Stopped cluster Zeta in 01:05 (now stopped)"
                   for n in app._notifications)

        # polling stopped, and the time no longer moves
        polls = len(cloud.polls)
        cloud.clock += 600
        await _settle(app, pilot, 0.3)
        assert len(cloud.polls) == polls
        assert str(_row(app, "Zeta")[3]) == "01:05"

        # still shown after a refresh
        await pilot.press("r")
        await pilot.pause()
        assert str(_row(app, "Zeta")[3]) == "01:05"

    run_app(test)


def test_waits_for_every_instance_and_shows_them_on_the_detail_screen(monkeypatch):
    _patch_aws(monkeypatch)
    monkeypatch.setattr(cluster_detail, "list_instances", lambda s, cid: [
        {"id": "alpha-1", "status": "stopped", "role": "Writer", "az": "a",
         "instance_class": "db.r6g.large"},
        {"id": "alpha-2", "status": "stopped", "role": "Reader", "az": "b",
         "instance_class": "db.r6g.large"},
    ])
    cloud = Cloud(monkeypatch, {"alpha": ("stopped", {})})

    async def test(app, pilot):
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert "  op secs             —" in _info(app, "#cluster-info").splitlines()

        await pilot.press("s", "y")
        cloud.states["alpha"] = ("available", {"alpha-1": "available", "alpha-2": "starting"})
        await _settle(app, pilot)
        lines = _info(app, "#cluster-info").splitlines()
        assert "  op secs             00:00" in lines
        assert "  Status              available" in lines
        table = app.screen.query_one("#instance-table", DataTable)
        assert [str(table.get_row_at(i)[1]) for i in range(2)] == ["available", "starting"]
        assert app.operations[("instance-based", "alpha")].finished is None  # a reader is not

        cloud.clock += 330
        cloud.states["alpha"] = ("available", {"alpha-1": "available", "alpha-2": "available"})
        await _settle(app, pilot)
        assert "  op secs             05:30" in _info(app, "#cluster-info").splitlines()
        assert [str(table.get_row_at(i)[1]) for i in range(2)] == ["available", "available"]

        # the time is kept for the cluster: the list shows it too
        await pilot.press("escape")
        await pilot.pause()
        assert str(_row(app, "alpha")[3]) == "05:30"

    run_app(test)


def test_elastic_detail_shows_cluster_and_shard_statuses(monkeypatch):
    _patch_aws(monkeypatch)
    cloud = Cloud(monkeypatch, {"beta-elastic": ("active", {})})

    async def test(app, pilot):
        await pilot.press("down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        await pilot.press("s", "y")
        cloud.states["beta-elastic"] = ("stopping", {"shard-a": "stopping",
                                                     "shard-b": "stopped"})
        await _settle(app, pilot)
        lines = _info(app, "#elastic-cluster-info").splitlines()
        assert "  op secs             00:00" in lines
        assert "  Status              stopping" in lines
        table = app.screen.query_one("#shard-table", DataTable)
        assert [str(table.get_row_at(i)[1]) for i in range(2)] == ["stopping", "stopped"]
        assert cloud.polls[0] == "beta-elastic"

    run_app(test)


def test_a_new_start_restarts_the_timer(monkeypatch):
    _patch_aws(monkeypatch)
    cloud = Cloud(monkeypatch, {"alpha": ("available", {})})

    async def test(app, pilot):
        await pilot.press("s", "y")
        cloud.clock += 90
        cloud.states["alpha"] = ("stopped", {})
        await _settle(app, pilot)
        assert str(_row(app, "alpha")[3]) == "01:30"

        await pilot.press("s", "y")  # start it again
        cloud.states["alpha"] = ("starting", {})
        await _settle(app, pilot)
        assert str(_row(app, "alpha")[3]) == "00:00"
        assert str(_row(app, "alpha")[2]) == "starting"

    run_app(test)


def test_poll_errors_are_reported_once_and_polling_continues(monkeypatch):
    _patch_aws(monkeypatch)
    cloud = Cloud(monkeypatch, {"alpha": ("available", {})})

    async def test(app, pilot):
        cloud.fail = True
        await pilot.press("s", "y")
        await _settle(app, pilot, 0.3)
        errors = [n.message for n in app._notifications if n.severity == "error"]
        assert errors == ["Could not check the status of cluster alpha: Throttling "
                          "(still retrying)"]
        assert len(cloud.polls) >= 2

        cloud.fail = False
        cloud.states["alpha"] = ("stopped", {})
        await _settle(app, pilot)
        assert app.operations[("instance-based", "alpha")].finished is not None

    run_app(test)


def test_the_screen_updates_itself_every_second(monkeypatch):
    _patch_aws(monkeypatch)
    cloud = Cloud(monkeypatch, {"alpha": ("available", {})})

    async def test(app, pilot):
        await pilot.press("s", "y")
        cloud.states["alpha"] = ("stopping", {})
        cloud.clock += 3
        await asyncio.sleep(1.3)  # no manual redraw: the 1-second timer does it
        await pilot.pause()
        assert str(_row(app, "alpha")[2]) == "stopping"
        assert str(_row(app, "alpha")[3]) == "00:03"

    run_app(test)
