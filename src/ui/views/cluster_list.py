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
from src.cost import CostEstimate, estimate_all
from src.ui.cluster_actions import skip_confirmation, toggle_cluster_state
from src.ui.cost_columns import cost_columns
from src.ui.dialogs import ConfirmDialog, MessageDialog
from src.ui.events_dialog import ELASTIC_NO_EVENTS, EventsDialog
from src.ui.status import parameter_group_status_text, status_text
from src.utils import format_gb


def _elastic_instance_count(detail: dict[str, Any] | None) -> str:
    if not detail or detail["shard_instance_count"] is None:
        return "—"
    return str(detail["shard_count"] * detail["shard_instance_count"])


COLUMNS = (
    "Cluster ID", "Type", "Status", "Engine", "Instances",
    "Storage (GB)", "Storage Type", "Parameter Group",
    "PG Status",
)

COST_QUESTION = "Are you sure you want to calculate the estimated monthly cost of every cluster?"
COST_ASSUMPTIONS = (
    "On-demand list prices, 730 hours/month, clusters priced as running "
    "even if stopped; usage from the last 30 days of CloudWatch."
)


class ClusterListView(Container):
    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("s", "toggle_state", "Start/Stop"),
        # "S" skips the confirmation, but only in unsafe mode (otherwise same as "s")
        Binding("S,shift+s", "toggle_state(True)", "Start/Stop now", show=False),
        Binding("p", "estimate_costs", "Estimate cost"),
        Binding("v", "show_events", "Events"),
        Binding("enter", "select_cluster", "Open", show=False),
    ]

    def __init__(self, session: boto3.Session) -> None:
        super().__init__()
        self.session = session
        self._clusters: list[dict[str, Any]] = []
        # (cluster type, cluster id) -> estimate; empty until "p" is used
        self._estimates: dict[tuple[str, str], CostEstimate] = {}
        self._estimating = False

    def compose(self) -> ComposeResult:
        yield Static("DocumentDB Clusters", classes="title")
        yield DataTable(id="cluster-table")

    def on_mount(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        table.cursor_type = "row"
        # let the yellow status color show on the highlighted row
        table.cursor_foreground_priority = "renderable"
        self._load_data()

    def _load_data(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        cursor_row = table.cursor_row
        table.clear(columns=True)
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

        rows: list[list[Any]] = []
        for c in clusters:
            if c["type"] == "elastic":
                detail = elastic_details.get(c["id"])
                rows.append([
                    c["id"], "Elastic", status_text(c["status"]), "—",
                    Text(_elastic_instance_count(detail), justify="right"),
                    Text(format_gb(elastic_volumes.get(c["id"])), justify="right"),
                    "—", "—", "—",
                ])
                continue
            rows.append([
                c["id"],
                "Instance-based",
                status_text(c["status"]),
                c["engine_version"],
                Text(str(c["instance_count"]), justify="right"),
                Text(format_gb(volume_sizes.get(c["id"])), justify="right"),
                c["storage_type"],
                c["parameter_group"],
                parameter_group_status_text(c.get("parameter_group_status", "—")),
            ])

        if self._estimates:
            # two-line header: the cost banner on top, every column name below it
            table.header_height = 2
            cost_header, cost_cells = cost_columns(
                [self._estimates.get((c["type"], c["id"])) for c in clusters]
            )
            for name in COLUMNS:
                table.add_column(Text("\n" + name))
            table.add_column(cost_header)
            for row, cell in zip(rows, cost_cells):
                row.append(cell)
        else:
            table.header_height = 1
            table.add_columns(*COLUMNS)
        for row in rows:
            table.add_row(*row)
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

    def action_toggle_state(self, unconfirmed: bool = False) -> None:
        table = self.query_one("#cluster-table", DataTable)
        if 0 <= table.cursor_row < len(self._clusters):
            cluster = self._clusters[table.cursor_row]
            toggle_cluster_state(
                self.app, self.session, cluster, self._load_data,
                confirm=not skip_confirmation(self.app, unconfirmed),
            )

    def action_show_events(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        if not 0 <= table.cursor_row < len(self._clusters):
            return
        cluster = self._clusters[table.cursor_row]
        if cluster["type"] == "elastic":
            self.notify(ELASTIC_NO_EVENTS)
            return
        self.app.push_screen(EventsDialog(self.session, "db-cluster", cluster["id"]))

    def action_estimate_costs(self) -> None:
        if self._estimating:
            self.notify("Already calculating estimated monthly costs")
            return

        def on_answer(confirmed: bool | None) -> None:
            if confirmed:
                self._estimating = True
                self.notify("Calculating estimated monthly costs…")
                self.run_worker(self._estimate_in_thread, thread=True, group="costs")

        self.app.push_screen(ConfirmDialog(COST_QUESTION), on_answer)

    def _estimate_in_thread(self) -> None:
        # runs in a worker thread: AWS calls only, UI updates go back to the app thread
        try:
            estimates, warnings = estimate_all(self.session)
        except Exception as e:
            self.app.call_from_thread(self._estimate_failed, e)
            return
        self.app.call_from_thread(self._estimate_done, estimates, warnings)

    def _estimate_failed(self, error: Exception) -> None:
        self._estimating = False
        self.app.push_screen(MessageDialog(f"Could not estimate monthly costs: {error}"))

    def _estimate_done(
        self, estimates: dict[tuple[str, str], CostEstimate], warnings: list[str]
    ) -> None:
        self._estimating = False
        self._estimates = estimates
        self._load_data()
        self.notify(f"Estimated monthly costs calculated. {COST_ASSUMPTIONS}", timeout=10)
        notes = list(warnings) + [
            f"{cluster_id}: {note}"
            for (_type, cluster_id), est in sorted(estimates.items(), key=lambda kv: kv[0][1])
            for note in est.notes
        ]
        if any(not est.complete for est in estimates.values()):
            notes.append("* total excludes categories that could not be estimated (—)")
        if notes:
            self.notify("\n".join(notes), severity="warning", timeout=30)

    def action_refresh(self) -> None:
        self._load_data()
        self.notify("Refreshed")
