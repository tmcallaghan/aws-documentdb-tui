from __future__ import annotations

from typing import Any

import boto3
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.widgets import DataTable, Static

from src.aws.cloudwatch import get_elastic_volume_bytes_used, get_volume_bytes_used
from src.aws.docdb import get_elastic_cluster_detail, list_clusters, list_elastic_clusters
from src.ui.cluster_actions import toggle_cluster_state
from src.ui.status import status_text
from src.utils import format_gb


def _elastic_instance_count(detail: dict[str, Any] | None) -> str:
    if not detail or detail["shard_instance_count"] is None:
        return "—"
    return str(detail["shard_count"] * detail["shard_instance_count"])


class ClusterListView(Container):
    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("s", "toggle_state", "Start/Stop"),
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
        # let the yellow status color show on the highlighted row
        table.cursor_foreground_priority = "renderable"
        self._load_data()

    def _load_data(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        cursor_row = table.cursor_row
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

        # the elastic list call has no shard info, so fetch each cluster's detail
        elastic_details: dict[str, dict[str, Any]] = {}
        for c in clusters:
            if c["type"] != "elastic":
                continue
            try:
                elastic_details[c["id"]] = get_elastic_cluster_detail(self.session, c["arn"])
            except Exception as e:
                self.notify(f"Error loading elastic cluster {c['id']}: {e}", severity="error")
        try:
            elastic_volumes = get_elastic_volume_bytes_used(
                self.session, list(elastic_details.values())
            )
        except Exception as e:
            elastic_volumes = {}
            self.notify(f"Error loading elastic storage metrics: {e}", severity="error")

        for c in clusters:
            if c["type"] == "elastic":
                detail = elastic_details.get(c["id"])
                table.add_row(
                    c["id"], "Elastic", status_text(c["status"]), "—",
                    Text(_elastic_instance_count(detail), justify="right"),
                    Text(format_gb(elastic_volumes.get(c["id"])), justify="right"),
                    "—", "—",
                )
                continue
            table.add_row(
                c["id"],
                "Instance-based",
                status_text(c["status"]),
                c["engine_version"],
                Text(str(c["instance_count"]), justify="right"),
                Text(format_gb(volume_sizes.get(c["id"])), justify="right"),
                c["storage_type"],
                c["parameter_group"],
            )
        if table.row_count:
            table.move_cursor(row=min(cursor_row, table.row_count - 1))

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

    def action_toggle_state(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        if 0 <= table.cursor_row < len(self._clusters):
            cluster = self._clusters[table.cursor_row]
            toggle_cluster_state(self.app, self.session, cluster, self._load_data)

    def action_refresh(self) -> None:
        self._load_data()
        self.notify("Refreshed")
