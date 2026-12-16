from __future__ import annotations

import asyncio

import pytest
from botocore.stub import Stubber
from textual.widgets import Button, Static

from src.app import ClusterDetailScreen, DocDBApp, ElasticClusterDetailScreen
from src.aws.docdb import get_cluster_status, start_cluster, stop_cluster
from src.ui import cluster_actions, operations
from src.ui.cluster_actions import cannot_change_message, state_change_for
from src.ui.dialogs import ConfirmDialog, MessageDialog
from tests.test_cluster_views import _patch_aws
from tests.test_docdb import ARN, FakeSession, _client

# --- status rules ------------------------------------------------------------


@pytest.mark.parametrize("status, action", [
    ("stopped", "start"),
    ("available", "stop"),
    ("active", "stop"),  # elastic clusters report "active" when running
    ("starting", None),
    ("stopping", None),
    ("modifying", None),
    ("creating", None),
])
def test_state_change_for(status, action):
    assert state_change_for(status) == action


def test_cannot_change_message_explains_status():
    msg = cannot_change_message("prod", "modifying")
    assert "prod" in msg and "'modifying'" in msg
    assert "stopped" in msg and "available" in msg
    assert "already starting" in cannot_change_message("prod", "starting")


# --- AWS calls ---------------------------------------------------------------


def test_instance_based_status_start_stop():
    client = _client("docdb")
    cluster = {"type": "instance-based", "id": "prod"}
    with Stubber(client) as stub:
        stub.add_response("describe_db_clusters",
                          {"DBClusters": [{"DBClusterIdentifier": "prod", "Status": "stopped"}]},
                          {"DBClusterIdentifier": "prod"})
        stub.add_response("start_db_cluster", {}, {"DBClusterIdentifier": "prod"})
        stub.add_response("stop_db_cluster", {}, {"DBClusterIdentifier": "prod"})
        session = FakeSession({"docdb": client})
        assert get_cluster_status(session, cluster) == "stopped"
        start_cluster(session, cluster)
        stop_cluster(session, cluster)
        stub.assert_no_pending_responses()


def test_elastic_status_start_stop():
    client = _client("docdb-elastic")
    cluster = {"type": "elastic", "id": "e1", "arn": ARN}

    def response(status: str) -> dict:
        return {"cluster": {
            "clusterName": "e1", "clusterArn": ARN, "status": status,
            "adminUserName": "a", "authType": "PLAIN_TEXT", "clusterEndpoint": "e",
            "createTime": "t", "kmsKeyId": "k", "preferredMaintenanceWindow": "w",
            "shardCapacity": 2, "shardCount": 1, "subnetIds": [], "vpcSecurityGroupIds": [],
        }}

    with Stubber(client) as stub:
        stub.add_response("get_cluster", response("ACTIVE"), {"clusterArn": ARN})
        stub.add_response("start_cluster", response("STARTING"), {"clusterArn": ARN})
        stub.add_response("stop_cluster", response("STOPPING"), {"clusterArn": ARN})
        session = FakeSession({"docdb-elastic": client})
        assert get_cluster_status(session, cluster) == "active"
        start_cluster(session, cluster)
        stop_cluster(session, cluster)
        stub.assert_no_pending_responses()


# --- TUI flow ----------------------------------------------------------------


class Recorder:
    """Fake live-status/start/stop functions that record what was called."""

    def __init__(self, monkeypatch, live_status: dict[str, str]) -> None:
        self.live_status = live_status
        self.calls: list[tuple[str, str]] = []
        monkeypatch.setattr(cluster_actions, "get_cluster_status", self._status)
        monkeypatch.setattr(cluster_actions, "start_cluster", self._start)
        monkeypatch.setattr(cluster_actions, "stop_cluster", self._stop)
        # the background poll after a start/stop sees the same live status
        monkeypatch.setattr(operations, "get_cluster_state",
                            lambda s, c: (self.live_status.get(c["id"], "unknown"), {}))

    def _status(self, session, cluster):
        self.calls.append(("status", cluster["id"]))
        return self.live_status[cluster["id"]]

    def _start(self, session, cluster):
        self.calls.append(("start", cluster["id"]))

    def _stop(self, session, cluster):
        self.calls.append(("stop", cluster["id"]))


