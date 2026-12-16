from __future__ import annotations

import asyncio

from rich.text import Text
from textual.geometry import Region
from textual.widgets import DataTable, Input, Static

from src.app import ClusterDetailScreen, ClusterListScreen, DocDBApp, ElasticClusterDetailScreen
from src.ui.find import (
    MATCH_STYLE,
    FindDialog,
    find_terms,
    find_title,
    highlight,
    row_matches,
)
from src.ui.views import cluster_detail
from tests.test_cluster_views import _patch_aws
from tests.test_cost_ui import _confirm_and_wait, _patch_estimates
from tests.test_operations import Cloud, _settle
from tests.test_unsafe_mode import footer_labels

# --- matching, highlighting, title -------------------------------------------


def test_terms_are_the_words_typed():
    assert find_terms("  reader   stopped ") == ["reader", "stopped"]
    assert find_terms("") == [] and find_terms("   ") == [] and find_terms(None) == []


def test_every_word_must_be_in_some_cell_ignoring_case():
    row = ["prod-1", Text("stopped", style="red"), "Reader", Text("12.5", justify="right")]
    assert row_matches(row, [])
    assert row_matches(row, ["PROD"])
    assert row_matches(row, ["reader", "stopped"])  # in different cells
    assert row_matches(row, ["12.5"])
    assert not row_matches(row, ["reader", "available"])  # every word must match
    # a word doesn't run across cells
    assert not row_matches(row, ["1stopped"])


def test_words_are_literal_text_not_patterns():
    assert row_matches(["db.r6g.large"], ["db.r6g"])
    assert not row_matches(["dbxr6g"], ["db.r6g"])
    assert not row_matches(["abc"], ["a.c"])
    assert row_matches(["(a+b)*"], ["(a+b)*"])


def test_highlight_marks_every_occurrence_and_keeps_the_cell():
    cell = Text("stopping-stop", style="#FFD700", justify="right")
    marked = highlight(cell, ["STOP"])
    assert marked.plain == "stopping-stop" and marked.justify == "right"
    assert str(marked.style) == "#FFD700"
    assert [(s.start, s.end, str(s.style)) for s in marked.spans] == [
        (0, 4, MATCH_STYLE), (9, 13, MATCH_STYLE)]
    assert cell.spans == []  # the cached cell isn't changed
    # plain strings become Text; several words each get marked
    marked = highlight("db.r6g.large", ["r6g", "large"])
    assert [(s.start, s.end) for s in marked.spans] == [(3, 6), (7, 12)]
    # with no find, the cell is returned as is
    assert highlight("x", []) == "x"


def test_title_shows_the_find_and_match_count_only_when_finding():
    assert find_title("Instances", None, 3, 3).plain == "Instances"
    title = find_title("Instances", "reader  stopped", 1, 3)
    assert title.plain == 'Instances   find: "reader stopped" (1 of 3)'
    assert any(str(s.style) == MATCH_STYLE for s in title.spans)


# --- cluster list ------------------------------------------------------------


def run_app(test, size=(220, 40)):
    async def runner() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await test(app, pilot)
    asyncio.run(runner())


async def _find(app, pilot, text: str) -> None:
    """Open the find popup with "f", replace its text, and press Enter."""
    await pilot.press("f")
    await pilot.pause()
    assert isinstance(app.screen, FindDialog)
    app.screen.query_one(Input).value = ""
    if text:
        await pilot.press(*text)
    await pilot.press("enter")
    await pilot.pause()


def _ids(app, table_id: str = "#cluster-table") -> list[str]:
    table = app.screen.query_one(table_id, DataTable)
    return [str(table.get_row_at(i)[0]) for i in range(table.row_count)]


def _title(app, title_id: str = "#cluster-list-title") -> str:
    return str(app.screen.query_one(title_id, Static).content)


def _marked(cell) -> list[str]:
    """The highlighted parts of a cell."""
    return [cell.plain[s.start:s.end] for s in cell.spans if str(s.style) == MATCH_STYLE]


