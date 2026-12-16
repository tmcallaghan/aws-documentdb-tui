from __future__ import annotations

from typing import Any, Optional

import boto3
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, VerticalScroll
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Static

from src.aws.cloudwatch import get_instance_metrics, get_volume_bytes_used
from src.aws.docdb import get_cluster_detail, list_instances
from src.ui.cluster_actions import (
    reboot_instance_with_check,
    skip_confirmation,
    toggle_cluster_state,
)
from src.ui.dialogs import MessageDialog
from src.ui.events_dialog import EventsDialog
from src.ui.find import ask_find, find_terms, find_title, highlight, row_matches
from src.ui.operations import OP_SECS_LABEL, get_operation, op_secs_text, poll_versions
from src.ui.parameter_group_dialog import ParameterGroupDialog
from src.ui.sorting import (
    SortState,
    arrow,
    get_sort_state,
    natural_key,
    pick_sort_column,
    restore_cursor,
    sort_order,
    sort_value,
)
from src.ui.status import label_rows, parameter_group_status_text, status_text
from src.utils import format_datetime, format_gb, format_number


def _days(value: int | None) -> str:
    return "—" if value is None else f"{value} day(s)"


def _dcu_utilization(metrics: dict[str, float]) -> str:
    """Serverless capacity and utilization as "DCUs/percent"; "—" if not serverless."""
    dcu = metrics.get("serverless_dcu")
    util = metrics.get("dcu_utilization")
    if dcu is None and util is None:
        return "—"
    return f"{format_number(dcu)}/{format_number(util)}"


def _dcu_sort_key(metrics: dict[str, float]) -> tuple[float, float] | None:
    """Sort by DCUs, then utilization; None if not serverless."""
    dcu = metrics.get("serverless_dcu")
    util = metrics.get("dcu_utilization")
    if dcu is None and util is None:
        return None
    return (-1.0 if dcu is None else dcu, -1.0 if util is None else util)


INSTANCE_COLUMNS = (
    "Instance", "Status", "Role", "AZ", "Instance Class",
    "PG Status", "CPU %", "Connections", "Replica Lag (ms)", "Read IOPS", "Write IOPS",
    "DCU/Util %",
)
TITLE = "Instances"
STATUS_COL = INSTANCE_COLUMNS.index("Status")
# sorting by role puts the writer first
ROLE_ORDER = {"Writer": 0, "Reader": 1}


