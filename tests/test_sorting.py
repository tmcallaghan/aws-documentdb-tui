from __future__ import annotations

from textual.widgets import DataTable, OptionList

from src.app import ClusterDetailScreen, ElasticClusterDetailScreen
from src.ui.sorting import (
    SortPickerDialog,
    SortState,
    natural_key,
    sort_order,
    sort_value,
)
from src.ui.views import cluster_detail, elastic_cluster_detail
from tests.test_cluster_views import ELASTIC_DETAIL, _patch_aws
from tests.test_cost_ui import _confirm_and_wait, _header_lines, _patch_estimates, run_app

# --- sort_order --------------------------------------------------------------


def test_missing_values_go_last_in_both_directions():
    keys = [[None], [2.0], [10.0], [None], [1.5]]
    assert sort_order(keys, SortState(0)) == [4, 1, 2, 0, 3]
    assert sort_order(keys, SortState(0, reverse=True)) == [2, 1, 4, 0, 3]


def test_strings_ignore_case_and_natural_keys_order_numbers_by_value():
    names = ["inst-10", "Inst-9", "inst-1", "10.0.0", "5.0.0"]
    plain = [[n] for n in names]
    assert [names[i] for i in sort_order(plain, SortState(0))] == [
        "10.0.0", "5.0.0", "inst-1", "inst-10", "Inst-9"]
    natural = [[natural_key(n)] for n in names]
    assert [names[i] for i in sort_order(natural, SortState(0))] == [
        "5.0.0", "10.0.0", "inst-1", "Inst-9", "inst-10"]
    assert sort_value("—", natural=True) is None
    assert sort_value("5.0.0", natural=True) == natural_key("5.0.0")


def test_plain_strings_keep_hex_ids_in_character_order():
    # shard IDs are UUIDs: "7c..." must not count as 7 and sort before "14..."
    ids = ["7c796a4d", "14c3d702", "a75e7c08", "0e4c22c9"]
    assert [ids[i] for i in sort_order([[i] for i in ids], SortState(0))] == [
        "0e4c22c9", "14c3d702", "7c796a4d", "a75e7c08"]


def test_ties_keep_their_original_order():
    keys = [["b", 1], ["a", 1], ["c", 0]]
    assert sort_order(keys, SortState(1)) == [2, 0, 1]
    assert sort_order(keys, SortState(1, reverse=True)) == [0, 1, 2]


def test_choosing_the_current_column_reverses_and_a_new_one_ascends():
    state = SortState(0)
    state.choose(0)
    assert state == SortState(0, reverse=True)
    state.choose(3)
    assert state == SortState(3)


# --- cluster list ------------------------------------------------------------


def _column(app, table_id: str, index: int = 0) -> list[str]:
    table = app.screen.query_one(table_id, DataTable)
    return [str(table.get_row_at(i)[index]) for i in range(table.row_count)]


def _labels(app, table_id: str) -> list[str]:
    return [str(c.label).strip() for c in app.screen.query_one(table_id, DataTable)
            .columns.values()]


async def _pick(app, pilot, column: int) -> None:
    """Open the sort picker with "o" and choose a column."""
    await pilot.press("o")
    await pilot.pause()
    assert isinstance(app.screen, SortPickerDialog)
    app.screen.query_one(OptionList).highlighted = column
    await pilot.press("enter")
    await pilot.pause()


