from __future__ import annotations

from typing import Any

import boto3
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.widgets import DataTable, Static

from src.aws.docdb import get_elastic_cluster_detail


def _or_dash(value: Any) -> str:
    if value is None or value == "" or value == []:
        return "—"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def format_elastic_detail(detail: dict[str, Any]) -> str:
    """Render elastic cluster details as aligned label/value lines."""
    backup_retention = detail["backup_retention"]
    if backup_retention is not None:
        backup_retention = f"{backup_retention} day(s)"
    endpoint = detail["endpoint"]
    if endpoint:
        endpoint = f"{endpoint}:{detail['port']}"
    rows = [
        ("Cluster", detail["id"]),
        ("Type", "Elastic"),
        ("Status", detail["status"]),
        ("Endpoint", endpoint),
        ("Shards", detail["shard_count"]),
        ("Shard Capacity", f"{detail['shard_capacity']} vCPU"),
        ("Instances/Shard", detail["shard_instance_count"]),
        ("Admin User", detail["admin_user"]),
        ("Auth Type", detail["auth_type"]),
        ("Backup Retention", backup_retention),
        ("Backup Window", detail["backup_window"]),
        ("Maintenance", detail["maintenance_window"]),
        ("KMS Key", detail["kms_key_id"]),
        ("Subnets", detail["subnet_ids"]),
        ("Security Groups", detail["security_group_ids"]),
        ("Created", detail["create_time"]),
        ("ARN", detail["arn"]),
    ]
    return "\n".join(f"  {label + ':':<18}{_or_dash(value)}" for label, value in rows)


class ElasticClusterDetailView(Container):
    DEFAULT_CSS = """
    ElasticClusterDetailView {
        layout: vertical;
    }
    #elastic-cluster-info {
        height: auto;
        max-height: 19;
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
    ]

    def __init__(self, session: boto3.Session, cluster_arn: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_arn = cluster_arn

    def compose(self) -> ComposeResult:
        yield Static(id="elastic-cluster-info")
        yield Static("Shards", id="shard-section-title", classes="title")
        yield DataTable(id="shard-table")

    def on_mount(self) -> None:
        table = self.query_one("#shard-table", DataTable)
        table.add_columns("Shard ID", "Status", "Created")
        table.cursor_type = "row"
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
        info_panel.update(format_elastic_detail(detail))
        for shard in detail["shards"]:
            table.add_row(shard["id"], shard["status"], _or_dash(shard["create_time"]))

    def action_refresh(self) -> None:
        self._load_data()
        self.notify("Refreshed")

    def action_go_back(self) -> None:
        self.app.pop_screen()
