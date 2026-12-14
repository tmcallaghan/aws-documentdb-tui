from __future__ import annotations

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
    ]

    def __init__(self, session: boto3.Session, cluster_id: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_id = cluster_id
        # rows of the instance table, in order
        self._instances: list[dict] = []

    def compose(self) -> ComposeResult:
        yield Static(id="cluster-info")
        yield Static("Instances", id="instance-section-title", classes="title")
        yield DataTable(id="instance-table")

    def on_mount(self) -> None:
        table = self.query_one("#instance-table", DataTable)
        table.add_columns(
            "Instance", "Status", "Role", "AZ", "Instance Class",
            "PG Status", "CPU %", "Connections", "Replica Lag (ms)", "Read IOPS", "Write IOPS",
            "DCU/Util %",
        )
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
        table = self.query_one("#instance-table", DataTable)
        cursor_row = table.cursor_row
        table.clear()
        self._instances = []
        try:
            instances = list_instances(self.session, self.cluster_id)
            self._instances = instances
            # a CloudWatch failure only loses the metric columns, not the instance list
            try:
                metrics = get_instance_metrics(self.session, [inst["id"] for inst in instances])
            except Exception as e:
                metrics = {}
                self.notify(f"Error loading instance metrics: {e}", severity="error")

            for inst in instances:
                m = metrics.get(inst["id"], {})

                table.add_row(
                    inst["id"],
                    status_text(inst["status"]),
                    inst["role"],
                    inst["az"] or "—",
                    inst["instance_class"],
                    parameter_group_status_text(inst.get("parameter_group_status", "—")),
                    Text(format_number(m.get("cpu_percent")), justify="right"),
                    Text(format_number(m.get("connections"), 0), justify="right"),
                    Text(format_number(m.get("replica_lag_ms"), 0), justify="right"),
                    Text(format_number(m.get("read_iops")), justify="right"),
                    Text(format_number(m.get("write_iops")), justify="right"),
                    Text(_dcu_utilization(m), justify="right"),
                )
        except Exception as e:
            self.notify(f"Error loading instances: {e}", severity="error")
        if table.row_count:
            table.move_cursor(row=min(cursor_row, table.row_count - 1))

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
