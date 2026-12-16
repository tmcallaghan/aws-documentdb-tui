"""Background tracking of a cluster start/stop until it finishes.

After a start or stop, only that cluster is polled (every POLL_SECONDS, in a
worker thread) for its status and its members' (instances or shards). The
screens read the shared Operation once a second to show the status and the
elapsed "op secs".
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

import boto3
from rich.console import JustifyMethod
from rich.text import Text
from textual.app import App
from textual.timer import Timer

from src.aws.docdb import get_cluster_state
from src.ui.status import RUNNING_STATUSES, STOPPED_STATUS, TRANSITIONAL_STYLE

POLL_SECONDS = 10
OP_SECS_LABEL = "op secs"
# statuses the cluster and every member must reach for the operation to be done
DONE_STATUSES = {"start": RUNNING_STATUSES, "stop": {STOPPED_STATUS}}

ClusterKey = tuple[str, str]


def _now() -> float:
    return time.monotonic()


@dataclass
class Operation:
    cluster: dict[str, Any]  # {"type", "id", "arn"}
    action: str  # "start" or "stop"
    started: float  # _now()
    finished: Optional[float] = None
    # latest polled status of the cluster and of its members (id -> status)
    status: Optional[str] = None
    members: dict[str, str] = field(default_factory=dict)
    # bumped on every successful poll, so screens apply each result once
    version: int = 0
    polling: bool = False
    error_shown: bool = False
    timer: Optional[Timer] = None

    def elapsed(self, now: Optional[float] = None) -> float:
        if self.finished is not None:
            end = self.finished
        else:
            end = _now() if now is None else now
        return max(0.0, end - self.started)


def cluster_key(cluster: dict[str, Any]) -> ClusterKey:
    # an elastic and an instance-based cluster may share a name
    return cluster["type"], cluster["id"]


def is_done(action: str, status: str, members: dict[str, str]) -> bool:
    """True when the cluster and all its members reached the action's end status."""
    done = DONE_STATUSES[action]
    return status in done and all(s in done for s in members.values())


def format_elapsed(seconds: float) -> str:
    """Minutes:seconds, e.g. "07:42"; minutes keep counting past an hour ("75:03")."""
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes:02d}:{secs:02d}"


def op_secs_text(op: Optional[Operation], justify: JustifyMethod = "left") -> Text:
    """The op secs value: "—" with no operation, yellow while it's running."""
    if op is None:
        return Text("—", justify=justify)
    style = "" if op.finished is not None else TRANSITIONAL_STYLE
    return Text(format_elapsed(op.elapsed()), style=style, justify=justify)


def get_operation(app: App, cluster: dict[str, Any]) -> Optional[Operation]:
    """The cluster's latest start/stop, if one was issued in this run."""
    operations: dict[ClusterKey, Operation] = getattr(app, "operations", {})
    return operations.get(cluster_key(cluster))


def poll_versions(app: App) -> dict[ClusterKey, int]:
    """Every operation's current version: what a screen loaded just now already shows."""
    operations: dict[ClusterKey, Operation] = getattr(app, "operations", {})
    return {key: op.version for key, op in operations.items()}


def track_operation(
    app: App, session: boto3.Session, cluster: dict[str, Any], action: str
) -> Operation:
    """Start timing a start/stop just issued, and poll the cluster until it's done.

    Replaces (and stops polling for) any earlier operation on the same cluster.
    """
    operations: dict[ClusterKey, Operation] = app.operations  # type: ignore[attr-defined]
    key = cluster_key(cluster)
    old = operations.get(key)
    if old is not None and old.timer is not None:
        old.timer.stop()
    op = Operation(cluster=dict(cluster), action=action, started=_now())
    operations[key] = op
    op.timer = app.set_interval(POLL_SECONDS, lambda: _poll(app, session, op))
    _poll(app, session, op)
    return op


def _poll(app: App, session: boto3.Session, op: Operation) -> None:
    # one request at a time; a slow API call just skips a tick
    if op.finished is not None or op.polling:
        return
    op.polling = True

    def fetch() -> None:
        # worker thread: AWS call only, the result is applied on the app thread
        try:
            state, error = get_cluster_state(session, op.cluster), None
        except Exception as e:
            state, error = None, e
        try:
            app.call_from_thread(_apply, app, op, state, error)
        except RuntimeError:
            pass  # the app is shutting down

    app.run_worker(fetch, thread=True, group="operations", exit_on_error=False)


def _apply(
    app: App,
    op: Operation,
    state: Optional[tuple[str, dict[str, str]]],
    error: Optional[Exception],
) -> None:
    op.polling = False
    if get_operation(app, op.cluster) is not op:
        return  # replaced by a newer start/stop
    name = op.cluster["id"]
    if state is None:
        # keep polling; say so once rather than every few seconds
        if not op.error_shown:
            op.error_shown = True
            app.notify(f"Could not check the status of cluster {name}: {error} "
                       "(still retrying)", severity="error")
        return
    op.status, op.members = state
    op.version += 1
    if is_done(op.action, op.status, op.members):
        op.finished = _now()
        if op.timer is not None:
            op.timer.stop()
        verb = "Started" if op.action == "start" else "Stopped"
        app.notify(f"{verb} cluster {name} in {format_elapsed(op.elapsed())} "
                   f"(now {op.status})")
