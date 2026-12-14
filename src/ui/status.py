from __future__ import annotations

from rich.text import Text

# elastic clusters and shards report "active" where instance-based ones report "available"
RUNNING_STATUSES = {"available", "active"}
STOPPED_STATUS = "stopped"

# explicit hex colors: named ANSI colors are remapped by Textual's palette (e.g. "yellow"
# renders orange). These stay green/red/yellow when downgraded to 256 or 16 colors and
# keep at least 4.5:1 contrast on both the background and the navy row highlight.
RUNNING_STYLE = "#5FD75F"
STOPPED_STYLE = "#FF8787"
TRANSITIONAL_STYLE = "#FFD700"


def status_style(status: str) -> str:
    """Green when running, red when stopped, yellow for anything in between."""
    if status in RUNNING_STATUSES:
        return RUNNING_STYLE
    if status == STOPPED_STATUS:
        return STOPPED_STYLE
    return TRANSITIONAL_STYLE


def status_text(status: str) -> Text:
    """Status text colored by status_style."""
    return Text(status, style=status_style(status))


def parameter_group_status_text(status: str) -> Text:
    """Parameter group status: green when in-sync, yellow when pending, plain "—" if none."""
    if status == "—":
        return Text(status)
    return Text(status, style=RUNNING_STYLE if status == "in-sync" else TRANSITIONAL_STYLE)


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
