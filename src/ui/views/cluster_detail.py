from __future__ import annotations

from typing import Any

import boto3
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, VerticalScroll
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

    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("r", "refresh", "Refresh"),
        Binding("s", "toggle_state", "Start/Stop"),
        # "S" skips the confirmation, but only in unsafe mode (otherwise same as "s")
        Binding("S,shift+s", "toggle_state(True)", "Start/Stop now", show=False),
        Binding("p", "show_parameters", "Parameters"),
        Binding("e", "reboot_instance", "Reboot instance"),
        Binding("v", "show_events", "Instance events"),
        Binding("o", "sort", "Sort"),
        Binding("O,shift+o", "reverse_sort", "Reverse sort", show=False),
    ]

    def __init__(self, session: boto3.Session, cluster_id: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_id = cluster_id
        # rows of the instance table, in order
        self._instances: list[dict] = []
        self._instance_rows: list[tuple[dict, list[Any], list[Any]]] = []

    def compose(self) -> ComposeResult:
        yield Static(id="cluster-info")
        yield Static("Instances", id="instance-section-title", classes="title")
        yield DataTable(id="instance-table")

    def on_mount(self) -> None:
        table = self.query_one("#instance-table", DataTable)
        table.cursor_type = "row"
        # let the yellow status color show on the highlighted row
        table.cursor_foreground_priority = "renderable"
        self._load_data()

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
            info_panel.update(label_rows(rows))
        except Exception as e:
            info_panel.update(f"  Error loading cluster: {e}")

        self._load_instances()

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
        """Show the loaded instances in the current sort order."""
        table = self.query_one("#instance-table", DataTable)
        cursor_row = table.cursor_row
        selected = (
            self._instances[cursor_row]["id"]
            if 0 <= cursor_row < len(self._instances) else None
        )
        state = self._sort_state()
        order = sort_order([keys for _inst, _cells, keys in self._instance_rows], state)
        self._instances = [self._instance_rows[i][0] for i in order]
        table.clear(columns=True)
        table.add_columns(*(name + arrow(state, i) for i, name in enumerate(INSTANCE_COLUMNS)))
        for i in order:
            table.add_row(*self._instance_rows[i][1])
        restore_cursor(table, [inst["id"] for inst in self._instances], selected, cursor_row)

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
            self.app, self.session, cluster, self._load_data,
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
