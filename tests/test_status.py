from __future__ import annotations

import asyncio

import pytest
from rich.text import Text
from textual.widgets import DataTable, Static

from src.app import DocDBApp
from src.ui.status import (
    RUNNING_STYLE,
    STOPPED_STYLE,
    TRANSITIONAL_STYLE,
    join_lines,
    label_rows,
    status_text,
)
from src.ui.views import cluster_detail, cluster_list
from tests.test_cluster_views import _patch_aws


@pytest.mark.parametrize("status, style", [
    ("available", RUNNING_STYLE),
    ("active", RUNNING_STYLE),  # elastic clusters and shards
    ("stopped", STOPPED_STYLE),
])
def test_running_is_green_and_stopped_is_red(status, style):
    text = status_text(status)
    assert text.plain == status
    assert str(text.style) == style
    assert (RUNNING_STYLE, STOPPED_STYLE) == ("#5FD75F", "#FF8787")


@pytest.mark.parametrize("status", ["starting", "stopping", "modifying", "creating",
                                    "backing-up", "inaccessible_encryption_creds"])
def test_transitional_status_is_yellow(status):
    text = status_text(status)
    assert text.plain == status
    assert str(text.style) == TRANSITIONAL_STYLE


def test_join_lines_keeps_styles_and_does_not_parse_markup():
    text = join_lines(["a [bold]x[/bold]", Text.assemble("s: ", status_text("starting"))])
    assert text.plain == "a [bold]x[/bold]\ns: starting"
    assert [(text.plain[s.start:s.end], str(s.style)) for s in text.spans] == [
        ("starting", TRANSITIONAL_STYLE),
    ]


def test_label_rows_sorts_case_insensitively_and_aligns():
    text = label_rows([("status", status_text("starting")), ("Zone", "a"), ("ARN", "x")])
    assert text.plain.splitlines() == [
        "  ARN                 x",
        "  status              starting",
        "  Zone                a",
    ]
    assert [text.plain[s.start:s.end] for s in text.spans] == ["starting"]


def test_label_rows_widens_for_long_labels():
    lines = label_rows([("A Very Long Label Name", "x"), ("B", "y")]).plain.splitlines()
    assert lines[0] == "  A Very Long Label Name  x"
    assert lines[1].startswith("  B  ") and lines[1].index("y") == lines[0].index("x")


def _yellow_words(content: Text) -> list[str]:
    return [content.plain[s.start:s.end] for s in content.spans if str(s.style) == TRANSITIONAL_STYLE]


def test_transitional_status_yellow_on_main_and_detail_screens(monkeypatch):
    _patch_aws(monkeypatch)
    real_list = cluster_list.list_clusters

    def with_starting_zeta(session):
        clusters = real_list(session)
        for c in clusters:
            if c["id"] == "Zeta":
                c["status"] = "starting"
        return clusters

    monkeypatch.setattr(cluster_list, "list_clusters", with_starting_zeta)
    real_detail = cluster_detail.get_cluster_detail
    monkeypatch.setattr(cluster_detail, "get_cluster_detail",
                        lambda s, cid: {**real_detail(s, cid), "status": "stopping"})

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test() as pilot:
            await pilot.pause()
            table = app.screen.query_one("#cluster-table", DataTable)
            statuses = {str(table.get_row_at(i)[0]): table.get_row_at(i)[2]
                        for i in range(table.row_count)}
            assert str(statuses["Zeta"].style) == TRANSITIONAL_STYLE
            assert str(statuses["alpha"].style) == RUNNING_STYLE
            assert str(statuses["beta-elastic"].style) == RUNNING_STYLE  # "active"

            await pilot.press("enter")  # alpha detail, live status mocked as "stopping"
            await pilot.pause()
            info = app.screen.query_one("#cluster-info", Static).content
            assert _yellow_words(info) == ["stopping"]
            assert "  Status              stopping" in info.plain

    asyncio.run(run())


def _rendered_status_color(table: DataTable, row: int, word: str) -> str:
    """Foreground hex color actually rendered for `word` in a table row."""
    from textual.geometry import Region

    line = table.render_lines(Region(0, row + 1, table.size.width, 1))[0]
    seg = next(s for s in line if s.text.strip() == word)
    return seg.style.color.triplet.hex.upper()


def test_rendered_colors_including_cursor_row_instances_and_shards(monkeypatch):
    _patch_aws(monkeypatch)
    real_list = cluster_list.list_clusters

    def mixed(session):
        statuses = {"alpha": "starting", "Zeta": "stopped"}
        return [{**c, "status": statuses[c["id"]]} for c in real_list(session)]

    monkeypatch.setattr(cluster_list, "list_clusters", mixed)
    monkeypatch.setattr(cluster_detail, "list_instances", lambda s, cid: [
        {"id": "i-1", "status": "rebooting", "role": "Writer", "az": "a",
         "region": "r", "instance_class": "db.r6g.large"},
        {"id": "i-2", "status": "available", "role": "Reader", "az": "b",
         "region": "r", "instance_class": "db.r6g.large"},
        {"id": "i-3", "status": "stopped", "role": "Reader", "az": "c",
         "region": "r", "instance_class": "db.r6g.large"},
    ])
    from src.ui.views import elastic_cluster_detail
    from tests.test_cluster_views import ELASTIC_DETAIL
    monkeypatch.setattr(elastic_cluster_detail, "get_elastic_cluster_detail", lambda s, a: {
        **ELASTIC_DETAIL,
        "shards": [{"id": "s1", "status": "starting", "create_time": "t"},
                   {"id": "s2", "status": "active", "create_time": "t"},
                   {"id": "s3", "status": "stopped", "create_time": "t"}],
    })

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=(140, 30)) as pilot:
            await pilot.pause()
            table = app.screen.query_one("#cluster-table", DataTable)
            assert table.cursor_row == 0  # alpha is highlighted
            # alpha (starting, highlighted), beta-elastic (active), Zeta (stopped)
            assert _rendered_status_color(table, 0, "starting") == TRANSITIONAL_STYLE
            assert _rendered_status_color(table, 1, "active") == RUNNING_STYLE
            assert _rendered_status_color(table, 2, "stopped") == STOPPED_STYLE
            await pilot.press("down", "down")  # colors survive the highlight too
            await pilot.pause()
            assert _rendered_status_color(table, 2, "stopped") == STOPPED_STYLE
            await pilot.press("up", "up")
            await pilot.pause()

            await pilot.press("enter")
            await pilot.pause()
            inst = app.screen.query_one("#instance-table", DataTable)
            assert _rendered_status_color(inst, 0, "rebooting") == TRANSITIONAL_STYLE
            assert _rendered_status_color(inst, 1, "available") == RUNNING_STYLE
            assert _rendered_status_color(inst, 2, "stopped") == STOPPED_STYLE

            await pilot.press("escape", "down", "enter")
            await pilot.pause()
            shards = app.screen.query_one("#shard-table", DataTable)
            assert _rendered_status_color(shards, 0, "starting") == TRANSITIONAL_STYLE
            assert _rendered_status_color(shards, 1, "active") == RUNNING_STYLE
            assert _rendered_status_color(shards, 2, "stopped") == STOPPED_STYLE

    asyncio.run(run())
