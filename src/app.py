from __future__ import annotations

from dataclasses import replace

import boto3
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.theme import BUILTIN_THEMES
from textual.widgets import Footer, Header

from src.ui.operations import ClusterKey, Operation
from src.ui.sorting import SortState
from src.ui.views.cluster_detail import ClusterDetailView
from src.ui.views.cluster_list import ClusterListView
from src.ui.views.elastic_cluster_detail import ElasticClusterDetailView


# textual-dark with a darker blue row highlight for better contrast.
# #1A3A8C stays blue when downgraded to 256 or 16 colors (TERM=xterm).
DOCDB_THEME = replace(
    BUILTIN_THEMES["textual-dark"],
    name="docdb-dark",
    variables={
        "block-cursor-background": "#1A3A8C",
        "block-cursor-foreground": "#FFFFFF",
    },
)


class ClusterListScreen(Screen):
    BINDINGS = [
        Binding("q", "quit_app", "Quit"),
    ]

    def __init__(self, session: boto3.Session) -> None:
        super().__init__()
        self.session = session

    def compose(self) -> ComposeResult:
        yield Header()
        yield ClusterListView(self.session)
        yield Footer()

    def action_quit_app(self) -> None:
        self.app.exit()


class ClusterDetailScreen(Screen):
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
    ]

    def __init__(self, session: boto3.Session, cluster_id: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_id = cluster_id

    def compose(self) -> ComposeResult:
        yield Header()
        yield ClusterDetailView(self.session, self.cluster_id)
        yield Footer()

    def action_go_back(self) -> None:
        self.app.pop_screen()


class ElasticClusterDetailScreen(Screen):
    BINDINGS = [
        Binding("escape", "go_back", "Back"),
    ]

    def __init__(self, session: boto3.Session, cluster_arn: str) -> None:
        super().__init__()
        self.session = session
        self.cluster_arn = cluster_arn

    def compose(self) -> ComposeResult:
        yield Header()
        yield ElasticClusterDetailView(self.session, self.cluster_arn)
        yield Footer()

    def action_go_back(self) -> None:
        self.app.pop_screen()


UNSAFE_SUBTITLE = "UNSAFE MODE: S starts/stops and e reboots without confirmation"


class DocDBApp(App):
    TITLE = "Amazon DocumentDB"

    # white on dark red (about 10:1 contrast) so unsafe mode can't be missed
    CSS = """
    App.-unsafe Header {
        background: #8B0000;
        color: #FFFFFF;
    }
    """

    # two "u" bindings so the footer shows the current state; check_action
    # enables only the one that applies
    BINDINGS = [
        Binding("u", "set_unsafe_mode(True)", "Unsafe: off"),
        Binding("u", "set_unsafe_mode(False)", "Unsafe: on"),
    ]

    def __init__(self, session: boto3.Session) -> None:
        super().__init__()
        self.session = session
        # lets "S" start/stop clusters without the yes/no confirmation; always
        # off at launch
        self.unsafe_mode = False
        # table name -> sort state, so a sort survives leaving and reopening a screen
        self.sort_states: dict[str, SortState] = {}
        # each cluster's latest start/stop in this run, for polling and "op secs"
        self.operations: dict[ClusterKey, Operation] = {}

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "set_unsafe_mode":
            return parameters[0] != self.unsafe_mode
        return True

    def action_set_unsafe_mode(self, enabled: bool) -> None:
        self.unsafe_mode = enabled
        self.set_class(enabled, "-unsafe")
        self.sub_title = UNSAFE_SUBTITLE if enabled else ""
        self.refresh_bindings()
        self.notify("Unsafe mode on: S skips the start/stop confirmation and e the reboot "
                    "confirmation" if enabled
                    else "Unsafe mode off", severity="warning" if enabled else "information")

    def on_mount(self) -> None:
        self.register_theme(DOCDB_THEME)
        self.theme = DOCDB_THEME.name
        self.push_screen(ClusterListScreen(self.session))


def run(session: boto3.Session) -> None:
    app = DocDBApp(session)
    app.run()