def test_cluster_list_starts_sorted_by_id(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        assert _column(app, "#cluster-table") == ["alpha", "beta-elastic", "Zeta"]
        assert _labels(app, "#cluster-table")[:2] == ["Cluster ID ▲", "Type"]

    run_app(test)


def test_o_picks_a_column_and_cursor_stays_on_the_cluster(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        # the picker lists every column and marks the current sort
        await pilot.press("o")
        await pilot.pause()
        picker = app.screen.query_one(OptionList)
        assert str(picker.get_option_at_index(0).prompt) == "Cluster ID ▲"
        assert picker.option_count == 10 and picker.highlighted == 0
        await pilot.press("escape")
        await pilot.pause()
        assert _column(app, "#cluster-table") == ["alpha", "beta-elastic", "Zeta"]

        # Instances ascending: Zeta 1, alpha 3, elastic 2 shards * 2
        await _pick(app, pilot, 5)
        assert _column(app, "#cluster-table") == ["Zeta", "alpha", "beta-elastic"]
        labels = _labels(app, "#cluster-table")
        assert labels[0] == "Cluster ID" and labels[5] == "Instances ▲"
        table = app.screen.query_one("#cluster-table", DataTable)
        assert table.cursor_row == 1  # still alpha

        # Enter opens the highlighted cluster, not the one at that row before sorting
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert app.screen.cluster_id == "alpha"

    run_app(test)


def test_picking_the_same_column_or_O_reverses(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await _pick(app, pilot, 5)
        await _pick(app, pilot, 5)
        assert _column(app, "#cluster-table") == ["beta-elastic", "alpha", "Zeta"]
        assert _labels(app, "#cluster-table")[5] == "Instances ▼"
        await pilot.press("O")
        await pilot.pause()
        assert _column(app, "#cluster-table") == ["Zeta", "alpha", "beta-elastic"]

    run_app(test)


def test_missing_storage_stays_last_either_way(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        # Zeta has no storage figure ("—")
        await _pick(app, pilot, 6)
        assert _column(app, "#cluster-table") == ["alpha", "beta-elastic", "Zeta"]
        await pilot.press("O")
        await pilot.pause()
        assert _column(app, "#cluster-table") == ["beta-elastic", "alpha", "Zeta"]

    run_app(test)


def test_clicking_a_header_sorts_by_it(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        # the Cluster ID header is already the sort column, so a click reverses it
        await pilot.click("#cluster-table", offset=(2, 0))
        await pilot.pause()
        assert _column(app, "#cluster-table") == ["Zeta", "beta-elastic", "alpha"]
        assert _labels(app, "#cluster-table")[0] == "Cluster ID ▼"

    run_app(test)


def test_refresh_keeps_the_sort_and_the_highlighted_cluster(monkeypatch):
    _patch_aws(monkeypatch)

    async def test(app, pilot):
        await _pick(app, pilot, 5)
        await pilot.press("down", "down")  # beta-elastic
        await pilot.press("r")
        await pilot.pause()
        assert _column(app, "#cluster-table") == ["Zeta", "alpha", "beta-elastic"]
        assert app.screen.query_one("#cluster-table", DataTable).cursor_row == 2

    run_app(test)


def test_cost_sub_columns_sort_and_header_click_sorts_by_total(monkeypatch):
    _patch_aws(monkeypatch)
    _patch_estimates(monkeypatch)

    async def test(app, pilot):
        await _confirm_and_wait(app, pilot)
        await pilot.press("o")
        await pilot.pause()
        picker = app.screen.query_one(OptionList)
        assert picker.option_count == 15
        assert str(picker.get_option_at_index(14).prompt) == "Est. monthly $: Total"
        await pilot.press("escape")
        await pilot.pause()

        # Storage: alpha 45.86, beta 2106.73, Zeta unknown (last)
        await _pick(app, pilot, 11)
        assert _column(app, "#cluster-table") == ["alpha", "beta-elastic", "Zeta"]
        top, bottom = _header_lines(app.screen.query_one("#cluster-table", DataTable))
        assert "▲ Storage" in bottom

        # a click on the shared cost column sorts by total: Zeta 405, alpha 1376, beta
        table = app.screen.query_one("#cluster-table", DataTable)
        x = sum(c.get_render_width(table) for c in list(table.columns.values())[:10]) + 2
        await pilot.click("#cluster-table", offset=(x, 1))
        await pilot.pause()
        assert _column(app, "#cluster-table") == ["Zeta", "alpha", "beta-elastic"]
        top, bottom = _header_lines(table)
        assert "▲ Total" in bottom and "▲ Storage" not in bottom
        assert _labels(app, "#cluster-table")[0] == "Cluster ID"

    run_app(test)


# --- instances and shards ----------------------------------------------------


def _patch_instances(monkeypatch):
    monkeypatch.setattr(cluster_detail, "list_instances", lambda s, cid: [
        {"id": "inst-10", "status": "available", "role": "Reader", "az": "a",
         "instance_class": "db.r6g.large"},
        {"id": "inst-9", "status": "available", "role": "Reader", "az": "b",
         "instance_class": "db.r6g.large"},
        {"id": "inst-2", "status": "available", "role": "Writer", "az": "c",
         "instance_class": "db.r6g.large"},
        {"id": "inst-1", "status": "stopped", "role": "Reader", "az": "a",
         "instance_class": "db.r6g.large"},
    ])
    monkeypatch.setattr(cluster_detail, "get_instance_metrics", lambda s, ids: {
        "inst-10": {"cpu_percent": 5.0}, "inst-9": {"cpu_percent": 50.0},
        "inst-2": {"cpu_percent": 20.0},
    })


def test_instances_start_writer_first_then_by_id(monkeypatch):
    _patch_aws(monkeypatch)
    _patch_instances(monkeypatch)

    async def test(app, pilot):
        await pilot.press("enter")
        await pilot.pause()
        assert _column(app, "#instance-table") == ["inst-2", "inst-1", "inst-9", "inst-10"]
        assert _labels(app, "#instance-table")[2] == "Role ▲"

    run_app(test)


def test_instance_sort_survives_reopening_and_events_follow_the_sort(monkeypatch):
    _patch_aws(monkeypatch)
    _patch_instances(monkeypatch)
    opened = []
    monkeypatch.setattr(cluster_detail, "EventsDialog",
                        lambda s, kind, ident: opened.append(ident) or SortPickerDialog(
                            "", ["x"], SortState(0)))

    async def test(app, pilot):
        await pilot.press("enter")
        await pilot.pause()
        await _pick(app, pilot, 6)  # CPU %
        await pilot.press("O")
        await pilot.pause()
        # inst-1 is stopped: no CPU, so it stays last
        assert _column(app, "#instance-table") == ["inst-9", "inst-2", "inst-10", "inst-1"]
        assert _labels(app, "#instance-table")[6] == "CPU % ▼"

        await pilot.press("escape")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ClusterDetailScreen)
        assert _column(app, "#instance-table") == ["inst-9", "inst-2", "inst-10", "inst-1"]

        # actions use the highlighted row in its sorted place
        await pilot.press("v")
        await pilot.pause()
        assert opened == ["inst-9"]

    run_app(test)


def test_shards_sort_by_storage(monkeypatch):
    _patch_aws(monkeypatch)
    monkeypatch.setattr(elastic_cluster_detail, "get_elastic_cluster_detail", lambda s, arn: {
        **ELASTIC_DETAIL,
        "shards": ELASTIC_DETAIL["shards"] + [
            {"id": "shard-c", "status": "active", "create_time": "2026-01-01"}],
    })

    async def test(app, pilot):
        await pilot.press("down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, ElasticClusterDetailScreen)
        assert _column(app, "#shard-table") == ["shard-a", "shard-b", "shard-c"]
        await _pick(app, pilot, 2)
        # shard-a 1,500 GB, shard-b 2 GB, shard-c no metrics (last)
        assert _column(app, "#shard-table") == ["shard-b", "shard-a", "shard-c"]
        await pilot.press("O")
        await pilot.pause()
        assert _column(app, "#shard-table") == ["shard-a", "shard-b", "shard-c"]
        assert _labels(app, "#shard-table")[2] == "Storage (GB) ▼"

    run_app(test)
