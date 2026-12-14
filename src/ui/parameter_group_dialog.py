from __future__ import annotations

from typing import Optional

import boto3
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, OptionList, Static
from textual.widgets.option_list import Option

from src.aws.parameter_groups import (
    get_cluster_parameters,
    list_cluster_parameter_groups,
    set_cluster_parameter_group,
)
from src.ui.dialogs import ConfirmDialog, MessageDialog
from src.ui.status import TRANSITIONAL_STYLE

NO_VALUE = "—"

# (parameter name, current group's value, other group's value, values differ)
CompareRow = tuple[str, Optional[str], Optional[str], bool]


def comparable_groups(groups: list[dict[str, str]], current: str) -> tuple[str, list[str]]:
    """The current group's family and the other groups in it, sorted by name.

    A cluster can only use a parameter group of its own family (e.g. docdb8.0).
    The family is "" and the list empty when the current group isn't found.
    """
    family = next((g["family"] for g in groups if g["name"] == current), "")
    if not family:
        return "", []
    names = [g["name"] for g in groups if g["family"] == family and g["name"] != current]
    return family, sorted(names, key=str.lower)


def compare_parameters(
    current: dict[str, Optional[str]], other: Optional[dict[str, Optional[str]]]
) -> list[CompareRow]:
    """One row per parameter in either group, sorted by name.

    Without another group, every row has other value None and differs False.
    A parameter missing from one group counts as having no value there.
    """
    names = set(current) | set(other or {})
    rows = []
    for name in sorted(names, key=str.lower):
        value = current.get(name)
        if other is None:
            rows.append((name, value, None, False))
        else:
            other_value = other.get(name)
            rows.append((name, value, other_value, value != other_value))
    return rows


def _value_text(value: Optional[str], differs: bool) -> Text:
    return Text(NO_VALUE if value is None else value,
                style=TRANSITIONAL_STYLE if differs else "")