def test_find_filters_rows_shows_the_find_and_highlights_matches(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        assert _title(app) == "DocumentDB Clusters"
        await pilot.press("f")
        await pilot.pause()
        assert isinstance(app.screen, FindDialog)
        assert str(app.screen.query_one("#find-title", Static).content) == "Find clusters"
        assert app.screen.query_one(Input).value == ""
        await pilot.press(*"ELASTIC", "enter")
        await pilot.pause()

        assert _ids(app) == ["beta-elastic"]
        assert _title(app) == 'DocumentDB Clusters   find: "ELASTIC" (1 of 3)'
        row = app.screen.query_one("#cluster-table", DataTable).get_row_at(0)
        assert _marked(row[0]) == ["elastic"] and _marked(row[1]) == ["Elastic"]
        assert _marked(row[2]) == []  # "active" doesn't match

    run_app(test)


def test_words_match_any_column(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await _find(app, pilot, "instance in-sync")  # Type and PG Status
        assert _ids(app) == ["Zeta"]
        await _find(app, pilot, "iopt1")  # Storage Type
        assert _ids(app) == ["alpha"]
        await _find(app, pilot, "5.0")  # Engine and Parameter Group
        assert _ids(app) == ["Zeta"]
        await _find(app, pilot, "7,022")  # storage, as shown
        assert _ids(app) == ["beta-elastic"]
        await _find(app, pilot, "nothing-like-this")
        assert _ids(app) == []
        assert _title(app) == 'DocumentDB Clusters   find: "nothing-like-this" (0 of 3)'

    run_app(test)


def test_popup_starts_with_the_last_find_selected_and_esc_cancels(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await _find(app, pilot, "zeta")
        await pilot.press("f")
        await pilot.pause()
        field = app.screen.query_one(Input)
        assert field.value == "zeta" and field.selected_text == "zeta"
        await pilot.press(*"alpha")  # typing replaces the selected find
        assert field.value == "alpha"
        await pilot.press("escape")  # ...but Esc cancels the change
        await pilot.pause()
        assert isinstance(app.screen, ClusterListScreen)
        assert _ids(app) == ["Zeta"]
        assert _title(app) == 'DocumentDB Clusters   find: "zeta" (1 of 3)'

    run_app(test)


def test_enter_with_nothing_typed_clears_the_find(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await _find(app, pilot, "zeta")
        await pilot.press("f", "backspace", "enter")  # delete the selected find
        await pilot.pause()
        assert _ids(app) == ["alpha", "beta-elastic", "Zeta"]
        assert _title(app) == "DocumentDB Clusters"
        await _find(app, pilot, "   ")  # only spaces: also no find
        assert _title(app) == "DocumentDB Clusters"

    run_app(test)


def test_esc_clears_the_find_and_the_footer_says_so(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        assert "Find" in footer_labels(app) and "Clear find" not in footer_labels(app)
        await pilot.press("escape")  # no find: nothing happens
        await pilot.pause()
        assert isinstance(app.screen, ClusterListScreen)
        await _find(app, pilot, "zeta")
        assert "Clear find" in footer_labels(app)
        await pilot.press("escape")
        await pilot.pause()
        assert _ids(app) == ["alpha", "beta-elastic", "Zeta"]
        assert _title(app) == "DocumentDB Clusters"
        assert "Clear find" not in footer_labels(app)

    run_app(test)


def test_keys_typed_into_the_popup_are_only_text(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await pilot.press("f", *"usqpo")
        await pilot.pause()
        assert app.screen.query_one(Input).value == "usqpo"
        assert app.unsafe_mode is False and isinstance(app.screen, FindDialog)
        await pilot.press("escape")
        await pilot.pause()
        assert app.is_running and isinstance(app.screen, ClusterListScreen)

    run_app(test)


def test_highlight_stays_on_the_cluster_or_starts_at_the_top(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        table = app.screen.query_one("#cluster-table", DataTable)
        await pilot.press("down", "down")  # Zeta
        await _find(app, pilot, "instance")
        assert _ids(app) == ["alpha", "Zeta"] and table.cursor_row == 1
        await _find(app, pilot, "elastic")  # Zeta is gone: start at the top
        assert table.cursor_row == 0
        await pilot.press("escape")  # clearing keeps beta-elastic highlighted
        await pilot.pause()
        assert table.cursor_row == 1

        # actions use the rows shown
        await _find(app, pilot, "zeta")
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen) and app.screen.cluster_id == "Zeta"

    run_app(test)


def test_highlight_is_visible_on_the_highlighted_row(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await _find(app, pilot, "a")  # every cluster
        table = app.screen.query_one("#cluster-table", DataTable)
        assert table.cursor_row == 0
        for row in (0, 1):  # highlighted and not
            line = table.render_lines(Region(0, row + 1, table.size.width, 1))[0]
            marked = [s for s in line if s.style.bgcolor
                      and s.style.bgcolor.triplet.hex.upper() == "#87D7FF"]
            assert marked and all(s.text.lower() == "a" for s in marked)
            assert all(s.style.color.triplet.hex == "#000000" for s in marked)

    run_app(test)


def test_find_stays_through_refresh_and_sort(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await _find(app, pilot, "instance")
        await pilot.press("O")  # reverse the ID sort
        await pilot.pause()
        assert _ids(app) == ["Zeta", "alpha"]
        await pilot.press("r")
        await pilot.pause()
        assert _ids(app) == ["Zeta", "alpha"]
        assert _title(app) == 'DocumentDB Clusters   find: "instance" (2 of 3)'

    run_app(test)


def test_find_includes_the_cost_columns(monkeypatch):
    _patch_aws(monkeypatch)
    _patch_estimates(monkeypatch)

    async def test(app, pilot):
        await _confirm_and_wait(app, pilot)
        await _find(app, pilot, "26,775")  # beta-elastic's total
        assert _ids(app) == ["beta-elastic"]
        cost = app.screen.query_one("#cluster-table", DataTable).get_row_at(0)[10]
        assert _marked(cost) == ["26,775"]

    run_app(test, size=(260, 40))


def test_a_polled_status_is_found_and_highlighted_as_it_changes(monkeypatch):
    _patch_aws(monkeypatch)
    cloud = Cloud(monkeypatch, {"Zeta": ("available", {})})

    async def test(app, pilot):
        await pilot.press("down", "down", "s", "y")
        cloud.states["Zeta"] = ("stopping", {})
        await _settle(app, pilot)
        await _find(app, pilot, "stopping")
        assert _ids(app) == ["Zeta"]
        table = app.screen.query_one("#cluster-table", DataTable)
        assert _marked(table.get_row_at(0)[2]) == ["stopping"]

        # once stopped it no longer matches, and drops out
        cloud.states["Zeta"] = ("stopped", {})
        await _settle(app, pilot)
        assert _ids(app) == []
        assert _title(app) == 'DocumentDB Clusters   find: "stopping" (0 of 3)'

        # op secs ticks every second and keeps its highlight
        await _find(app, pilot, "00:0")
        assert _ids(app) == ["Zeta"]
        await _settle(app, pilot, 0)
        assert _marked(table.get_row_at(0)[3]) == ["00:0"]

    run_app(test)


# --- detail screens ----------------------------------------------------------


def _patch_instances(monkeypatch):
    monkeypatch.setattr(cluster_detail, "list_instances", lambda s, cid: [
        {"id": "alpha-1", "status": "available", "role": "Writer", "az": "us-east-1a",
         "instance_class": "db.r6g.large"},
        {"id": "alpha-2", "status": "available", "role": "Reader", "az": "us-east-1b",
         "instance_class": "db.r6g.large"},
        {"id": "alpha-3", "status": "stopped", "role": "Reader", "az": "us-east-1c",
         "instance_class": "db.r6g.xlarge"},
    ])


def test_instance_find_then_esc_clears_and_esc_again_goes_back(monkeypatch):
    _patch_aws(monkeypatch)
    _patch_instances(monkeypatch)

    async def test(app, pilot):
        await pilot.press("enter")  # alpha
        await pilot.pause()
        assert _title(app, "#instance-section-title") == "Instances"
        assert "Back" in footer_labels(app) and "Clear find" not in footer_labels(app)

        await pilot.press("f")
        await pilot.pause()
        assert str(app.screen.query_one("#find-title", Static).content) == "Find instances"
        await pilot.press(*"reader", "enter")
        await pilot.pause()
        assert _ids(app, "#instance-table") == ["alpha-2", "alpha-3"]
        assert _title(app, "#instance-section-title") == 'Instances   find: "reader" (2 of 3)'
        assert "Clear find" in footer_labels(app) and "Back" not in footer_labels(app)

        await _find(app, pilot, "reader xlarge")
        assert _ids(app, "#instance-table") == ["alpha-3"]

        await pilot.press("escape")  # clears the find, stays here
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert _ids(app, "#instance-table") == ["alpha-1", "alpha-2", "alpha-3"]
        assert _title(app, "#instance-section-title") == "Instances"
        await pilot.press("escape")  # now goes back
        await pilot.pause()
        assert isinstance(app.screen, ClusterListScreen)

        # the next visit starts without a find
        await pilot.press("enter")
        await pilot.pause()
        assert _title(app, "#instance-section-title") == "Instances"

    run_app(test)


def test_detail_screens_start_unfiltered_and_the_list_keeps_its_find(monkeypatch):
    _patch_aws(monkeypatch)
    _patch_instances(monkeypatch)

    async def test(app, pilot):
        await _find(app, pilot, "alpha")
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert _title(app, "#instance-section-title") == "Instances"
        assert len(_ids(app, "#instance-table")) == 3
        await _find(app, pilot, "reader")
        await pilot.press("escape", "escape")
        await pilot.pause()
        assert isinstance(app.screen, ClusterListScreen)
        assert _ids(app) == ["alpha"]
        assert _title(app) == 'DocumentDB Clusters   find: "alpha" (1 of 3)'

    run_app(test)


def test_shard_find(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await pilot.press("down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        await pilot.press("f")
        await pilot.pause()
        assert str(app.screen.query_one("#find-title", Static).content) == "Find shards"
        await pilot.press(*"1,500", "enter")  # shard-a's storage
        await pilot.pause()
        assert _ids(app, "#shard-table") == ["shard-a"]
        assert _title(app, "#shard-section-title") == 'Shards   find: "1,500" (1 of 2)'
        row = app.screen.query_one("#shard-table", DataTable).get_row_at(0)
        assert _marked(row[2]) == ["1,500"]
        assert "Clear find" in footer_labels(app)

        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        assert _ids(app, "#shard-table") == ["shard-a", "shard-b"]
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, ClusterListScreen)

    run_app(test)
