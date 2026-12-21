"""Producer-owned GOAL cards. Only public task fields cross the SSE boundary."""

from copy import deepcopy
from uuid import uuid4

from ag_ui.core import ActivitySnapshotEvent

DONE = {"completed", "skipped", "cancelled", "failed"}


def project(tasks):
    visible = [task for task in tasks if task.status != "deleted"]
    blockers = {task.task_id for task in visible if task.status not in ("completed", "skipped")}
    rows = []
    for task in visible:
        row = dict(
            task_id=task.task_id,
            subject=task.subject,
            description=task.description or task.subject,
            status="running" if task.status == "in_progress" else task.status.value,
        )
        for key in ("active_form", "owner"):
            if value := getattr(task, key):
                row[key] = value
        if blocked := [key for key in task.blocked_by or [] if key in blockers]:
            row["blocked_by"] = blocked
        rows.append(row)
    return rows


def card(source, text="", previous=None):
    return dict(
        message_id=uuid4().hex,
        goal_id=previous["goal_id"] if previous else uuid4().hex,
        goal_version=previous["goal_version"] + 1 if previous else 1,
        revision=0,
        source_message_id=source,
        goal_content=text,
        goal_status="running",
        tasks=[],
    )


def change(current, status=None, *, tasks=None, reason=None):
    before = deepcopy(current)
    if tasks is not None:
        current["tasks"] = tasks
    if status:
        current["goal_status"] = status
        for task in current["tasks"]:
            if status == "cancelled" and task["status"] not in DONE:
                task["status"] = status
                task.pop("blocked_by", None)
            elif status in ("paused", "failed") and task["status"] == "running":
                task["status"] = status
            elif status == "running" and task["status"] == "paused":
                task["status"] = status
    if reason:
        current["reason"] = reason
    if current != before or not current["revision"]:
        current["revision"] += 1
        return deepcopy(current)
    return None


def snapshot(data):
    content = dict(data)
    return ActivitySnapshotEvent(message_id=content.pop("message_id"), activity_type="GOAL", content=content)
