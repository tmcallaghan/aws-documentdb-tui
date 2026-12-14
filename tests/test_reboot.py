from __future__ import annotations

import asyncio

from botocore.stub import Stubber
from textual.widgets import DataTable, Static

from src.app import ClusterDetailScreen, DocDBApp, ElasticClusterDetailScreen
from src.aws.docdb import get_instance_status, reboot_instance
from src.ui import cluster_actions
from src.ui.cluster_actions import cannot_reboot_message, reboot_question
from src.ui.dialogs import ConfirmDialog, MessageDialog
from src.ui.views import cluster_detail
from tests.test_cluster_views import _patch_aws
from tests.test_docdb import FakeSession, _client

# --- AWS calls ---------------------------------------------------------------


def test_get_instance_status_and_reboot_without_forced_failover():
    client = _client("docdb")
    with Stubber(client) as stub:
        stub.add_response("describe_db_instances", {"DBInstances": [
            {"DBInstanceIdentifier": "alpha-1", "DBInstanceStatus": "available"}]},
            {"DBInstanceIdentifier": "alpha-1"})
        # exact params: no ForceFailover
        stub.add_response("reboot_db_instance", {}, {"DBInstanceIdentifier": "alpha-1"})
        session = FakeSession({"docdb": client})
        assert get_instance_status(session, "alpha-1") == "available"
        reboot_instance(session, "alpha-1")
        stub.assert_no_pending_responses()


# --- messages ----------------------------------------------------------------


def test_cannot_reboot_message_explains_status():
    assert cannot_reboot_message("alpha-1", "rebooting") == (
        "Instance alpha-1 cannot be rebooted because it is already rebooting. "
        "Wait for it to finish and try again.")
    msg = cannot_reboot_message("alpha-1", "stopped")
    assert "'stopped'" in msg and "only be rebooted when it is available" in msg


def test_reboot_question_warns_about_the_writer():
    reader = reboot_question({"id": "alpha-2", "role": "Reader"})
    assert reader == ("Are you sure you want to reboot instance alpha-2? It is unavailable "
                      "while it reboots.")
    writer = reboot_question({"id": "alpha-1", "role": "Writer"})
    assert writer.startswith(reader.replace("alpha-2", "alpha-1"))
    assert "cluster's writer" in writer


# --- TUI flow ----------------------------------------------------------------


INSTANCES = [
    {"id": "alpha-1", "status": "available", "role": "Writer", "az": "a", "region": "r",
     "instance_class": "db.r6g.large", "parameter_group_status": "pending-reboot"},
    {"id": "alpha-2", "status": "available", "role": "Reader", "az": "b", "region": "r",
     "instance_class": "db.r6g.large", "parameter_group_status": "pending-reboot"},
]


class RebootRecorder:
    """Fake live-status/reboot calls, plus a count of instance list reloads."""

    def __init__(self, monkeypatch, live_status: dict[str, str]) -> None:
        self.live_status = live_status
        self.calls: list[tuple[str, str]] = []
        self.fail_reboot: Exception | None = None
        self.loads = 0
        monkeypatch.setattr(cluster_actions, "get_instance_status", self._status)
        monkeypatch.setattr(cluster_actions, "reboot_instance", self._reboot)
        monkeypatch.setattr(cluster_detail, "list_instances", self._list)

    def _list(self, session, cluster_id):
        self.loads += 1
        return [dict(i) for i in INSTANCES]

    def _status(self, session, instance_id):
        self.calls.append(("status", instance_id))
        return self.live_status[instance_id]

    def _reboot(self, session, instance_id):
        self.calls.append(("reboot", instance_id))
        if self.fail_reboot:
            raise self.fail_reboot


def run_detail(test):
    async def runner() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=(180, 40)) as pilot:
            await pilot.pause()
            await pilot.press("enter")  # open "alpha"
            await pilot.pause()
            assert isinstance(app.screen, ClusterDetailScreen)
            await test(app, pilot)
    asyncio.run(runner())


def _dialog_text(app) -> str:
    return str(app.screen.query_one(".dialog-message", Static).content)


def _instance_cursor(app) -> int:
    return app.screen.query_one("#instance-table", DataTable).cursor_row


