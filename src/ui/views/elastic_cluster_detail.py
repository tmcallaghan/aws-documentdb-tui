from __future__ import annotations

from typing import Any, Optional

import boto3
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Static

from src.aws.cloudwatch import get_elastic_shard_metrics
from src.aws.docdb import get_elastic_cluster_detail
from src.ui.cluster_actions import skip_confirmation, toggle_cluster_state
from src.ui.events_dialog import ELASTIC_NO_EVENTS
from src.ui.find import ask_find, find_terms, find_title, highlight, row_matches
from src.ui.operations import (
    OP_SECS_LABEL,
    Operation,
    get_operation,
    op_secs_text,
    poll_versions,
)
from src.ui.sorting import (
    SortState,
    arrow,
    get_sort_state,
    pick_sort_column,
    restore_cursor,
    sort_order,
)
from src.ui.status import label_rows, status_text
from src.utils import format_datetime, format_gb, format_number


def _or_dash(value: Any) -> str:
    if value is None or value == "":
        return "—"
    return str(value)


def format_elastic_detail(detail: dict[str, Any], op_secs: Text | None = None) -> Text:
    """Render elastic cluster details as sorted, aligned label/value lines.

    op_secs, if given, is shown as the cluster's last start/stop duration.
    """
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
    if op_secs is not None:
        rows.append((OP_SECS_LABEL, op_secs))
    return label_rows([
        (label, value if isinstance(value, Text) else _or_dash(value))
        for label, value in rows
    ])


SHARD_COLUMNS = (
    "Shard ID", "Status", "Storage (GB)", "Primary CPU %", "Replica CPU %", "Replica Lag (ms)",
)

