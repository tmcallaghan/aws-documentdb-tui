from __future__ import annotations

import asyncio

from botocore.stub import Stubber
from textual.widgets import DataTable, OptionList, Static

from src.app import ClusterDetailScreen, DocDBApp
from src.aws.parameter_groups import (
    get_cluster_parameters,
    list_cluster_parameter_groups,
    set_cluster_parameter_group,
)
from src.ui import parameter_group_dialog
from src.ui.dialogs import ConfirmDialog, MessageDialog
from src.ui.parameter_group_dialog import (
    GroupPickerDialog,
    ParameterGroupDialog,
    comparable_groups,
    compare_parameters,
)
from src.ui.status import TRANSITIONAL_STYLE
from src.ui.views import cluster_detail
from tests.test_cluster_views import _patch_aws
from tests.test_docdb import FakeSession, _client

# --- AWS calls ---------------------------------------------------------------


def _group(name: str, family: str) -> dict:
    return {"DBClusterParameterGroupName": name, "DBParameterGroupFamily": family,
            "Description": f"{name} description"}


def test_list_cluster_parameter_groups_paginates():
    client = _client("docdb")
    with Stubber(client) as stub:
        stub.add_response("describe_db_cluster_parameter_groups", {
            "DBClusterParameterGroups": [_group("default.docdb8.0", "docdb8.0")],
            "Marker": "m",
        }, {})
        stub.add_response("describe_db_cluster_parameter_groups", {
            "DBClusterParameterGroups": [_group("default.aurora-postgresql15",
                                                "aurora-postgresql15")],
        }, {"Marker": "m"})
        groups = list_cluster_parameter_groups(FakeSession({"docdb": client}))
    assert groups == [
        {"name": "default.docdb8.0", "family": "docdb8.0",
         "description": "default.docdb8.0 description"},
        {"name": "default.aurora-postgresql15", "family": "aurora-postgresql15",
         "description": "default.aurora-postgresql15 description"},
    ]


def test_get_cluster_parameters_paginates_and_keeps_unset_values():
    client = _client("docdb")
    with Stubber(client) as stub:
        stub.add_response("describe_db_cluster_parameters", {
            "Parameters": [{"ParameterName": "tls", "ParameterValue": "enabled"}],
            "Marker": "m",
        }, {"DBClusterParameterGroupName": "pg"})
        stub.add_response("describe_db_cluster_parameters", {
            "Parameters": [{"ParameterName": "global_db_rpo"}],  # no value set
        }, {"DBClusterParameterGroupName": "pg", "Marker": "m"})
        parameters = get_cluster_parameters(FakeSession({"docdb": client}), "pg")
    assert parameters == {"tls": "enabled", "global_db_rpo": None}


def test_set_cluster_parameter_group_does_not_apply_other_pending_changes():
    client = _client("docdb")
    with Stubber(client) as stub:
        # exact params: no ApplyImmediately, which would also push through any
        # modifications waiting for the maintenance window
        stub.add_response(
            "modify_db_cluster",
            {"DBCluster": {"DBClusterIdentifier": "prod", "DBClusterParameterGroup": "new"}},
            {"DBClusterIdentifier": "prod", "DBClusterParameterGroupName": "new"},
        )
        cluster = set_cluster_parameter_group(FakeSession({"docdb": client}), "prod", "new")
        stub.assert_no_pending_responses()
    assert cluster["DBClusterParameterGroup"] == "new"


# --- comparison rules --------------------------------------------------------


GROUPS = [
    {"name": "tls-off", "family": "docdb8.0", "description": ""},
    {"name": "default.docdb8.0", "family": "docdb8.0", "description": ""},
    {"name": "Planner", "family": "docdb8.0", "description": ""},
    {"name": "default.docdb5.0", "family": "docdb5.0", "description": ""},
    {"name": "default.aurora-postgresql15", "family": "aurora-postgresql15",
     "description": ""},
]


def test_comparable_groups_same_family_without_current_sorted():
    assert comparable_groups(GROUPS, "tls-off") == (
        "docdb8.0", ["default.docdb8.0", "Planner"])
    assert comparable_groups(GROUPS, "default.docdb5.0") == ("docdb5.0", [])
    assert comparable_groups(GROUPS, "missing") == ("", [])


