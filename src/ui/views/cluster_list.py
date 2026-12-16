from __future__ import annotations

from typing import Any, Optional

import boto3
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Static

from src.aws.cloudwatch import get_elastic_volume_bytes_used, get_volume_bytes_used
from src.aws.docdb import get_elastic_cluster_detail, list_clusters, list_elastic_clusters
from src.cost import CostEstimate, estimate_all
from src.ui.cluster_actions import skip_confirmation, toggle_cluster_state
from src.ui.cost_columns import HEADERS as COST_HEADERS
from src.ui.cost_columns import cost_columns, cost_values
from src.ui.dialogs import ConfirmDialog, MessageDialog
from src.ui.operations import (
    OP_SECS_LABEL,
    ClusterKey,
    cluster_key,
    get_operation,
    op_secs_text,
    poll_versions,
)
from src.ui.events_dialog import ELASTIC_NO_EVENTS, EventsDialog
from src.ui.find import ask_find, find_terms, find_title, highlight, row_matches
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
from src.ui.status import parameter_group_status_text, status_text
from src.utils import format_gb


def _elastic_instance_count(detail: dict[str, Any] | None) -> str:
    if not detail or detail["shard_instance_count"] is None:
        return "—"
    return str(detail["shard_count"] * detail["shard_instance_count"])


COLUMNS = (
    "Cluster ID", "Type", "Status", OP_SECS_LABEL, "Engine", "Instances",
    "Storage (GB)", "Storage Type", "Parameter Group",
    "PG Status",
)

