from __future__ import annotations

from datetime import datetime, timezone


def truncate(s: str, maxlen: int) -> str:
    if len(s) <= maxlen:
        return s
    if maxlen <= 3:
        return s[:maxlen]
    return s[: maxlen - 3] + "..."


def format_number(value: float | None, decimals: int = 1) -> str:
    """Number with thousands separators, or "—" when missing."""
    return "—" if value is None else f"{value:,.{decimals}f}"


def format_gb(bytes_used: float | None) -> str:
    """Bytes as GB with thousands separators, or "—" when missing."""
    return format_number(None if bytes_used is None else bytes_used / (1024 ** 3))


def format_datetime(value: datetime | None) -> str:
    """Timestamp as "YYYY-MM-DD HH:MM:SS UTC", or "—" when missing."""
    if value is None:
        return "—"
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
