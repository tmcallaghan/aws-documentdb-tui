from __future__ import annotations

from typing import Optional, cast

import boto3
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Static

from src.aws.events import MAX_EVENT_HOURS, list_events
from src.utils import format_datetime

STEP_HOURS = 24

# DescribeEvents source type -> how the source is named in the popup
SOURCE_LABELS = {"db-cluster": "cluster", "db-instance": "instance"}

ELASTIC_NO_EVENTS = (
    "Events aren't available for elastic clusters: Amazon DocumentDB records events only "
    "for instance-based clusters and their instances."
)


def lookback_label(hours: int) -> str:
    """e.g. "24 hours (1 day)", "336 hours (14 days)"."""
    days = hours // 24
    return f"{hours} hours ({days} day{'' if days == 1 else 's'})"


class EventsDialog(ModalScreen[None]):
    """Recent events for one cluster or instance; + and - change the lookback by a day."""

    DEFAULT_CSS = """
    EventsDialog {
        align: center middle;
    }
    EventsDialog > Vertical {
        width: 90%;
        height: 90%;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    EventsDialog #events-title {
        height: auto;
        margin-bottom: 1;
    }
    EventsDialog #events-table {
        height: 1fr;
    }
    EventsDialog #events-summary {
        height: auto;
        margin-top: 1;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("plus", "change_lookback(1)", "24h more"),
        Binding("minus", "change_lookback(-1)", "24h less"),
    ]

    def __init__(self, session: boto3.Session, source_type: str, source_id: str) -> None:
        super().__init__()
        self.session = session
        self.source_type = source_type
        self.source_id = source_id
        self.hours = STEP_HOURS

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(id="events-title")
            yield DataTable(id="events-table")
            yield Static(id="events-summary")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#events-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("Time", "Categories", "Message")
        self._load()
        table.focus()

    def _load(self) -> None:
        """Fetch and show events for the current lookback period."""
        label = SOURCE_LABELS.get(self.source_type, self.source_type)
        self.query_one("#events-title", Static).update(
            f"Events for {label} {self.source_id}: last {lookback_label(self.hours)}")
        table = self.query_one("#events-table", DataTable)
        table.clear()
        summary = self.query_one("#events-summary", Static)
        try:
            events = list_events(self.session, self.source_type, self.source_id, self.hours)
        except Exception as e:
            summary.update(f"Could not load events: {e}")
            self.refresh_bindings()
            return
        for event in events:
            table.add_row(
                format_datetime(event["time"]),
                ", ".join(event["categories"]) or "—",
                event["message"],
            )
        count = f"{len(events)} event{'' if len(events) == 1 else 's'}, newest first."
        if not events:
            count = "No events in this period."
        summary.update(f"{count} Press + or - to change the lookback by 24 hours "
                       f"(up to {MAX_EVENT_HOURS // 24} days).")
        self.refresh_bindings()

    def _next_hours(self, direction: int) -> Optional[int]:
        """The lookback one step in this direction (1 or -1), or None past either end."""
        hours = self.hours + STEP_HOURS * direction
        return hours if STEP_HOURS <= hours <= MAX_EVENT_HOURS else None

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "change_lookback":
            # shown but disabled at either end of the range
            return True if self._next_hours(cast(int, parameters[0])) else None
        return True

    def action_change_lookback(self, direction: int) -> None:
        hours = self._next_hours(direction)
        if hours:
            self.hours = hours
            self._load()

    def action_close(self) -> None:
        self.dismiss(None)