def test_compare_parameters_sorted_union_with_differences():
    current = {"tls": "disabled", "Audit": "x", "rpo": None, "only_current": "1"}
    other = {"tls": "enabled", "Audit": "x", "rpo": None, "only_other": "2"}
    assert compare_parameters(current, other) == [
        ("Audit", "x", "x", False),
        ("only_current", "1", None, True),
        ("only_other", None, "2", True),
        ("rpo", None, None, False),
        ("tls", "disabled", "enabled", True),
    ]


def test_compare_parameters_without_other_group():
    assert compare_parameters({"b": "2", "a": None}, None) == [
        ("a", None, None, False), ("b", "2", None, False)]


# --- TUI flow ----------------------------------------------------------------


PARAMETERS = {
    "pg": {"tls": "disabled", "planner_version": "3.0", "global_db_rpo": None},
    "pg-planner1": {"tls": "disabled", "planner_version": "1.0", "global_db_rpo": None},
    "pg-same": {"tls": "disabled", "planner_version": "3.0", "global_db_rpo": None},
}


class PgRecorder:
    """Fake parameter group AWS calls (the patched cluster uses group "pg")."""

    def __init__(self, monkeypatch) -> None:
        self.calls: list[tuple] = []
        self.fail_set: Exception | None = None
        monkeypatch.setattr(parameter_group_dialog, "list_cluster_parameter_groups",
                            self._list)
        monkeypatch.setattr(parameter_group_dialog, "get_cluster_parameters", self._get)
        monkeypatch.setattr(parameter_group_dialog, "set_cluster_parameter_group", self._set)

    def _list(self, session):
        self.calls.append(("list",))
        return [{"name": name, "family": "docdb8.0", "description": ""}
                for name in PARAMETERS] + [
            {"name": "aurora", "family": "aurora-postgresql15", "description": ""}]

    def _get(self, session, name):
        self.calls.append(("get", name))
        return PARAMETERS[name]

    def _set(self, session, cluster_id, name):
        self.calls.append(("set", cluster_id, name))
        if self.fail_set:
            raise self.fail_set
        return {}


def run_app(test):
    async def runner() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=(150, 45)) as pilot:
            await pilot.pause()
            await pilot.press("enter")  # open "alpha", the first cluster
            await pilot.pause()
            assert isinstance(app.screen, ClusterDetailScreen)
            await test(app, pilot)
    asyncio.run(runner())


def _table(app) -> DataTable:
    return app.screen.query_one("#pg-table", DataTable)


def _rows(app) -> list[list[str]]:
    table = _table(app)
    return [[str(c) for c in table.get_row_at(i)] for i in range(table.row_count)]


def _summary(app) -> str:
    return str(app.screen.query_one("#pg-summary", Static).content)


def _picker_names(app) -> list[str]:
    option_list = app.screen.query_one("#picker-list", OptionList)
    return [option_list.get_option_at_index(i).id for i in range(option_list.option_count)]


async def _compare_with(app, pilot, name: str) -> None:
    """Press c, move the picker's highlight to the group with the keyboard, press Enter."""
    await pilot.press("c")
    await pilot.pause()
    assert isinstance(app.screen, GroupPickerDialog)
    option_list = app.screen.query_one("#picker-list", OptionList)
    target = _picker_names(app).index(name)
    while option_list.highlighted != target:
        await pilot.press("down" if option_list.highlighted < target else "up")
    await pilot.press("enter")
    await pilot.pause()
    assert isinstance(app.screen, ParameterGroupDialog)


def _footer(app) -> dict[str, bool]:
    """Footer description -> enabled, for the popup's shown bindings."""
    return {b.binding.description: b.enabled
            for b in app.screen.active_bindings.values() if b.binding.show}


