from __future__ import annotations

import asyncio
import re

from textual.geometry import Region
from textual.widgets import DataTable, Static

from src.app import DocDBApp
from src.cost import CostEstimate
from src.ui.cost_columns import BANNER, cost_columns
from src.ui.dialogs import ConfirmDialog, MessageDialog
from src.ui.views import cluster_list
from tests.test_cluster_views import _patch_aws

ESTIMATES = {
    ("instance-based", "alpha"): CostEstimate(instance=1329.912, storage=45.86, io=0.0,
                                              backup=0.004),
    ("elastic", "beta-elastic"): CostEstimate(instance=24668.16, storage=2106.73, io=0.0,
                                              backup=0.0),
    ("instance-based", "Zeta"): CostEstimate(instance=404.42, storage=None, io=None,
                                             backup=1.05,
                                             notes=["no storage size", "no I/O data in 30 days"]),
}


def _token_ends(line: str) -> list[int]:
    return [m.end() for m in re.finditer(r"\S+", line)]


# --- layout ------------------------------------------------------------------


def test_cost_columns_layout():
    header, cells = cost_columns([ESTIMATES[("elastic", "beta-elastic")],
                                  ESTIMATES[("instance-based", "Zeta")], None])
    banner, names = header.plain.split("\n")
    assert len(banner) == len(names) == len(cells[0].plain)
    assert BANNER in banner and set(banner.replace(BANNER, "")) == {"─"}
    assert names.split() == ["Instance", "Storage", "IO", "Backup", "Total"]
    assert cells[0].plain.split() == ["24,668", "2,107", "0", "0", "26,775"]
    assert cells[1].plain.split() == ["404", "—", "—", "1", "405*"]
    assert cells[2].plain.split() == ["—"] * 5
    # values are right-aligned under their headers
    for row in cells:
        assert _token_ends(row.plain) == _token_ends(names)


def test_cost_columns_whole_dollars_total_rounds_exact_sum():
    _header, cells = cost_columns([CostEstimate(instance=0.4, storage=0.4, io=0.4, backup=0.0),
                                   CostEstimate(instance=1234567.5, storage=0.5, io=0.0,
                                                backup=0.49)])
    # the total is the exact total rounded, not the sum of the rounded parts
    assert cells[0].plain.split() == ["0", "0", "0", "0", "1"]
    assert cells[1].plain.split() == ["1,234,568", "0", "0", "0", "1,234,568"]
    assert "." not in cells[0].plain + cells[1].plain


def test_cost_columns_each_fit_999999_and_grow_beyond():
    header, cells = cost_columns([CostEstimate(instance=1.0, storage=2.0, io=0.0, backup=0.0)])
    names = header.plain.split("\n")[1]
    # five right-aligned sub-columns, each its name plus room for a sort arrow,
    # and at least 7 wide ("999,999")
    assert names == "  Instance    Storage       IO    Backup    Total"
    assert cells[0].plain == "         1          2        0         0        3"
    big_header, big = cost_columns([CostEstimate(instance=12345678.0, storage=0.0, io=0.0,
                                                 backup=0.0)])
    assert big[0].plain.split()[0] == "12,345,678"
    assert len(big_header.plain.split("\n")[1]) == len(big[0].plain)


def test_cost_sort_arrow_goes_before_the_name_without_changing_widths():
    estimates = [CostEstimate(instance=1.0, storage=2.0, io=0.0, backup=0.0)]
    plain_header, plain_cells = cost_columns(estimates)
    header, cells = cost_columns(estimates, ["", "", "", "", " ▼"])
    names = header.plain.split("\n")[1]
    assert names.endswith("▼ Total")
    assert len(names) == len(plain_header.plain.split("\n")[1])
    assert cells == plain_cells
    assert _token_ends(names.replace("▼", " ")) == _token_ends(cells[0].plain)


def test_cost_columns_widen_to_fit_banner():
    header, cells = cost_columns([CostEstimate(0.0, 0.0, 0.0, 0.0)])
    banner, names = header.plain.split("\n")
    assert banner.startswith("─") and banner.endswith("─") and BANNER in banner
    assert len(banner) == len(names) == len(cells[0].plain)


# --- TUI flow ----------------------------------------------------------------


def _patch_estimates(monkeypatch, result=None, error=None):
    calls = []

    def fake_estimate_all(session):
        calls.append(session)
        if error:
            raise error
        return result if result is not None else (dict(ESTIMATES), [])

    monkeypatch.setattr(cluster_list, "estimate_all", fake_estimate_all)
    return calls


def _header_lines(table: DataTable) -> list[str]:
    lines = table.render_lines(Region(0, 0, table.virtual_size.width, table.header_height))
    return ["".join(s.text for s in line).rstrip() for line in lines]


def _cost_cells(table: DataTable) -> dict[str, list[str]]:
    return {str(table.get_row_at(i)[0]): str(table.get_row_at(i)[10]).split()
            for i in range(table.row_count)}