class GroupPickerDialog(ModalScreen[Optional[str]]):
    """Scrollable list of parameter groups to compare with.

    Dismisses with the chosen group name (Enter), or None (Esc).
    """

    DEFAULT_CSS = """
    GroupPickerDialog {
        align: center middle;
    }
    GroupPickerDialog > Vertical {
        width: 70;
        height: auto;
        max-height: 80%;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    GroupPickerDialog #picker-title {
        height: auto;
        margin-bottom: 1;
    }
    GroupPickerDialog #picker-list {
        height: auto;
        max-height: 20;
    }
    GroupPickerDialog #picker-hint {
        height: auto;
        margin-top: 1;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, current: str, names: list[str], highlighted: Optional[str]) -> None:
        super().__init__()
        self.current = current
        self.names = names
        self.initial = highlighted

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(f"Compare {self.current} with:", id="picker-title")
            yield OptionList(*(Option(name, id=name) for name in self.names), id="picker-list")
            yield Static("↑ ↓ scroll   Enter compare   Esc cancel", id="picker-hint")

    def on_mount(self) -> None:
        option_list = self.query_one("#picker-list", OptionList)
        option_list.highlighted = (
            self.names.index(self.initial) if self.initial in self.names else 0
        )
        option_list.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ParameterGroupDialog(ModalScreen[bool]):
    """A cluster's parameters, optionally compared with (and switched to) another group.

    Dismisses with True when the cluster's parameter group was changed.
    """

    DEFAULT_CSS = """
    ParameterGroupDialog {
        align: center middle;
    }
    ParameterGroupDialog > Vertical {
        width: 90%;
        height: 90%;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    ParameterGroupDialog #pg-title {
        height: auto;
        margin-bottom: 1;
    }
    ParameterGroupDialog #pg-table {
        height: 1fr;
    }
    ParameterGroupDialog #pg-summary {
        height: auto;
        margin-top: 1;
    }
    """

    # two "escape" bindings so the footer says what it does; check_action
    # enables only the one that applies
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("escape", "stop_comparing", "Stop comparing"),
        Binding("c", "compare", "Compare"),
        Binding("a", "apply", "Apply compared group"),
    ]

    def __init__(self, session: boto3.Session, cluster_id: str, group_name: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_id = cluster_id
        self.group_name = group_name
        self.family = ""
        self._current: dict[str, Optional[str]] = {}
        # group name -> parameters, so switching back and forth doesn't refetch
        self._cache: dict[str, dict[str, Optional[str]]] = {}
        self._others: list[str] = []
        self._other_name: Optional[str] = None

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(id="pg-title")
            yield DataTable(id="pg-table")
            yield Static(id="pg-summary")
        yield Footer()

    def on_mount(self) -> None:
        title = self.query_one("#pg-title", Static)
        try:
            self._current = get_cluster_parameters(self.session, self.group_name)
        except Exception as e:
            title.update(f"Could not load parameter group {self.group_name}: {e}")
            self.refresh_bindings()  # nothing to compare: "c" stays disabled
            return
        self._cache[self.group_name] = self._current

        try:
            self.family, self._others = comparable_groups(
                list_cluster_parameter_groups(self.session), self.group_name
            )
        except Exception as e:
            self.notify(f"Error listing parameter groups: {e}", severity="error")

        family = f" ({self.family})" if self.family else ""
        title.update(f"Cluster {self.cluster_id} uses parameter group "
                     f"{self.group_name}{family}")
        table = self.query_one("#pg-table", DataTable)
        table.cursor_type = "row"
        # let the yellow difference color show on the highlighted row
        table.cursor_foreground_priority = "renderable"
        self._show()
        table.focus()

    def _show(self) -> None:
        """Redraw the table (and summary) for the current comparison."""
        other = self._cache.get(self._other_name) if self._other_name else None
        rows = compare_parameters(self._current, other)

        table = self.query_one("#pg-table", DataTable)
        table.clear(columns=True)
        table.add_column("Parameter")
        table.add_column(self.group_name)
        if self._other_name:
            table.add_column(self._other_name)
        for name, value, other_value, differs in rows:
            cells = [name, _value_text(value, differs)]
            if self._other_name:
                cells.append(_value_text(other_value, differs))
            table.add_row(*cells)

        self.query_one("#pg-summary", Static).update(self._summary(rows))
        self.refresh_bindings()

    def _summary(self, rows: list[CompareRow]) -> Text:
        if not self._others:
            family = f"{self.family} " if self.family else ""
            return Text(f"No other {family}parameter groups to compare with.")
        if not self._other_name:
            return Text("Press c to compare with another parameter group.")
        switch = (f"Press a to switch the cluster to {self._other_name}, "
                  "Esc to stop comparing.")
        differ = sum(1 for row in rows if row[3])
        if differ:
            return Text(f"{differ} of {len(rows)} parameters differ (highlighted). {switch}",
                        style=TRANSITIONAL_STYLE)
        return Text(f"No differences: all {len(rows)} parameters match. {switch}")

    def action_compare(self) -> None:
        if self._others:
            self.app.push_screen(
                GroupPickerDialog(self.group_name, self._others, self._other_name),
                self._compare_with,
            )

    def _compare_with(self, name: Optional[str]) -> None:
        """Show the diff with the picked group; None (picker cancelled) shows no diff."""
        if name and name not in self._cache:
            try:
                self._cache[name] = get_cluster_parameters(self.session, name)
            except Exception as e:
                self.notify(f"Error loading parameter group {name}: {e}", severity="error")
                name = None
        self._other_name = name
        self._show()

    def action_stop_comparing(self) -> None:
        self._compare_with(None)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "close":
            return not self._other_name
        if action == "stop_comparing":
            return bool(self._other_name)
        if action == "compare":
            # shown but disabled when there's nothing to compare with
            return True if self._others else None
        if action == "apply":
            # shown but disabled until there's a group to switch to
            return True if self._other_name else None
        return True

    def action_apply(self) -> None:
        new_group = self._other_name
        if not new_group:
            return
        question = (
            f"Are you sure you want to change the parameter group of cluster "
            f"{self.cluster_id} from {self.group_name} to {new_group}? Parameters "
            f"that apply on reboot take effect only after each instance is rebooted."
        )

        def on_answer(confirmed: bool | None) -> None:
            if not confirmed:
                return
            try:
                set_cluster_parameter_group(self.session, self.cluster_id, new_group)
            except Exception as e:
                self.app.push_screen(MessageDialog(
                    f"Failed to change the parameter group of cluster {self.cluster_id}: {e}"))
                return
            self.app.notify(
                f"Cluster {self.cluster_id} now uses parameter group {new_group}. "
                "Instances whose PG Status is pending-reboot need a reboot to apply it.",
                timeout=10,
            )
            self.dismiss(True)

        self.app.push_screen(ConfirmDialog(question), on_answer)

    def action_close(self) -> None:
        self.dismiss(False)