class ClusterDetailView(Container):
    DEFAULT_CSS = """
    ClusterDetailView {
        layout: vertical;
    }
    #cluster-info {
        height: auto;
        max-height: 16;
    }
    #instance-section-title {
        height: auto;
        margin-top: 1;
        margin-bottom: 1;
    }
    #instance-table {
        height: 1fr;
    }
    """

    # two "escape" bindings so the footer says what it does; check_action
    # enables only the one that applies
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("escape", "clear_find", "Clear find"),
        Binding("r", "refresh", "Refresh"),
        Binding("s", "toggle_state", "Start/Stop"),
        # "S" skips the confirmation, but only in unsafe mode (otherwise same as "s")
        Binding("S,shift+s", "toggle_state(True)", "Start/Stop now", show=False),
        Binding("p", "show_parameters", "Parameters"),
        Binding("e", "reboot_instance", "Reboot instance"),
        Binding("v", "show_events", "Instance events"),
        Binding("o", "sort", "Sort"),
        Binding("O,shift+o", "reverse_sort", "Reverse sort", show=False),
        Binding("f", "find", "Find"),
    ]

    def __init__(self, session: boto3.Session, cluster_id: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_id = cluster_id
        # rows of the instance table, in order
        self._instances: list[dict] = []
        self._instance_rows: list[tuple[dict, list[Any], list[Any]]] = []
        self._cluster_key = ("instance-based", cluster_id)
        # info panel rows (without op secs), and the poll result (Operation.version) shown
        self._info_rows: list[tuple[str, str | Text]] = []
        self._applied: int | None = None
        # the active find; every visit to the screen starts without one
        self._find: Optional[str] = None

    def compose(self) -> ComposeResult:
        yield Static(id="cluster-info")
        yield Static(TITLE, id="instance-section-title", classes="title")
        yield DataTable(id="instance-table")

    def on_mount(self) -> None:
        table = self.query_one("#instance-table", DataTable)
        table.cursor_type = "row"
        # let the yellow status color show on the highlighted row
        table.cursor_foreground_priority = "renderable"
        self._load_data()
        self.set_interval(1, self._show_operations)

    def _load_data(self) -> None:
        info_panel = self.query_one("#cluster-info", Static)

        try:
            detail = get_cluster_detail(self.session, self.cluster_id)
            # a CloudWatch failure only loses the storage figure, not the whole panel
            try:
                bytes_used = get_volume_bytes_used(self.session, [self.cluster_id]).get(
                    self.cluster_id
                )
            except Exception as e:
                bytes_used = None
                self.notify(f"Error loading storage metrics: {e}", severity="error")
            storage_gb = "—" if bytes_used is None else f"{format_gb(bytes_used)} GB"

            pg = Text.assemble(
                f"{detail['parameter_group']} (",
                parameter_group_status_text(detail["parameter_group_status"]),
                ")",
            )
            rows = [
                ("Cluster", detail["id"]),
                ("Type", "Instance-based"),
                ("Region", detail["region"] or "—"),
                ("Status", status_text(detail["status"])),
                ("Engine", detail["engine_version"]),
                ("Storage Type", detail["storage_type"]),
                ("Storage (GB)", storage_gb),
                ("Instances", str(detail["instance_count"])),
                ("Parameter Group", pg),
                ("Endpoint", f"{detail['endpoint']}:{detail['port']}"),
                ("Reader Endpoint", f"{detail['reader_endpoint']}:{detail['port']}"),
                ("ARN", detail["arn"] or "—"),
                ("Backup Retention", _days(detail["backup_retention"])),
                ("Created", format_datetime(detail["create_time"])),
            ]
            if detail["serverless_max_dcu"] is not None:
                rows.append((
                    "Serverless DCU",
                    f"min {detail['serverless_min_dcu']:g} / max {detail['serverless_max_dcu']:g}",
                ))
            self._info_rows = rows
        except Exception as e:
            self._info_rows = []
            info_panel.update(f"  Error loading cluster: {e}")

        self._load_instances()
        # what was just loaded is newer than any earlier poll result
        self._applied = poll_versions(self.app).get(self._cluster_key)
        self._show_info()

    def _show_info(self) -> None:
        if self._info_rows:
            op = get_operation(self.app, {"type": "instance-based", "id": self.cluster_id})
            self.query_one("#cluster-info", Static).update(
                label_rows(self._info_rows + [(OP_SECS_LABEL, op_secs_text(op))]))

    def _show_operations(self) -> None:
        """Once a second: tick op secs, and show each new polled status."""
        op = get_operation(self.app, {"type": "instance-based", "id": self.cluster_id})
        if op is None:
            return
        terms = find_terms(self._find)
        status_changed = False
        if op.status is not None and op.version != self._applied:
            self._applied = op.version
            self._info_rows = [
                (label, status_text(op.status) if label == "Status" else value)
                for label, value in self._info_rows
            ]
            table = self.query_one("#instance-table", DataTable)
            for row, inst in enumerate(self._instances):
                status = op.members.get(inst["id"])
                if status is None or row >= table.row_count:
                    continue
                inst["status"] = status
                for row_inst, cells, keys in self._instance_rows:
                    if row_inst is inst:
                        cells[STATUS_COL] = status_text(status)
                        keys[STATUS_COL] = status
                table.update_cell_at(Coordinate(row, STATUS_COL),
                                     highlight(status_text(status), terms), update_width=True)
                status_changed = True
        if status_changed and terms:
            # a new status may make an instance match the find, or stop matching it
            self._render_instances()
        self._show_info()

    def _load_instances(self) -> None:
        # (instance, cells, sort keys) per instance; _render_instances sorts and shows them
        self._instance_rows = []
        try:
            instances = sorted(list_instances(self.session, self.cluster_id),
                               key=lambda inst: natural_key(inst["id"]))
            # a CloudWatch failure only loses the metric columns, not the instance list
            try:
                metrics = get_instance_metrics(self.session, [inst["id"] for inst in instances])
            except Exception as e:
                metrics = {}
                self.notify(f"Error loading instance metrics: {e}", severity="error")

            for inst in instances:
                m = metrics.get(inst["id"], {})
                pg_status = inst.get("parameter_group_status", "—")
                self._instance_rows.append((inst, [
                    inst["id"],
                    status_text(inst["status"]),
                    inst["role"],
                    inst["az"] or "—",
                    inst["instance_class"],
                    parameter_group_status_text(pg_status),
                    Text(format_number(m.get("cpu_percent")), justify="right"),
                    Text(format_number(m.get("connections"), 0), justify="right"),
                    Text(format_number(m.get("replica_lag_ms"), 0), justify="right"),
                    Text(format_number(m.get("read_iops")), justify="right"),
                    Text(format_number(m.get("write_iops")), justify="right"),
                    Text(_dcu_utilization(m), justify="right"),
                ], [
                    natural_key(inst["id"]),
                    inst["status"],
                    ROLE_ORDER.get(inst["role"], len(ROLE_ORDER)),
                    sort_value(inst["az"]),
                    sort_value(inst["instance_class"]),
                    sort_value(pg_status),
                    m.get("cpu_percent"),
                    m.get("connections"),
                    m.get("replica_lag_ms"),
                    m.get("read_iops"),
                    m.get("write_iops"),
                    _dcu_sort_key(m),
                ]))
        except Exception as e:
            self.notify(f"Error loading instances: {e}", severity="error")
        self._render_instances()

    def _sort_state(self) -> SortState:
        return get_sort_state(self.app, "instances", INSTANCE_COLUMNS.index("Role"))

    def _render_instances(self) -> None:
        """Show the loaded instances matching the find, in the current sort order."""
        table = self.query_one("#instance-table", DataTable)
        cursor_row = table.cursor_row
        selected = (
            self._instances[cursor_row]["id"]
            if 0 <= cursor_row < len(self._instances) else None
        )
        state = self._sort_state()
        order = sort_order([keys for _inst, _cells, keys in self._instance_rows], state)
        terms = find_terms(self._find)
        shown = [i for i in order if row_matches(self._instance_rows[i][1], terms)]
        self._instances = [self._instance_rows[i][0] for i in shown]
        table.clear(columns=True)
        table.add_columns(*(name + arrow(state, i) for i, name in enumerate(INSTANCE_COLUMNS)))
        for i in shown:
            table.add_row(*(highlight(cell, terms) for cell in self._instance_rows[i][1]))
        self.query_one("#instance-section-title", Static).update(
            find_title(TITLE, self._find, len(shown), len(order)))
        restore_cursor(table, [inst["id"] for inst in self._instances], selected, cursor_row)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "go_back":
            return self._find is None
        if action == "clear_find":
            return self._find is not None
        return True

    def action_find(self) -> None:
        ask_find(self.app, "instances", self._find, self._set_find)

    def action_clear_find(self) -> None:
        self._set_find(None)

    def _set_find(self, query: Optional[str]) -> None:
        table = self.query_one("#instance-table", DataTable)
        selected = (
            self._instances[table.cursor_row]["id"]
            if 0 <= table.cursor_row < len(self._instances) else None
        )
        self._find = query
        self._render_instances()
        # keep the highlighted instance if it still shows, otherwise start at the top
        if selected not in [inst["id"] for inst in self._instances] and table.row_count:
            table.move_cursor(row=0)
        self.refresh_bindings()

    def action_sort(self) -> None:
        pick_sort_column(self.app, "Sort instances by:", INSTANCE_COLUMNS,
                         self._sort_state(), self._render_instances)

    def action_reverse_sort(self) -> None:
        state = self._sort_state()
        state.reverse = not state.reverse
        self._render_instances()

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        self._sort_state().choose(event.column_index)
        self._render_instances()

    def action_toggle_state(self, unconfirmed: bool = False) -> None:
        cluster = {"type": "instance-based", "id": self.cluster_id}
        toggle_cluster_state(
            self.app, self.session, cluster,
            confirm=not skip_confirmation(self.app, unconfirmed),
        )

    def action_reboot_instance(self) -> None:
        table = self.query_one("#instance-table", DataTable)
        if not 0 <= table.cursor_row < len(self._instances):
            self.notify("No instance to reboot")
            return
        reboot_instance_with_check(
            self.app, self.session, self._instances[table.cursor_row], self._load_instances,
            # unsafe mode skips the question for "e" itself (there's no separate "E")
            confirm=not skip_confirmation(self.app, True),
        )

    def action_show_events(self) -> None:
        table = self.query_one("#instance-table", DataTable)
        if not 0 <= table.cursor_row < len(self._instances):
            self.notify("No instance to show events for")
            return
        instance_id = self._instances[table.cursor_row]["id"]
        self.app.push_screen(EventsDialog(self.session, "db-instance", instance_id))

    def action_show_parameters(self) -> None:
        # look the group up live so a change made elsewhere isn't missed
        try:
            group = get_cluster_detail(self.session, self.cluster_id)["parameter_group"]
        except Exception as e:
            self.app.push_screen(MessageDialog(
                f"Could not look up the parameter group of cluster {self.cluster_id}: {e}"))
            return
        if not group:
            self.app.push_screen(MessageDialog(
                f"Cluster {self.cluster_id} has no cluster parameter group."))
            return

        def on_close(changed: bool | None) -> None:
            if changed:
                self._load_data()

        self.app.push_screen(ParameterGroupDialog(self.session, self.cluster_id, group), on_close)

    def action_refresh(self) -> None:
        self._load_data()
        self.notify("Refreshed")

    def action_go_back(self) -> None:
        self.app.pop_screen()