TITLE = "DocumentDB Clusters"
STATUS_COL = COLUMNS.index("Status")
OP_COL = COLUMNS.index(OP_SECS_LABEL)
NO_OP = Text("—", justify="right")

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
        Binding("o", "sort", "Sort"),
        Binding("O,shift+o", "reverse_sort", "Reverse sort", show=False),
        Binding("f", "find", "Find"),
        # only while a find is active (see check_action)
        Binding("escape", "clear_find", "Clear find"),
        Binding("enter", "select_cluster", "Open", show=False),
    ]

    def __init__(self, session: boto3.Session) -> None:
        super().__init__()
        self.session = session
        # clusters in display order, so a table row index finds its cluster
        self._clusters: list[dict[str, Any]] = []
        self._rows: list[tuple[dict[str, Any], list[Any], list[Any]]] = []
        # cluster -> the poll result (Operation.version) the table shows
        self._applied: dict[ClusterKey, int] = {}
        # (cluster type, cluster id) -> estimate; empty until "p" is used
        self._estimates: dict[tuple[str, str], CostEstimate] = {}
        self._estimating = False
        # the active find, kept while visiting a detail screen; None when not finding
        self._find: Optional[str] = None

    def compose(self) -> ComposeResult:
        yield Static(TITLE, id="cluster-list-title", classes="title")
        yield DataTable(id="cluster-table")

    def on_mount(self) -> None:
        table = self.query_one("#cluster-table", DataTable)
        table.cursor_type = "row"
        # let the yellow status color show on the highlighted row
        table.cursor_foreground_priority = "renderable"
        self._load_data()
        self.set_interval(1, self._show_operations)

    def _load_data(self) -> None:
        clusters: list[dict[str, Any]] = []
        try:
            clusters.extend(list_clusters(self.session))
        except Exception as e:
            self.notify(f"Error loading clusters: {e}", severity="error")
        try:
            clusters.extend(list_elastic_clusters(self.session))
        except Exception as e:
            self.notify(f"Error loading elastic clusters: {e}", severity="error")
        clusters.sort(key=lambda c: natural_key(c["id"]))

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

        # (cluster, cells, sort keys) per cluster; _show_clusters sorts and shows them
        self._rows = []
        for c in clusters:
            if c["type"] == "elastic":
                detail = elastic_details.get(c["id"])
                count = _elastic_instance_count(detail)
                self._rows.append((c, [
                    c["id"], "Elastic", status_text(c["status"]), NO_OP, "—",
                    Text(count, justify="right"),
                    Text(format_gb(elastic_volumes.get(c["id"])), justify="right"),
                    "—", "—", "—",
                ], [
                    natural_key(c["id"]), "Elastic", c["status"], None, None,
                    None if count == "—" else int(count),
                    elastic_volumes.get(c["id"]), None, None, None,
                ]))
                continue
            pg_status = c.get("parameter_group_status", "—")
            self._rows.append((c, [
                c["id"],
                "Instance-based",
                status_text(c["status"]),
                NO_OP,
                c["engine_version"],
                Text(str(c["instance_count"]), justify="right"),
                Text(format_gb(volume_sizes.get(c["id"])), justify="right"),
                c["storage_type"],
                c["parameter_group"],
                parameter_group_status_text(pg_status),
            ], [
                natural_key(c["id"]), "Instance-based", c["status"], None,
                sort_value(c["engine_version"], natural=True),
                c["instance_count"], volume_sizes.get(c["id"]),
                sort_value(c["storage_type"]), sort_value(c["parameter_group"], natural=True),
                sort_value(pg_status),
            ]))
        # what was just loaded is newer than any earlier poll result
        self._applied = poll_versions(self.app)
        self._show_clusters()

    def _sort_columns(self) -> list[str]:
        """Names of the columns that can be sorted by, cost sub-columns included."""
        costs = [f"Est. monthly $: {h}" for h in COST_HEADERS] if self._estimates else []
        return list(COLUMNS) + costs

    def _sort_state(self) -> SortState:
        state = get_sort_state(self.app, "clusters")
        if state.column >= len(self._sort_columns()):
            state.column, state.reverse = 0, False
        return state

    def _show_clusters(self) -> None:
        """Show the loaded clusters matching the find, in the current sort order."""
        table = self.query_one("#cluster-table", DataTable)
        cursor_row = table.cursor_row
        selected = (
            cluster_key(self._clusters[cursor_row])
            if 0 <= cursor_row < len(self._clusters) else None
        )
        state = self._sort_state()
        for c, cells, row_keys in self._rows:
            op = get_operation(self.app, c)
            cells[OP_COL] = op_secs_text(op, "right")
            row_keys[OP_COL] = None if op is None else op.elapsed()
        estimates = [self._estimates.get((c["type"], c["id"])) for c, _cells, _keys in self._rows]
        keys = [
            row_keys + (cost_values(est) if self._estimates else [])
            for (_c, _cells, row_keys), est in zip(self._rows, estimates)
        ]
        order = sort_order(keys, state)
        clusters = [self._rows[i][0] for i in order]
        rows = [list(self._rows[i][1]) for i in order]

        table.clear(columns=True)
        names = [name + arrow(state, i) for i, name in enumerate(COLUMNS)]
        if self._estimates:
            # two-line header: the cost banner on top, every column name below it
            table.header_height = 2
            cost_header, cost_cells = cost_columns(
                [estimates[i] for i in order],
                [arrow(state, len(COLUMNS) + i) for i in range(len(COST_HEADERS))],
            )
            for name in names:
                table.add_column(Text("\n" + name))
            table.add_column(cost_header)
            for row, cell in zip(rows, cost_cells):
                row.append(cell)
        else:
            table.header_height = 1
            table.add_columns(*names)
        # the find looks at every cell shown, the cost columns included
        terms = find_terms(self._find)
        shown = [(c, row) for c, row in zip(clusters, rows) if row_matches(row, terms)]
        self._clusters = [c for c, _row in shown]
        for _c, row in shown:
            table.add_row(*(highlight(cell, terms) for cell in row))
        self.query_one("#cluster-list-title", Static).update(
            find_title(TITLE, self._find, len(shown), len(rows)))
        restore_cursor(table, [cluster_key(c) for c in self._clusters], selected, cursor_row)

    def _show_operations(self) -> None:
        """Once a second: tick op secs, and show each new polled status."""
        table = self.query_one("#cluster-table", DataTable)
        terms = find_terms(self._find)
        status_changed = False
        for row, c in enumerate(self._clusters):
            op = get_operation(self.app, c)
            if op is None or row >= table.row_count:
                continue
            table.update_cell_at(Coordinate(row, OP_COL),
                                 highlight(op_secs_text(op, "right"), terms))
            key = cluster_key(c)
            if op.status is None or self._applied.get(key) == op.version:
                continue
            self._applied[key] = op.version
            c["status"] = op.status
            for row_cluster, cells, row_keys in self._rows:
                if row_cluster is c:
                    cells[STATUS_COL] = status_text(op.status)
                    row_keys[STATUS_COL] = op.status
            table.update_cell_at(Coordinate(row, STATUS_COL),
                                 highlight(status_text(op.status), terms), update_width=True)
            status_changed = True
        if status_changed and terms:
            # a new status may make a cluster match the find, or stop matching it
            self._show_clusters()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "clear_find":
            return self._find is not None
        return True

    def action_find(self) -> None:
        ask_find(self.app, "clusters", self._find, self._set_find)

    def action_clear_find(self) -> None:
        self._set_find(None)

    def _set_find(self, query: Optional[str]) -> None:
        table = self.query_one("#cluster-table", DataTable)
        selected = (
            cluster_key(self._clusters[table.cursor_row])
            if 0 <= table.cursor_row < len(self._clusters) else None
        )
        self._find = query
        self._show_clusters()
        # keep the highlighted cluster if it still shows, otherwise start at the top
        if selected not in [cluster_key(c) for c in self._clusters] and table.row_count:
            table.move_cursor(row=0)
        self.refresh_bindings()

    def action_sort(self) -> None:
        pick_sort_column(self.app, "Sort clusters by:", self._sort_columns(),
                         self._sort_state(), self._show_clusters)

    def action_reverse_sort(self) -> None:
        state = self._sort_state()
        state.reverse = not state.reverse
        self._show_clusters()

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        # the cost sub-columns share one table column; a click there sorts by total
        column = event.column_index
        if column >= len(COLUMNS):
            column = len(COLUMNS) + COST_HEADERS.index("Total")
        self._sort_state().choose(column)
        self._show_clusters()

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
                self.app, self.session, cluster,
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