def test_e_asks_first_and_no_is_default(monkeypatch):
    _patch_aws(monkeypatch)
    rec = RebootRecorder(monkeypatch, {"alpha-1": "available"})

    async def test(app, pilot):
        labels = [b.binding.description for b in app.screen.active_bindings.values()
                  if b.binding.show]
        assert "Reboot instance" in labels
        await pilot.press("e")  # highlighted: the writer
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        assert _dialog_text(app) == reboot_question(INSTANCES[0])
        assert app.focused.id == "no"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert rec.calls == [("status", "alpha-1")]

    run_detail(test)


def test_yes_reboots_highlighted_instance_and_refreshes(monkeypatch):
    _patch_aws(monkeypatch)
    rec = RebootRecorder(monkeypatch, {"alpha-2": "available"})

    async def test(app, pilot):
        await pilot.press("down", "e")
        await pilot.pause()
        assert _dialog_text(app) == reboot_question(INSTANCES[1])
        loads = rec.loads
        await pilot.press("y")
        await pilot.pause()
        assert rec.calls == [("status", "alpha-2"), ("reboot", "alpha-2")]
        assert isinstance(app.screen, ClusterDetailScreen)
        assert rec.loads == loads + 1  # instance list reloaded
        assert _instance_cursor(app) == 1  # highlight stays on the rebooted instance
        assert any(n.message == "Rebooting instance alpha-2" for n in app._notifications)

    run_detail(test)


def test_unavailable_instance_explains_and_does_nothing(monkeypatch):
    _patch_aws(monkeypatch)
    rec = RebootRecorder(monkeypatch, {"alpha-1": "rebooting", "alpha-2": "stopped"})

    async def test(app, pilot):
        await pilot.press("e")
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)
        assert "already rebooting" in _dialog_text(app)
        await pilot.press("enter", "down", "e")
        await pilot.pause()
        assert "'stopped'" in _dialog_text(app)
        assert not any(c[0] == "reboot" for c in rec.calls)

    run_detail(test)


def test_aws_errors_are_shown(monkeypatch):
    _patch_aws(monkeypatch)
    rec = RebootRecorder(monkeypatch, {"alpha-1": "available"})
    rec.fail_reboot = RuntimeError("InvalidDBInstanceState")

    async def test(app, pilot):
        await pilot.press("e", "y")
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)
        assert _dialog_text(app) == "Failed to reboot instance alpha-1: InvalidDBInstanceState"

        rec.live_status.clear()  # status lookup now raises KeyError
        await pilot.press("enter", "e")
        await pilot.pause()
        assert "Could not check the status of instance alpha-1" in _dialog_text(app)

    run_detail(test)


def test_unsafe_mode_reboots_without_asking_but_still_checks_status(monkeypatch):
    _patch_aws(monkeypatch)
    rec = RebootRecorder(monkeypatch, {"alpha-1": "available", "alpha-2": "rebooting"})

    async def test(app, pilot):
        await pilot.press("u", "e")
        await pilot.pause()
        assert not isinstance(app.screen, (ConfirmDialog, MessageDialog))
        assert rec.calls == [("status", "alpha-1"), ("reboot", "alpha-1")]
        assert any(n.message == "Rebooting instance alpha-1 (unsafe mode, no confirmation)"
                   and n.severity == "warning" for n in app._notifications)

        await pilot.press("down", "e")  # blocked statuses are still explained
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)
        assert "already rebooting" in _dialog_text(app)
        assert ("reboot", "alpha-2") not in rec.calls

        await pilot.press("enter", "u", "e")  # unsafe mode off again: asks
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)  # alpha-2 still rebooting
        await pilot.press("enter", "up", "e")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)

    run_detail(test)


def test_no_instances_notifies(monkeypatch):
    _patch_aws(monkeypatch)  # the patched cluster has no instances
    calls = []
    monkeypatch.setattr(cluster_actions, "get_instance_status",
                        lambda s, i: calls.append(i) or "available")

    async def test(app, pilot):
        await pilot.press("e")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert any(n.message == "No instance to reboot" for n in app._notifications)
        assert calls == []

    run_detail(test)


def test_e_does_nothing_on_elastic_detail(monkeypatch):
    _patch_aws(monkeypatch)
    calls = []
    monkeypatch.setattr(cluster_actions, "get_instance_status",
                        lambda s, i: calls.append(i) or "available")

    async def test(app, pilot):
        await pilot.press("escape", "down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        await pilot.press("e")
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        assert calls == []

    run_detail(test)
