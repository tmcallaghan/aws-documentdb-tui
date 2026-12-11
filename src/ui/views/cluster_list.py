from __future__ import annotations

from typing import Any

import boto3
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.widgets import DataTable, Static

from src.aws.cloudwatch import get_volume_bytes_used
from src.aws.docdb import list_clusters, list_elastic_clusters


class ClusterListView(Container):
    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("enter", "select_cluster", "Open", show=False),
    ]

    def __init__(self, session: boto3.Session) -> None:
        super().__init__()
        self.session = session
        self._clusters: list[dict[str, Any]] = []

    def compose(self) -> ComposeResult:
        yield Static("DocumentDB Clusters", classes="title")
        yield DataTable(id="cluster-table")

    def on_mount(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        table.add_columns(
            "Cluster ID", "Type", "Status", "Engine", "Instances",
            "Storage (GB)", "Storage Type", "Parameter Group",
        )
        table.cursor_type = "row"
        self._load_data()

    def _load_data(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        table.clear()
        clusters: list[dict[str, Any]] = []
        try:
            clusters.extend(list_clusters(self.session))
        except Exception as e:
            self.notify(f"Error loading clusters: {e}", severity="error")
        try:
            clusters.extend(list_elastic_clusters(self.session))
        except Exception as e:
            self.notify(f"Error loading elastic clusters: {e}", severity="error")
        clusters.sort(key=lambda c: c["id"].lower())
        self._clusters = clusters

        instance_ids = [c["id"] for c in clusters if c["type"] == "instance-based"]
        try:
            volume_sizes = get_volume_bytes_used(self.session, instance_ids)
        except Exception as e:
            volume_sizes = {}
            self.notify(f"Error loading storage metrics: {e}", severity="error")

        for c in clusters:
            if c["type"] == "elastic":
                table.add_row(
                    c["id"], "Elastic", c["status"], "—",
                    Text("—", justify="right"), Text("—", justify="right"),
                    "—", "—",
                )
                continue
            bytes_used = volume_sizes.get(c["id"])
            storage_gb = f"{bytes_used / (1024 ** 3):.1f}" if bytes_used is not None else "—"
            table.add_row(
                c["id"],
                "Instance-based",
                c["status"],
                c["engine_version"],
                Text(str(c["instance_count"]), justify="right"),
                Text(storage_gb, justify="right"),
                c["storage_type"],
                c["parameter_group"],
            )

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self._open_cluster(event.cursor_row)

    def action_select_cluster(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        self._open_cluster(table.cursor_row)

    def _open_cluster(self, row_index: int) -> None:
        if 0 <= row_index < len(self._clusters):
            from src.app import ClusterDetailScreen, ElasticClusterDetailScreen
            cluster = self._clusters[row_index]
            if cluster["type"] == "elastic":
                screen = ElasticClusterDetailScreen(self.session, cluster["arn"])
            else:
                screen = ClusterDetailScreen(self.session, cluster["id"])
            self.app.push_screen(screen)

    def action_refresh(self) -> None:
        self._load_data()
        self.notify("Refreshed")
