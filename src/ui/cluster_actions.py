from __future__ import annotations

from typing import Any, Callable, Optional

import boto3
from textual.app import App

from src.aws.docdb import get_cluster_status, start_cluster, stop_cluster
from src.ui.dialogs import ConfirmDialog, MessageDialog

# elastic clusters report "active" where instance-based clusters report "available"
RUNNING_STATUSES = {"available", "active"}


def state_change_for(status: str) -> Optional[str]:
    """Return "start", "stop", or None if the status allows neither."""
    if status == "stopped":
        return "start"
    if status in RUNNING_STATUSES:
        return "stop"
    return None


def cannot_change_message(name: str, status: str) -> str:
    """Explain why a cluster in this status can't be started or stopped."""
    if status in ("starting", "stopping"):
        reason = f"it is already {status}. Wait for it to finish and try again."
    else:
        reason = (
            f"its status is '{status}'. A cluster can only be started when it is "
            "stopped, or stopped when it is available."
        )
    return f"Cluster {name} cannot be started or stopped because {reason}"


def toggle_cluster_state(
    app: App, session: boto3.Session, cluster: dict[str, Any], on_change: Callable[[], None]
) -> None:
    """Check live status, confirm, then start or stop the cluster."""
    name = cluster["id"]
    try:
        status = get_cluster_status(session, cluster)
    except Exception as e:
        app.push_screen(MessageDialog(f"Could not check the status of cluster {name}: {e}"))
        return

    action = state_change_for(status)
    if action is None:
        app.push_screen(MessageDialog(cannot_change_message(name, status)))
        return

    def on_answer(confirmed: Optional[bool]) -> None:
        if not confirmed:
            return
        try:
            if action == "start":
                start_cluster(session, cluster)
            else:
                stop_cluster(session, cluster)
        except Exception as e:
            app.push_screen(MessageDialog(f"Failed to {action} cluster {name}: {e}"))
            return
        verb = "Starting" if action == "start" else "Stopping"
        app.notify(f"{verb} cluster {name}")
        on_change()

    app.push_screen(
        ConfirmDialog(f"Are you sure you want to {action} cluster {name}?"), on_answer
    )