TITLE = "Shards"
STATUS_COL = SHARD_COLUMNS.index("Status")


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

    # two "escape" bindings so the footer says what it does; check_action
    # enables only the one that applies
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("escape", "clear_find", "Clear find"),
        Binding("r", "refresh", "Refresh"),
        Binding("s", "toggle_state", "Start/Stop"),
        # "S" skips the confirmation, but only in unsafe mode (otherwise same as "s")
        Binding("S,shift+s", "toggle_state(True)", "Start/Stop now", show=False),
        # "v" shows events elsewhere; here it explains why there are none
        Binding("v", "show_events", "Events", show=False),
        Binding("o", "sort", "Sort"),
        Binding("O,shift+o", "reverse_sort", "Reverse sort", show=False),
        Binding("f", "find", "Find"),
    ]

    def __init__(self, session: boto3.Session, cluster_arn: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_arn = cluster_arn
        # replaced by the cluster name once details load
        self.cluster_name = cluster_arn.rsplit("/", 1)[-1]
        # shard ids in display order, and the loaded (id, cells, sort keys) rows
        self._shard_ids: list[str] = []
        self._shard_rows: list[tuple[str, list[Any], list[Any]]] = []
        # the loaded cluster detail, and the poll result (Operation.version) shown
        self._detail: dict[str, Any] | None = None
        self._applied: int | None = None
        # the active find; every visit to the screen starts without one
        self._find: Optional[str] = None

    def compose(self) -> ComposeResult:
        yield Static(id="elastic-cluster-info")
        yield Static(TITLE, id="shard-section-title", classes="title")
        yield DataTable(id="shard-table")

    def on_mount(self) -> None:
        table = self.query_one("#shard-table", DataTable)
        table.cursor_type = "row"
        # let the yellow status color show on the highlighted row
        table.cursor_foreground_priority = "renderable"
        self._load_data()
        self.set_interval(1, self._show_operations)

    def _load_data(self) -> None:
        info_panel = self.query_one("#elastic-cluster-info", Static)
        # (shard id, cells, sort keys) per shard; _render_shards sorts and shows them
        self._shard_rows = []
        try:
            detail = get_elastic_cluster_detail(self.session, self.cluster_arn)
        except Exception as e:
            info_panel.update(f"  Error loading elastic cluster: {e}")
            self._render_shards()
            return
        self.cluster_name = detail["id"]
        self._detail = detail
        # what was just loaded is newer than any earlier poll result
        self._applied = poll_versions(self.app).get(("elastic", self.cluster_name))
        try:
            metrics = get_elastic_shard_metrics(self.session, detail)
        except Exception as e:
            metrics = {}
            self.notify(f"Error loading shard metrics: {e}", severity="error")
        for shard in detail["shards"]:
            m = metrics.get(shard["id"], {})
            self._shard_rows.append((shard["id"], [
                shard["id"],
                status_text(shard["status"]),
                Text(format_gb(m.get("volume_bytes")), justify="right"),
                Text(format_number(m.get("primary_cpu")), justify="right"),
                Text(format_number(m.get("replica_cpu")), justify="right"),
                Text(format_number(m.get("replica_lag_ms"), 0), justify="right"),
            ], [
                shard["id"], shard["status"], m.get("volume_bytes"), m.get("primary_cpu"),
                m.get("replica_cpu"), m.get("replica_lag_ms"),
            ]))
        self._render_shards()
        self._show_info()

    def _operation(self) -> Operation | None:
        return get_operation(self.app, {"type": "elastic", "id": self.cluster_name})

    def _show_info(self) -> None:
        if self._detail is not None:
            self.query_one("#elastic-cluster-info", Static).update(
                format_elastic_detail(self._detail, op_secs_text(self._operation())))

    def _show_operations(self) -> None:
        """Once a second: tick op secs, and show each new polled status."""
        op = self._operation()
        if op is None or self._detail is None:
            return
        terms = find_terms(self._find)
        status_changed = False
        if op.status is not None and op.version != self._applied:
            self._applied = op.version
            self._detail = {**self._detail, "status": op.status}
            table = self.query_one("#shard-table", DataTable)
            for row, shard_id in enumerate(self._shard_ids):
                status = op.members.get(shard_id)
                if status is None or row >= table.row_count:
                    continue
                for row_id, cells, keys in self._shard_rows:
                    if row_id == shard_id:
                        cells[STATUS_COL] = status_text(status)
                        keys[STATUS_COL] = status
                table.update_cell_at(Coordinate(row, STATUS_COL),
                                     highlight(status_text(status), terms), update_width=True)
                status_changed = True
        if status_changed and terms:
            # a new status may make a shard match the find, or stop matching it
            self._render_shards()
        self._show_info()

    def _sort_state(self) -> SortState:
        return get_sort_state(self.app, "shards")

    def _render_shards(self) -> None:
        """Show the loaded shards matching the find, in the current sort order."""
        table = self.query_one("#shard-table", DataTable)
        cursor_row = table.cursor_row
        selected = (
            self._shard_ids[cursor_row] if 0 <= cursor_row < len(self._shard_ids) else None
        )
        state = self._sort_state()
        order = sort_order([keys for _id, _cells, keys in self._shard_rows], state)
        terms = find_terms(self._find)
        shown = [i for i in order if row_matches(self._shard_rows[i][1], terms)]
        self._shard_ids = [self._shard_rows[i][0] for i in shown]
        table.clear(columns=True)
        table.add_columns(*(name + arrow(state, i) for i, name in enumerate(SHARD_COLUMNS)))
        for i in shown:
            table.add_row(*(highlight(cell, terms) for cell in self._shard_rows[i][1]))
        self.query_one("#shard-section-title", Static).update(
            find_title(TITLE, self._find, len(shown), len(order)))
        restore_cursor(table, self._shard_ids, selected, cursor_row)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "go_back":
            return self._find is None
        if action == "clear_find":
            return self._find is not None
        return True

    def action_find(self) -> None:
        ask_find(self.app, "shards", self._find, self._set_find)

    def action_clear_find(self) -> None:
        self._set_find(None)

    def _set_find(self, query: Optional[str]) -> None:
        table = self.query_one("#shard-table", DataTable)
        selected = (
            self._shard_ids[table.cursor_row]
            if 0 <= table.cursor_row < len(self._shard_ids) else None
        )
        self._find = query
        self._render_shards()
        # keep the highlighted shard if it still shows, otherwise start at the top
        if selected not in self._shard_ids and table.row_count:
            table.move_cursor(row=0)
        self.refresh_bindings()

    def action_sort(self) -> None:
        pick_sort_column(self.app, "Sort shards by:", SHARD_COLUMNS,
                         self._sort_state(), self._render_shards)

    def action_reverse_sort(self) -> None:
        state = self._sort_state()
        state.reverse = not state.reverse
        self._render_shards()

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        self._sort_state().choose(event.column_index)
        self._render_shards()

    def action_toggle_state(self, unconfirmed: bool = False) -> None:
        cluster = {"type": "elastic", "id": self.cluster_name, "arn": self.cluster_arn}
        toggle_cluster_state(
            self.app, self.session, cluster,
            confirm=not skip_confirmation(self.app, unconfirmed),
        )

    def action_show_events(self) -> None:
        self.notify(ELASTIC_NO_EVENTS)

    def action_refresh(self) -> None:
        self._load_data()
        self.notify("Refreshed")

    def action_go_back(self) -> None:
        self.app.pop_screen()
