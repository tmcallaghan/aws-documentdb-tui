from __future__ import annotations

from typing import Optional, Sequence

from rich.text import Text

from src.cost import CostEstimate
from src.ui.sorting import ARROW_WIDTH

BANNER = " Estimated Monthly $ "
HEADERS = ("Instance", "Storage", "IO", "Backup", "Total")
SEPARATOR = "  "
# every sub-column fits at least this, so widths don't jump around between clusters
MIN_VALUE = "999,999"


def _money(value: Optional[float]) -> str:
    return "—" if value is None else f"{value:,.0f}"


def _values(estimate: Optional[CostEstimate]) -> list[str]:
    if estimate is None:
        return ["—"] * len(HEADERS)
    total = _money(estimate.total)
    if estimate.total is not None and not estimate.complete:
        total += "*"  # excludes categories that couldn't be estimated
    return [_money(v) for v in (estimate.instance, estimate.storage, estimate.io,
                                 estimate.backup)] + [total]


def cost_values(estimate: Optional[CostEstimate]) -> list[Optional[float]]:
    """The sub-column values in HEADERS order, for sorting; None where unknown."""
    if estimate is None:
        return [None] * len(HEADERS)
    return [estimate.instance, estimate.storage, estimate.io, estimate.backup, estimate.total]


def cost_columns(
    estimates: list[Optional[CostEstimate]], arrows: Sequence[str] = ()
) -> tuple[Text, list[Text]]:
    """Two-line header and one cell per row for the cost sub-columns.

    The five categories share one table column so the "Estimated Monthly $"
    banner can span exactly their combined width. arrows[i], if not "", is the
    sort arrow for HEADERS[i]. It goes in front of the name, which stays
    right-aligned over its values; every header has room for one.
    """
    rows = [_values(e) for e in estimates]
    headers = [
        f"{arrows[i].strip()} {h}" if i < len(arrows) and arrows[i] else h
        for i, h in enumerate(HEADERS)
    ]
    widths = [
        max([len(h) + ARROW_WIDTH, len(MIN_VALUE)] + [len(r[i]) for r in rows])
        for i, h in enumerate(HEADERS)
    ]
    # widen the first sub-column if the banner wouldn't fit
    total_width = sum(widths) + len(SEPARATOR) * (len(widths) - 1)
    widths[0] += max(0, len(BANNER) + 4 - total_width)
    total_width = sum(widths) + len(SEPARATOR) * (len(widths) - 1)

    def line(values: list[str] | tuple[str, ...]) -> str:
        return SEPARATOR.join(v.rjust(w) for v, w in zip(values, widths))

    header = Text(BANNER.center(total_width, "─") + "\n" + line(headers))
    return header, [Text(line(r)) for r in rows]
