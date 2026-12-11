from __future__ import annotations

from dataclasses import replace

import boto3
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.theme import BUILTIN_THEMES
from textual.widgets import Footer, Header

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


class DocDBApp(App):
    TITLE = "Amazon DocumentDB"

    def __init__(self, session: boto3.Session) -> None:
        super().__init__()
        self.session = session

    def on_mount(self) -> None:
        self.register_theme(DOCDB_THEME)
        self.theme = DOCDB_THEME.name
        self.push_screen(ClusterListScreen(self.session))


def run(session: boto3.Session) -> None:
    app = DocDBApp(session)
    app.run()