def _dialog_text(app) -> str:
    return str(app.screen.query_one(".dialog-message", Static).content)


def run_app(test):
    async def runner() -> None:
        app = DocDBApp(session=None)
        async with app.run_test() as pilot:
            await pilot.pause()
            await test(app, pilot)
    asyncio.run(runner())


def test_stale_screen_uses_live_status_and_no_is_default(monkeypatch):
    _patch_aws(monkeypatch)  # screen shows alpha as "available"
    rec = Recorder(monkeypatch, {"alpha": "stopped"})  # ...but it's really stopped

    async def test(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        assert _dialog_text(app) == "Are you sure you want to start cluster alpha?"
        assert app.focused.id == "no"
        await pilot.press("enter")  # accept the default: No
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmDialog)
        assert rec.calls == [("status", "alpha")]

    run_app(test)


def test_yes_stops_available_cluster_and_keeps_cursor(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"Zeta": "available"})

    async def test(app, pilot):
        await pilot.press("down", "down", "s")  # Zeta is the third row
        await pilot.pause()
        assert _dialog_text(app) == "Are you sure you want to stop cluster Zeta?"
        await pilot.press("left", "enter")  # move to Yes
        await pilot.pause()
        assert rec.calls == [("status", "Zeta"), ("stop", "Zeta")]
        assert not isinstance(app.screen, ConfirmDialog)
        assert app.screen.query_one("#cluster-table").cursor_row == 2
        assert any("Stopping cluster Zeta" in n.message for n in app._notifications)

    run_app(test)


def test_y_key_confirms_and_escape_cancels(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"beta-elastic": "active"})

    async def test(app, pilot):
        await pilot.press("down", "s")
        await pilot.pause()
        assert _dialog_text(app) == "Are you sure you want to stop cluster beta-elastic?"
        await pilot.press("escape")
        await pilot.pause()
        await pilot.press("s")
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()
        assert [c for c in rec.calls if c[0] != "status"] == [("stop", "beta-elastic")]

    run_app(test)


def test_other_status_explains_and_does_nothing(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"alpha": "modifying"})

    async def test(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)
        assert "'modifying'" in _dialog_text(app)
        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, MessageDialog)
        assert rec.calls == [("status", "alpha")]

    run_app(test)


def test_aws_errors_are_shown(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"alpha": "stopped"})

    def fail(session, cluster):
        raise RuntimeError("InvalidDBClusterStateFault")

    monkeypatch.setattr(cluster_actions, "start_cluster", fail)

    async def test(app, pilot):
        await pilot.press("s")
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)
        assert "Failed to start cluster alpha: InvalidDBClusterStateFault" in _dialog_text(app)

        rec.live_status.clear()  # status lookup now raises KeyError
        await pilot.press("enter", "s")
        await pilot.pause()
        assert "Could not check the status of cluster alpha" in _dialog_text(app)

    run_app(test)


def test_start_stop_from_detail_screens(monkeypatch):
    _patch_aws(monkeypatch)
    rec = Recorder(monkeypatch, {"alpha": "stopped", "beta-elastic": "stopped"})

    async def test(app, pilot):
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        await pilot.press("s")
        await pilot.pause()
        assert _dialog_text(app) == "Are you sure you want to start cluster alpha?"
        await pilot.press("y")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)

        await pilot.press("escape", "down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        await pilot.press("s")
        await pilot.pause()
        assert _dialog_text(app) == "Are you sure you want to start cluster beta-elastic?"
        assert isinstance(app.focused, Button) and app.focused.id == "no"
        await pilot.press("y")
        await pilot.pause()
        assert [c for c in rec.calls if c[0] != "status"] == [
            ("start", "alpha"), ("start", "beta-elastic"),
        ]

    run_app(test)
