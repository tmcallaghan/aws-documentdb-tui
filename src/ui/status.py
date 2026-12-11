from __future__ import annotations

from rich.text import Text

# statuses where a cluster, instance or shard is not in the middle of a change
STEADY_STATUSES = {"available", "active", "stopped"}

# explicit hex: the named "yellow" is remapped to orange by Textual's ANSI palette;
# #FFD700 stays yellow when downgraded to 256 or 16 colors
TRANSITIONAL_STYLE = "#FFD700"


def status_text(status: str) -> Text:
    """Status text, shown in yellow while transitioning."""
    return Text(status, style="" if status in STEADY_STATUSES else TRANSITIONAL_STYLE)


def join_lines(lines: list[str | Text]) -> Text:
    """Join plain strings and styled Text into one multi-line Text."""
    return Text("\n").join(Text(line) if isinstance(line, str) else line for line in lines)


def label_rows(rows: list[tuple[str, str | Text]]) -> Text:
    """Aligned "Label  value" lines, sorted alphabetically by label."""
    # values start in column 22, or further right if a label is too long for that
    width = max([20] + [len(label) + 2 for label, _ in rows])
    return join_lines([
        Text.assemble(f"  {label:<{width}}", value)
        for label, value in sorted(rows, key=lambda row: row[0].lower())
    ])
