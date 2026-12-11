from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

DIALOG_CSS = """
{name} {
    align: center middle;
}
{name} > Vertical {
    width: 64;
    height: auto;
    padding: 1 2;
    border: thick $primary;
    background: $surface;
}
{name} .dialog-message {
    width: 100%;
    margin-bottom: 1;
}
{name} Horizontal {
    width: 100%;
    height: auto;
    align: center middle;
}
{name} Button {
    margin: 0 1;
}
"""


class ConfirmDialog(ModalScreen[bool]):
    """Yes/No question; "No" is focused by default. Dismisses with True for Yes."""

    DEFAULT_CSS = DIALOG_CSS.replace("{name}", "ConfirmDialog")

    BINDINGS = [
        Binding("escape", "answer(False)", "No", show=False),
        Binding("n", "answer(False)", "No", show=False),
        Binding("y", "answer(True)", "Yes", show=False),
        Binding("left", "app.focus_previous", show=False),
        Binding("right", "app.focus_next", show=False),
    ]

    def __init__(self, question: str) -> None:
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.question, classes="dialog-message")
            with Horizontal():
                yield Button("Yes", id="yes")
                yield Button("No", id="no", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, answer: bool) -> None:
        self.dismiss(answer)


class MessageDialog(ModalScreen[None]):
    """Informational message with an OK button."""

    DEFAULT_CSS = DIALOG_CSS.replace("{name}", "MessageDialog")

    BINDINGS = [Binding("escape", "close", "Close", show=False)]

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.message, classes="dialog-message")
            with Horizontal():
                yield Button("OK", id="ok", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#ok", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