def test_p_shows_current_parameters_sorted_by_name(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, ParameterGroupDialog)
        title = str(app.screen.query_one("#pg-title", Static).content)
        assert title == "Cluster alpha uses parameter group pg (docdb8.0)"
        assert [str(c.label) for c in _table(app).columns.values()] == ["Parameter", "pg"]
        assert _rows(app) == [
            ["global_db_rpo", "—"], ["planner_version", "3.0"], ["tls", "disabled"]]
        assert _summary(app) == "Press c to compare with another parameter group."
        # nothing to apply yet; Esc closes
        assert _footer(app) == {"Close": True, "Compare": True, "Apply compared group": False}
        assert rec.calls == [("get", "pg"), ("list",)]

        await pilot.press("a")  # disabled: does nothing
        await pilot.pause()
        assert isinstance(app.screen, ParameterGroupDialog)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)

    run_app(test)


def test_compare_highlights_differences_and_caches(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        await _compare_with(app, pilot, "pg-planner1")
        assert [str(c.label) for c in _table(app).columns.values()] == [
            "Parameter", "pg", "pg-planner1"]
        assert _rows(app) == [
            ["global_db_rpo", "—", "—"],
            ["planner_version", "3.0", "1.0"],
            ["tls", "disabled", "disabled"],
        ]
        styles = [[str(c.style) for c in _table(app).get_row_at(i)[1:]] for i in range(3)]
        assert styles == [["", ""], [TRANSITIONAL_STYLE, TRANSITIONAL_STYLE], ["", ""]]
        assert _summary(app).startswith("1 of 3 parameters differ (highlighted).")

        await _compare_with(app, pilot, "pg-same")
        assert _summary(app).startswith("No differences: all 3 parameters match.")
        await _compare_with(app, pilot, "pg-planner1")  # cached: no refetch
        assert _footer(app) == {"Stop comparing": True, "Compare": True,
                                "Apply compared group": True}
        await pilot.press("escape")  # back to the current group alone
        await pilot.pause()
        assert isinstance(app.screen, ParameterGroupDialog)
        assert [str(c.label) for c in _table(app).columns.values()] == ["Parameter", "pg"]
        assert _summary(app) == "Press c to compare with another parameter group."
        await pilot.press("escape")  # now closes the popup
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert rec.calls == [("get", "pg"), ("list",), ("get", "pg-planner1"),
                             ("get", "pg-same")]

    run_app(test)


def test_apply_asks_first_no_is_default(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        await _compare_with(app, pilot, "pg-planner1")
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        message = str(app.screen.query_one(".dialog-message", Static).content)
        assert message.startswith("Are you sure you want to change the parameter group of "
                                  "cluster alpha from pg to pg-planner1?")
        assert app.focused.id == "no"
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ParameterGroupDialog)
        assert not any(c[0] == "set" for c in rec.calls)

    run_app(test)


def test_apply_switches_group_and_refreshes(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)
    detail_calls = []
    real_detail = cluster_detail.get_cluster_detail

    def counting_detail(session, cluster_id):
        detail_calls.append(cluster_id)
        return real_detail(session, cluster_id)

    monkeypatch.setattr(cluster_detail, "get_cluster_detail", counting_detail)

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        # opening the detail screen, then the live lookup of the current group
        assert detail_calls == ["alpha", "alpha"]
        await _compare_with(app, pilot, "pg-planner1")
        await pilot.press("a", "y")
        await pilot.pause()
        assert ("set", "alpha", "pg-planner1") in rec.calls
        assert isinstance(app.screen, ClusterDetailScreen)
        assert detail_calls == ["alpha", "alpha", "alpha"]  # detail screen reloaded
        assert any("now uses parameter group pg-planner1" in n.message
                   for n in app._notifications)

    run_app(test)


def test_apply_failure_is_shown_and_dialog_stays(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)
    rec.fail_set = RuntimeError("InvalidDBClusterStateFault: cluster is stopped")

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        await _compare_with(app, pilot, "pg-planner1")
        await pilot.press("a", "y")
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)
        message = str(app.screen.query_one(".dialog-message", Static).content)
        assert message == ("Failed to change the parameter group of cluster alpha: "
                           "InvalidDBClusterStateFault: cluster is stopped")
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ParameterGroupDialog)

    run_app(test)


