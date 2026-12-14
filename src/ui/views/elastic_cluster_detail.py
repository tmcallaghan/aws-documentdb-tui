from __future__ import annotations

from typing import Any

import boto3
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.widgets import DataTable, Static

from src.aws.cloudwatch import get_elastic_shard_metrics
from src.aws.docdb import get_elastic_cluster_detail
from src.ui.cluster_actions import skip_confirmation, toggle_cluster_state
from src.ui.events_dialog import ELASTIC_NO_EVENTS
from src.ui.status import label_rows, status_text
from src.utils import format_datetime, format_gb, format_number


def _or_dash(value: Any) -> str:
    if value is None or value == "":
        return "—"
    return str(value)


def format_elastic_detail(detail: dict[str, Any]) -> Text:
    """Render elastic cluster details as sorted, aligned label/value lines."""
    backup_retention = detail["backup_retention"]
    if backup_retention is not None:
        backup_retention = f"{backup_retention} day(s)"
    endpoint = detail["endpoint"]
    if endpoint:
        endpoint = f"{endpoint}:{detail['port']}"
    rows = [
        ("Cluster", detail["id"]),
        ("Type", "Elastic"),
        ("Region", detail["region"]),
        ("Status", status_text(detail["status"])),
        ("Endpoint", endpoint),
        ("Shards", detail["shard_count"]),
        ("Shard Capacity", f"{detail['shard_capacity']} vCPU"),
        ("Instances/Shard", detail["shard_instance_count"]),
        ("Backup Retention", backup_retention),
        ("Created", format_datetime(detail["create_time"])),
        ("ARN", detail["arn"]),
    ]
    return label_rows([
        (label, value if isinstance(value, Text) else _or_dash(value))
        for label, value in rows
    ])


class ElasticClusterDetailView(Container):
    DEFAULT_CSS = """
    ElasticClusterDetailView {
        layout: vertical;
    }
    #elastic-cluster-info {
        height: auto;
        max-height: 14;
    }
    #shard-section-title {
        height: auto;
        margin-top: 1;
        margin-bottom: 1;
    }
    #shard-table {
        height: 1fr;
    }
    """

    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("r", "refresh", "Refresh"),
        Binding("s", "toggle_state", "Start/Stop"),
        # "S" skips the confirmation, but only in unsafe mode (otherwise same as "s")
        Binding("S,shift+s", "toggle_state(True)", "Start/Stop now", show=False),
        # "v" shows events elsewhere; here it explains why there are none
        Binding("v", "show_events", "Events", show=False),
    ]

    def __init__(self, session: boto3.Session, cluster_arn: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_arn = cluster_arn
        # replaced by the cluster name once details load
        self.cluster_name = cluster_arn.rsplit("/", 1)[-1]

    def compose(self) -> ComposeResult:
        yield Static(id="elastic-cluster-info")
        yield Static("Shards", id="shard-section-title", classes="title")
        yield DataTable(id="shard-table")

    def on_mount(self) -> None:
        table = self.query_one("#shard-table", DataTable)
        table.add_columns(
            "Shard ID", "Status", "Storage (GB)", "Primary CPU %", "Replica CPU %",
            "Replica Lag (ms)",
        )
        table.cursor_type = "row"
        # let the yellow status color show on the highlighted row
        table.cursor_foreground_priority = "renderable"
        self._load_data()

    def _load_data(self) -> None:
        info_panel = self.query_one("#elastic-cluster-info", Static)
        table = self.query_one("#shard-table", DataTable)
        table.clear()
        try:
            detail = get_elastic_cluster_detail(self.session, self.cluster_arn)
        except Exception as e:
            info_panel.update(f"  Error loading elastic cluster: {e}")
            return
        self.cluster_name = detail["id"]
        info_panel.update(format_elastic_detail(detail))
        try:
            metrics = get_elastic_shard_metrics(self.session, detail)
        except Exception as e:
            metrics = {}
            self.notify(f"Error loading shard metrics: {e}", severity="error")
        for shard in detail["shards"]:
            m = metrics.get(shard["id"], {})
            table.add_row(
                shard["id"],
                status_text(shard["status"]),
                Text(format_gb(m.get("volume_bytes")), justify="right"),
                Text(format_number(m.get("primary_cpu")), justify="right"),
                Text(format_number(m.get("replica_cpu")), justify="right"),
                Text(format_number(m.get("replica_lag_ms"), 0), justify="right"),
            )

    def action_toggle_state(self, unconfirmed: bool = False) -> None:
        cluster = {"type": "elastic", "id": self.cluster_name, "arn": self.cluster_arn}
        toggle_cluster_state(
            self.app, self.session, cluster, self._load_data,
            confirm=not skip_confirmation(self.app, unconfirmed),
        )

    def action_show_events(self) -> None:
        self.notify(ELASTIC_NO_EVENTS)

    def action_refresh(self) -> None:
        self._load_data()
        self.notify("Refreshed")

    def action_go_back(self) -> None:
        self.app.pop_screen()
