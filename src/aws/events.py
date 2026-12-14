from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import boto3

# DescribeEvents only returns events from the past 14 days
MAX_EVENT_HOURS = 14 * 24
OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def list_events(
    session: boto3.Session, source_type: str, source_id: str, hours: int
) -> list[dict[str, Any]]:
    """Events for one source ("db-cluster" or "db-instance") over the past hours, newest first.

    Each event is {"time", "categories", "message"}.
    """
    client = session.client("docdb")
    events = []
    paginator = client.get_paginator("describe_events")
    for page in paginator.paginate(
        SourceType=source_type, SourceIdentifier=source_id, Duration=hours * 60
    ):
        for event in page["Events"]:
            events.append({
                "time": event.get("Date"),
                "categories": event.get("EventCategories", []),
                "message": event.get("Message", ""),
            })
    # the API returns oldest first; events without a date (not expected) go last
    events.sort(key=lambda e: e["time"] or OLDEST, reverse=True)
    return events
