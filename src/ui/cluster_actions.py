from __future__ import annotations

from typing import Any, Callable, Optional

import boto3
from textual.app import App

from src.aws.docdb import (
    get_cluster_status,
    get_instance_status,
    reboot_instance,
    start_cluster,
    stop_cluster,
)
from src.ui.dialogs import ConfirmDialog, MessageDialog
from src.ui.operations import track_operation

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
    app: App,
    session: boto3.Session,
    cluster: dict[str, Any],
    confirm: bool = True,
) -> None:
    """Check live status, confirm (unless confirm=False), then start or stop the cluster.

    Once started or stopped, the cluster is polled in the background until done.
    """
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
        if confirm:
            app.notify(f"{verb} cluster {name}")
        else:
            app.notify(f"{verb} cluster {name} (unsafe mode, no confirmation)",
                       severity="warning")
        track_operation(app, session, cluster, action)

    if not confirm:
        on_answer(True)
        return
    app.push_screen(
        ConfirmDialog(f"Are you sure you want to {action} cluster {name}?"), on_answer
    )


def cannot_reboot_message(instance_id: str, status: str) -> str:
    """Explain why an instance in this status can't be rebooted."""
    if status == "rebooting":
        reason = "it is already rebooting. Wait for it to finish and try again."
    else:
        reason = (f"its status is '{status}'. An instance can only be rebooted when it "
                  "is available.")
    return f"Instance {instance_id} cannot be rebooted because {reason}"


def reboot_question(instance: dict[str, Any]) -> str:
    """The yes/no question asked before rebooting an instance."""
    question = (f"Are you sure you want to reboot instance {instance['id']}? It is "
                "unavailable while it reboots.")
    if instance.get("role") == "Writer":
        question += (" It is the cluster's writer, so the cluster can't accept writes "
                     "until it's back.")
    return question


def reboot_instance_with_check(
    app: App,
    session: boto3.Session,
    instance: dict[str, Any],
    on_change: Callable[[], None],
    confirm: bool = True,
) -> None:
    """Check live status, confirm (unless confirm=False), then reboot the instance."""
    name = instance["id"]
    try:
        status = get_instance_status(session, name)
    except Exception as e:
        app.push_screen(MessageDialog(f"Could not check the status of instance {name}: {e}"))
        return
    if status != "available":
        app.push_screen(MessageDialog(cannot_reboot_message(name, status)))
        return

    def on_answer(confirmed: Optional[bool]) -> None:
        if not confirmed:
            return
        try:
            reboot_instance(session, name)
        except Exception as e:
            app.push_screen(MessageDialog(f"Failed to reboot instance {name}: {e}"))
            return
        if confirm:
            app.notify(f"Rebooting instance {name}")
        else:
            app.notify(f"Rebooting instance {name} (unsafe mode, no confirmation)",
                       severity="warning")
        on_change()

    if not confirm:
        on_answer(True)
        return
    app.push_screen(ConfirmDialog(reboot_question(instance)), on_answer)


def skip_confirmation(app: App, unconfirmed: bool) -> bool:
    """True when the key skips confirmation ("S", or "e") and the app is in unsafe mode."""
    return unconfirmed and bool(getattr(app, "unsafe_mode", False))