def test_c_lists_other_groups_of_the_family_and_esc_cancels(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        assert isinstance(app.screen, GroupPickerDialog)
        # same family only, current group excluded, sorted by name
        assert _picker_names(app) == ["pg-planner1", "pg-same"]
        assert app.screen.query_one("#picker-list", OptionList).highlighted == 0
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ParameterGroupDialog)
        assert len(_table(app).columns) == 2
        assert rec.calls == [("get", "pg"), ("list",)]  # nothing compared

        # while comparing, Esc in the picker also returns to no comparison
        await _compare_with(app, pilot, "pg-same")
        await pilot.press("c")
        await pilot.pause()
        # the compared group is highlighted when the picker reopens
        assert app.screen.query_one("#picker-list", OptionList).highlighted == 1
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ParameterGroupDialog)
        assert len(_table(app).columns) == 2
        assert _footer(app)["Apply compared group"] is False

    run_app(test)


def test_picker_scrolls_through_many_groups(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)
    many = [f"pg-{i:02d}" for i in range(40)]
    for name in many:
        PARAMETERS.setdefault(name, {"tls": "enabled"})
    monkeypatch.setattr(rec, "_list", lambda session: [
        {"name": name, "family": "docdb8.0", "description": ""}
        for name in ["pg"] + many])
    monkeypatch.setattr(parameter_group_dialog, "list_cluster_parameter_groups", rec._list)

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        await _compare_with(app, pilot, "pg-39")  # last one: needs scrolling
        assert [str(c.label) for c in _table(app).columns.values()] == [
            "Parameter", "pg", "pg-39"]
        assert _rows(app)[2] == ["tls", "disabled", "enabled"]

    try:
        run_app(test)
    finally:
        for name in many:
            PARAMETERS.pop(name, None)


def test_load_errors_are_reported(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)

    def no_groups(session):
        raise RuntimeError("AccessDenied: rds:DescribeDBClusterParameterGroups")

    async def test(app, pilot):
        monkeypatch.setattr(parameter_group_dialog, "list_cluster_parameter_groups",
                            no_groups)
        await pilot.press("p")
        await pilot.pause()
        # current parameters still shown, just nothing to compare with
        assert _rows(app)[1] == ["planner_version", "3.0"]
        assert _summary(app) == "No other parameter groups to compare with."
        assert _footer(app)["Compare"] is False
        await pilot.press("c")  # disabled: no picker
        await pilot.pause()
        assert isinstance(app.screen, ParameterGroupDialog)
        assert any("Error listing parameter groups: AccessDenied" in n.message
                   for n in app._notifications)
        await pilot.press("escape")
        await pilot.pause()

        def no_parameters(session, name):
            raise RuntimeError("AccessDenied: rds:DescribeDBClusterParameters")

        monkeypatch.setattr(parameter_group_dialog, "get_cluster_parameters", no_parameters)
        await pilot.press("p")
        await pilot.pause()
        title = str(app.screen.query_one("#pg-title", Static).content)
        assert title == ("Could not load parameter group pg: "
                         "AccessDenied: rds:DescribeDBClusterParameters")
        assert _table(app).row_count == 0
        await pilot.press("escape")
        await pilot.pause()

        def no_detail(session, cluster_id):
            raise RuntimeError("throttled")

        monkeypatch.setattr(cluster_detail, "get_cluster_detail", no_detail)
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, MessageDialog)
        assert "Could not look up the parameter group of cluster alpha: throttled" in str(
            app.screen.query_one(".dialog-message", Static).content)

    run_app(test)
    assert rec.calls == [("get", "pg")]


def test_compared_group_load_error_stays_on_current_group(monkeypatch):
    _patch_aws(monkeypatch)
    rec = PgRecorder(monkeypatch)
    real_get = rec._get

    def get(session, name):
        if name == "pg-planner1":
            raise RuntimeError("AccessDenied: rds:DescribeDBClusterParameters")
        return real_get(session, name)

    monkeypatch.setattr(parameter_group_dialog, "get_cluster_parameters", get)

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        await _compare_with(app, pilot, "pg-planner1")
        assert len(_table(app).columns) == 2
        assert _footer(app)["Apply compared group"] is False
        assert any("Error loading parameter group pg-planner1: AccessDenied" in n.message
                   for n in app._notifications)

    run_app(test)
