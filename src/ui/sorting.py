"""Column sorting shared by the cluster, instance, and shard tables."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Hashable, Optional, Sequence

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, OptionList, Static
from textual.widgets.option_list import Option

ASCENDING = " ▲"
DESCENDING = " ▼"
# room reserved so a header doesn't change width when it gains an arrow
ARROW_WIDTH = len(ASCENDING)


@dataclass
class SortState:
    column: int
    reverse: bool = False

    def choose(self, column: int) -> None:
        """Sort by column; choosing the current column reverses the order."""
        if column == self.column:
            self.reverse = not self.reverse
        else:
            self.column = column
            self.reverse = False


def get_sort_state(app: App, table: str, default_column: int = 0) -> SortState:
    """The table's sort state, kept on the app so it outlives its screen."""
    states: dict[str, SortState] = app.sort_states  # type: ignore[attr-defined]
    return states.setdefault(table, SortState(default_column))


def natural_key(value: str) -> list[Any]:
    """Case-insensitive sort key that orders digit runs as numbers.

    Puts "inst-10" after "inst-9" and "10.0.0" after "5.0.0". Not for hex IDs
    like shard UUIDs, whose leading digits aren't numbers.
    """
    # always str, int, str, ...
    parts: list[Any] = re.split(r"(\d+)", value.lower())
    parts[1::2] = [int(p) for p in parts[1::2]]
    return parts


def sort_order(keys: Sequence[Sequence[Any]], state: SortState) -> list[int]:
    """Row indexes in display order, sorted by the state's column.

    Strings compare ignoring case; wrap a key in natural_key() to also order
    numbers in it by value. A key of None (shown as "—") always goes last,
    whichever the direction. Ties keep their original order.
    """
    present = [i for i, k in enumerate(keys) if k[state.column] is not None]
    missing = [i for i, k in enumerate(keys) if k[state.column] is None]

    def key(i: int) -> Any:
        value = keys[i][state.column]
        return value.lower() if isinstance(value, str) else value

    return sorted(present, key=key, reverse=state.reverse) + missing


def arrow(state: SortState, column: int) -> str:
    """The sort arrow for a header, or "" when the table isn't sorted by it."""
    if column != state.column:
        return ""
    return DESCENDING if state.reverse else ASCENDING


def sort_value(value: Any, natural: bool = False) -> Any:
    """value as a sort key: None when it's missing or shown as "—"."""
    if value in (None, "", "—"):
        return None
    return natural_key(value) if natural else value


def restore_cursor(
    table: DataTable, ids: list[Hashable], selected: Optional[Hashable], row: int
) -> None:
    """Put the cursor back on the selected id, or near its old row if it's gone."""
    if not table.row_count:
        return
    if selected in ids:
        row = ids.index(selected)
    table.move_cursor(row=min(row, table.row_count - 1))


def pick_sort_column(
    app: App, title: str, columns: Sequence[str], state: SortState, on_change: Callable[[], None]
) -> None:
    """Ask which column to sort by, then update state and call on_change."""

    def chosen(column: Optional[int]) -> None:
        if column is not None:
            state.choose(column)
            on_change()

    app.push_screen(SortPickerDialog(title, columns, state), chosen)


class SortPickerDialog(ModalScreen[Optional[int]]):
    """List of columns to sort by. Dismisses with the column index, or None (Esc)."""

    DEFAULT_CSS = """
    SortPickerDialog {
        align: center middle;
    }
    SortPickerDialog > Vertical {
        width: 50;
        height: auto;
        max-height: 80%;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    SortPickerDialog #sort-title {
        height: auto;
        margin-bottom: 1;
    }
    SortPickerDialog #sort-list {
        height: auto;
        max-height: 20;
    }
    SortPickerDialog #sort-hint {
        height: auto;
        margin-top: 1;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, title: str, columns: Sequence[str], state: SortState) -> None:
        super().__init__()
        self.sort_title = title
        self.columns = list(columns)
        self.state = state

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.sort_title, id="sort-title")
            yield OptionList(
                *(Option(name + arrow(self.state, i), id=str(i))
                  for i, name in enumerate(self.columns)),
                id="sort-list",
            )
            yield Static("Enter sort (current column: reverse)   Esc cancel", id="sort-hint")

    def on_mount(self) -> None:
        option_list = self.query_one("#sort-list", OptionList)
        option_list.highlighted = min(self.state.column, len(self.columns) - 1)
        option_list.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(int(event.option.id or 0))

    def action_cancel(self) -> None:
        self.dismiss(None)