def run_app(test, size=(220, 40)):
    async def runner() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await test(app, pilot)
    asyncio.run(runner())


async def _confirm_and_wait(app, pilot) -> None:
    await pilot.press("p")
    await pilot.pause()
    await pilot.press("y")
    await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()


def test_p_asks_first_and_no_is_default(monkeypatch):
    _patch_aws(monkeypatch)
    calls = _patch_estimates(monkeypatch)

    async def test(app, pilot):
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)
        message = str(app.screen.query_one(".dialog-message", Static).content)
        assert message == ("Are you sure you want to calculate the estimated monthly cost "
                           "of every cluster?")
        assert app.focused.id == "no"
        await pilot.press("enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        table = app.screen.query_one("#cluster-table", DataTable)
        assert calls == []
        assert len(table.columns) == 10 and table.header_height == 1

    run_app(test)


def test_yes_adds_cost_columns_under_one_banner(monkeypatch):
    _patch_aws(monkeypatch)
    calls = _patch_estimates(monkeypatch)

    async def test(app, pilot):
        await _confirm_and_wait(app, pilot)
        assert len(calls) == 1
        table = app.screen.query_one("#cluster-table", DataTable)
        assert table.header_height == 2 and len(table.columns) == 11
        top, bottom = _header_lines(table)
        # every column name is on the second header line, in order
        names = ["Cluster ID", "Type", "Status", "Engine", "Instances", "Storage (GB)",
                 "Storage Type", "Parameter Group", "PG Status", "Instance", "Storage", "IO",
                 "Backup", "Total"]
        position = 0
        for name in names:
            position = bottom.index(name, position) + len(name)
        # the banner spans exactly the cost column's content
        columns = list(table.columns.values())
        cost_left = sum(c.get_render_width(table) for c in columns[:10]) + table.cell_padding
        cost_width = columns[10].content_width
        assert top[:cost_left].strip() == ""
        assert top[cost_left] == "─" and len(top.rstrip()) == cost_left + cost_width
        assert BANNER in top
        assert bottom.rstrip().endswith("Total") and len(bottom.rstrip()) == cost_left + cost_width

        cells = _cost_cells(table)
        assert cells["alpha"] == ["1,330", "46", "0", "0", "1,376"]
        assert cells["beta-elastic"] == ["24,668", "2,107", "0", "0", "26,775"]
        assert cells["Zeta"] == ["404", "—", "—", "1", "405*"]

        messages = [n.message for n in app._notifications]
        assert any("730 hours/month" in m and "priced as running" in m for m in messages)
        warning = next(n.message for n in app._notifications if n.severity == "warning")
        assert warning.splitlines() == [
            "Zeta: no storage size", "Zeta: no I/O data in 30 days",
            "* total excludes categories that could not be estimated (—)",
        ]

    run_app(test)


def test_costs_survive_refresh_and_new_clusters_show_dashes(monkeypatch):
    _patch_aws(monkeypatch)
    only_alpha = {("instance-based", "alpha"): ESTIMATES[("instance-based", "alpha")]}
    _patch_estimates(monkeypatch, result=(only_alpha, []))

    async def test(app, pilot):
        await _confirm_and_wait(app, pilot)
        await pilot.press("down", "r")
        await pilot.pause()
        table = app.screen.query_one("#cluster-table", DataTable)
        cells = _cost_cells(table)
        assert cells["alpha"][0] == "1,330"
        assert cells["beta-elastic"] == ["—"] * 5
        assert table.cursor_row == 1  # cursor kept across the rebuild
        # no warnings: nothing was incomplete
        assert not [n for n in app._notifications if n.severity == "warning"]

    run_app(test)


def test_estimate_failure_is_reported(monkeypatch):
    _patch_aws(monkeypatch)
    _patch_estimates(monkeypatch, error=RuntimeError("AccessDenied: pricing:GetProducts"))

    async def test(app, pilot):
        await _confirm_and_wait(app, pilot)
        assert isinstance(app.screen, MessageDialog)
        text = str(app.screen.query_one(".dialog-message", Static).content)
        assert text == "Could not estimate monthly costs: AccessDenied: pricing:GetProducts"
        await pilot.press("enter")
        await pilot.pause()
        table = app.screen.query_one("#cluster-table", DataTable)
        assert len(table.columns) == 10
        # a failed run can be retried
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmDialog)

    run_app(test)


def test_p_while_calculating_does_not_start_another(monkeypatch):
    _patch_aws(monkeypatch)
    calls = _patch_estimates(monkeypatch)

    async def test(app, pilot):
        app.screen.query_one("ClusterListView")._estimating = True
        await pilot.press("p")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmDialog)
        assert calls == []
        assert any("Already calculating" in n.message for n in app._notifications)

    run_app(test)
