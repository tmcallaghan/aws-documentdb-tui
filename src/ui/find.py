"""Find: filter a table to the rows containing every word searched for.

Shared by the cluster, instance, and shard tables. Matching is on the text
shown in each cell, ignoring case; every word must appear in some cell of
the row. Matched text is highlighted.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Optional, Sequence

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static

# black on light blue: readable on the dark background and on the highlighted row,
# and not one of the status colors (green/red/yellow)
MATCH_STYLE = "bold #000000 on #87D7FF"


def find_terms(query: Optional[str]) -> list[str]:
    """The words to find; none for no find (None, or only spaces)."""
    return (query or "").split()


def _patterns(terms: Sequence[str]) -> list[re.Pattern[str]]:
    return [re.compile(re.escape(term), re.IGNORECASE) for term in terms]


def _plain(cell: Any) -> str:
    return cell.plain if isinstance(cell, Text) else str(cell)


def row_matches(cells: Sequence[Any], terms: Sequence[str]) -> bool:
    """True when every term appears in at least one cell (always, with no terms)."""
    texts = [_plain(cell) for cell in cells]
    return all(any(p.search(text) for text in texts) for p in _patterns(terms))


def highlight(cell: Any, terms: Sequence[str]) -> Any:
    """The cell with every occurrence of each term highlighted; unchanged with no terms."""
    if not terms:
        return cell
    # a copy: cached cells are reused for the next render
    text = cell.copy() if isinstance(cell, Text) else Text(str(cell))
    for pattern in _patterns(terms):
        for match in pattern.finditer(text.plain):
            text.stylize(MATCH_STYLE, match.start(), match.end())
    return text


def find_title(base: str, query: Optional[str], shown: int, total: int) -> Text:
    """A table's title, plus the active find and how many rows match it."""
    terms = find_terms(query)
    if not terms:
        return Text(base)
    return Text.assemble(
        base, "   find: ", (f'"{" ".join(terms)}"', MATCH_STYLE), f" ({shown} of {total})"
    )


def ask_find(
    app: App, what: str, current: Optional[str], apply: Callable[[Optional[str]], None]
) -> None:
    """Ask what to find in the table of `what` ("clusters", ...), then apply it.

    apply gets the new find, or None to clear it (Enter with nothing typed). It
    isn't called when the question is cancelled (Esc).
    """

    def answered(query: Optional[str]) -> None:
        if query is not None:
            apply(" ".join(find_terms(query)) or None)

    app.push_screen(FindDialog(f"Find {what}", current or ""), answered)


class FindDialog(ModalScreen[Optional[str]]):
    """Text entry for a find. Dismisses with the text (Enter), or None (Esc)."""

    DEFAULT_CSS = """
    FindDialog {
        align: center middle;
    }
    FindDialog > Vertical {
        width: 60;
        height: auto;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    FindDialog #find-title {
        height: auto;
        margin-bottom: 1;
    }
    FindDialog #find-hint {
        height: auto;
        margin-top: 1;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, title: str, current: str) -> None:
        super().__init__()
        self.find_title = title
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.find_title, id="find-title")
            # the previous find is selected, so typing replaces it
            yield Input(value=self.current, placeholder="words to find", id="find-input")
            yield Static("Enter find (empty: clear)   Esc cancel", id="find-hint")

    def on_mount(self) -> None:
        self.query_one("#find-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss(None)
