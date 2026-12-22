"""Goal v3 producer coordination. BKAI owns session properties and chat history."""

import json
import logging
import os
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from aidev_agent.core.goals import card, change, project
from aidev_agent.core.tools.task import TeamTaskRecord
from django.db import transaction
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Overwrite
from rest_framework.response import Response

from aidev_bkplugin.models import GoalCommand, GoalSession

logger = logging.getLogger(__name__)


def enabled():
    return os.getenv("BKAI_GOAL_PROTOCOL_ENABLED", "0").lower() in ("1", "true")


class Conflict(Exception):
    def response(self):
        messages = {
            "GOAL_STALE": "目标或执行已变化，请刷新后重试",
            "GOAL_NOT_EDITABLE": "当前目标无法修改或取消",
            "GOAL_NOT_RESUMABLE": "当前没有可安全恢复的检查点",
            "GOAL_BUSY": "当前会话正在执行，请稍后重试",
            "GOAL_COMMAND_CONFLICT": "同一命令编号不能提交不同内容",
            "GOAL_AMBIGUOUS_SOURCE": "无法唯一确定目标来源消息",
        }
        return Response(
            {"code": str(self), "message": messages.get(str(self), "目标操作未生效，请核对会话状态")}, status=409
        )


def digest(*values):
    return sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def scope(resources, user, session):
    return digest(resources.tenant_id, resources.app_code, user, session)


GOAL_FIELDS = ("goal_id", "goal_version", "goal_content", "goal_status", "source_message_id")


def info(row):
    if not row or not row.current.get("goal_content"):
        return None
    return {**{k: row.current[k] for k in GOAL_FIELDS}, "run_id": row.run_id}


def command_receipt(key, command):
    receipt = GoalCommand.objects.filter(pk=digest(key, command)).values_list("receipt", flat=True).first()
    return {k: v for k, v in receipt.items() if k not in ("delivery", "mode", "run")} if receipt else None


def _restore_card(row, session):
    """Rejoin BKAI's goal with the local stream cursor, never infer a goal from history."""
    goal = (session.get("session_property") or {}).get("goal_info")
    if not goal:
        return {}
    if row.run_id != goal["run_id"]:
        raise Conflict("GOAL_STALE")
    # Older checkpoints kept the entire activity snapshot. Only reuse cursor fields.
    cursor = row.checkpoint.get("cursor") or row.current
    if not cursor.get("message_id"):
        raise Conflict("GOAL_NOT_RESUMABLE")
    return {
        **{k: goal[k] for k in GOAL_FIELDS},
        "message_id": cursor["message_id"],
        "revision": cursor["revision"],
        "tasks": project([TeamTaskRecord.model_validate(t) for t in row.checkpoint.get("tasks", [])]),
    }


def _release_card(row):
    if row.current.get("goal_content"):
        row.checkpoint["cursor"] = {k: row.current[k] for k in ("message_id", "revision")}
        row.current = {}


def check(current, data, run_field):
    version = data.get("expected_goal_version")
    if (
        not current
        or type(version) is not int
        or version != current["goal_version"]
        or data.get("goal_id") != current["goal_id"]
        or data.get(run_field) != current["run_id"]
    ):
        raise Conflict("GOAL_STALE")


def command(row, identifier, params):
    if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 128:
        raise Conflict("GOAL_COMMAND_REQUIRED")
    fingerprint = digest(params)
    obj, new = GoalCommand.objects.get_or_create(
        key=digest(row.key, identifier),
        session=row,
        defaults=dict(
            fingerprint=fingerprint,
            receipt=dict(
                command_id=identifier,
                status="accepted",
                goal_id=params.get("goal_id", ""),
            ),
        ),
    )
    if obj.fingerprint != fingerprint:
        raise Conflict("GOAL_COMMAND_CONFLICT")
    return obj, new


def settle(obj, status, **fields):
    obj.receipt.update(status=status, **fields)
    obj.save(update_fields=["receipt"])


def reject_pending(row):
    for obj in row.goalcommand_set.filter(receipt__status="accepted"):
        settle(obj, "rejected", code="GOAL_ENDED", message="执行已结束")


def logical(item):
    prop = item.get("property") or {}
    return (
        item.get("message_id")
        or (prop.get("builtin_property") or {}).get("message_id")
        or (item.get("builtin_property") or {}).get("message_id")
    )


def remember_marker(key, mid):
    GoalCommand.objects.get_or_create(
        key=digest(key, "display", mid),
        session_id=key,
        defaults={"fingerprint": digest(mid), "receipt": {"marker": mid}},
    )


def markers(key):
    return set(
        GoalCommand.objects.filter(session_id=key, receipt__has_key="marker").values_list("receipt__marker", flat=True)
    )


def restore_markers(records, ids):
    for item in records:
        if item.get("role") == "user" and (mid := logical(item)):
            item["message_id"] = mid
            if mid in ids:
                item["property"] = {**(item.get("property") or {}), "goal_mode": True}


def source(contents, *, after=None):
    pending = []
    for item in reversed(contents):
        if item.get("role") != "user" or (after and logical(item) == after):
            break
        if not ((item.get("property") or {}).get("builtin_property") or {}).get("steering"):
            pending.append(item)
    if len(pending) != 1 or not logical(pending[0]):
        raise Conflict("GOAL_AMBIGUOUS_SOURCE")
    return pending[0]


def plain(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return plain(value.get("text") or value.get("content") or "")
    return "\n".join(plain(part) for part in value or [] if isinstance(part, (dict, str)))


@transaction.atomic
def bind(key, kw, manager, handler, *, session):
    row, _ = GoalSession.objects.select_for_update().get_or_create(pk=key)
    state = row.checkpoint
    current = (session.get("session_property") or {}).get("goal_info")
    status = (current or {}).get("goal_status")
    action = kw.goal_action
    followup = not action and not kw.resume and kw.goal_mode == "keep" and status in ("paused", "failed")
    revising = kw.goal_mode == "enable" and bool(kw.goal_id)
    if revising:
        check(current, kw.model_dump(), "previous_run_id")
        if status not in ("paused", "failed"):
            raise Conflict("GOAL_NOT_EDITABLE")
        followup = True
    # A session written before follow-ups were enabled may carry a saved recovery cursor.
    recovery = state.get("recovery")
    if (
        recovery
        and current
        and not state.get("active")
        and not state.get("interrupt")
        and recovery["run_id"] == current["run_id"]
        and (action or followup or kw.goal_mode == "cancel")
    ):
        row.run_id = recovery["run_id"]
        row.checkpoint = state = recovery["checkpoint"]
    if action:
        obj, new = command(
            row,
            kw.command_id,
            dict(
                goal_action=action,
                goal_id=kw.goal_id,
                previous_run_id=kw.previous_run_id,
                expected_goal_version=kw.expected_goal_version,
            ),
        )
        if not new:
            return obj.receipt
        if not state.get("active"):
            row.current = _restore_card(row, session)
        check(current, kw.model_dump(), "previous_run_id")
        if status != ("paused" if action == "continue" else "failed") or state.get("interrupt"):
            raise Conflict("GOAL_NOT_RESUMABLE")
    if not kw.enable_steering and (kw.goal_mode != "keep" or current):
        raise Conflict("GOAL_UNAVAILABLE")
    if state.get("active") or (
        callable(getattr(handler, "has_active_producer", None)) and handler.has_active_producer(kw.session_code)
    ):
        raise Conflict("GOAL_BUSY")
    if not action and (followup or kw.resume or kw.goal_mode == "cancel"):
        if current and not (kw.resume and state.get("recovery")):
            row.current = _restore_card(row, session)
        elif state.get("cursor") or row.current.get("goal_content"):
            if kw.resume:
                raise Conflict("GOAL_NOT_RESUMABLE")
            row.current = {}
    if state.get("interrupt") and not kw.resume:
        raise Conflict("GOAL_INTERRUPT_PENDING")
    if kw.resume and row.current and not state.get("interrupt"):
        raise Conflict("GOAL_NOT_RESUMABLE")
    if kw.resume and state.get("removed"):
        raise Conflict("GOAL_REMOVED")
    previous = None
    if action or kw.resume or followup:
        if not row.current:
            return
        previous = dict(run_id=row.run_id, checkpoint=deepcopy(state))
        kw.turn_id = state.get("turn", "")
        if followup and kw.input and not revising:
            # The SDK appends inline input before assembling the graph messages.
            state.setdefault("supplements", []).append(kw.input)
        elif followup:
            if kw.input or kw.persist_input:
                raise Conflict("GOAL_SAVED_INPUT_REQUIRED")
            # A failed run may have produced no assistant message between user turns.
            item = source(manager.list_session_contents(kw.session_code), after=state.get("origin"))
            if logical(item) == state.get("origin"):
                raise Conflict("GOAL_DUPLICATE_START")
            state["origin"] = logical(item)
            text = plain(item["content"])
            if revising:
                if not text.strip() or not (item.get("property") or {}).get("goal_mode"):
                    raise Conflict("GOAL_SOURCE_CHANGED")
                if text != row.current["goal_content"]:
                    state["cancel"] = change(row.current, "cancelled", reason="revised")
                    row.current = card(logical(item), text, row.current)
            else:
                state.setdefault("supplements", []).append(text)
    else:
        if status == "paused" and kw.goal_mode != "cancel":
            raise Conflict("GOAL_NOT_RESUMABLE")
        if kw.input or kw.persist_input:
            if kw.goal_mode != "keep":
                raise Conflict("GOAL_SAVED_INPUT_REQUIRED")
            return
        contents = manager.list_session_contents(kw.session_code)
        try:
            item = source(contents)
        except Conflict:
            if kw.goal_mode != "keep" or current:
                raise
            return
        mid = logical(item)
        kw.turn_id = (item.get("property") or {}).get("turn_id") or kw.turn_id or uuid4().hex
        if state.get("origin") == mid:
            raise Conflict("GOAL_DUPLICATE_START")
        if status == "completed" and kw.goal_mode == "keep" and current["run_id"] == row.run_id:
            recovery = dict(run_id=row.run_id, checkpoint=state)
        state = {"origin": mid, "turn": kw.turn_id}
        if recovery and kw.goal_mode == "keep" and current and recovery["run_id"] == current["run_id"]:
            state["recovery"] = recovery
        if kw.goal_mode == "cancel" and current:
            state["cancel"] = change(row.current, "cancelled", reason="mode_cancelled")
        text = plain(item["content"]) if kw.goal_mode == "enable" else ""
        if kw.goal_mode == "enable" and not text.strip():
            raise Conflict("GOAL_EMPTY")
        row.current = card(mid, text)
    if kw.goal_mode == "enable":
        remember_marker(row.key, row.current["source_message_id"])
    row.run_id = uuid4().hex
    kw.goal_binding = row.key + row.run_id
    row.checkpoint = {
        **state,
        "active": True,
        "interrupt": False,
        "safe": False,
        "resume": bool(kw.resume),
        # An unsafe failed graph must not replay tools. A new user turn can still
        # replan from the persisted conversation and the last known task records.
        "manual": bool(action or (followup and (status != "failed" or state.get("safe")))),
        "revising": revising,
        "followup": bool(followup),
        "previous": previous,
        "command": obj.key if action else None,
    }
    row.save()


@transaction.atomic
def publish(key, data, send):
    row = GoalSession.objects.select_for_update().filter(pk=key).first()
    mode = data["execute_kwargs"].get("goal_mode", "keep")
    if data["message_id"].startswith("goal-control-"):
        raise Conflict("GOAL_COMMAND_CONFLICT")
    if not row or not row.checkpoint.get("active") and mode == "keep":
        if mode in ("enable", "cancel"):
            raise Conflict("GOAL_NOT_EDITABLE")
        return send()
    obj, new = command(row, data["message_id"], data)
    if not new:
        if mode in ("enable", "cancel") and obj.receipt["status"] != "accepted":
            return command_receipt(key, data["message_id"])
        return obj.receipt.get("delivery", "published")
    if mode == "enable" and not row.checkpoint.get("active") and not row.checkpoint.get("removed"):
        raise Conflict("STEER_RUN_ENDED")
    if mode in ("enable", "cancel") and (
        not info(row)
        or data.get("goal_id") != row.current["goal_id"]
        or row.current["goal_status"] != "running"
        or not row.checkpoint.get("active")
    ):
        raise Conflict("GOAL_NOT_EDITABLE")
    barrier = row.checkpoint.get("barrier")
    if barrier or row.checkpoint.get("stopping") or row.checkpoint.get("halting"):
        if barrier and barrier["action"] == "pause_goal" and mode != "cancel":
            raise Conflict("STEER_RUN_ENDED")
        raise Conflict("GOAL_ENDED")
    obj.receipt.update(goal_id=row.current.get("goal_id", ""), mode=mode, run=row.run_id)
    obj.receipt["delivery"] = send()
    obj.save()
    return obj.receipt["delivery"]


@transaction.atomic
def stop(key, data, enqueue, *, manager, session):
    row, _ = GoalSession.objects.select_for_update().get_or_create(pk=key)
    action = data["action"]
    obj, new = command(row, data.get("command_id"), data)
    if not new:
        return obj.receipt
    active = row.checkpoint.get("active")
    current = info(row) if active else (session.get("session_property") or {}).get("goal_info")
    check(current, data, "run_id")
    if not active and current["goal_status"] == "running":
        raise Conflict("GOAL_STALE")
    if action not in ("pause_goal", "cancel_goal"):
        raise Conflict("GOAL_ACTION_INVALID")
    if active and current["goal_status"] == "running":
        if row.checkpoint.get("barrier") or row.checkpoint.get("stopping"):
            raise Conflict("GOAL_PAUSING")
        # The control marker and ordinary inputs cross the very same FIFO. The
        # session lock prevents a later publish from passing a terminal marker.
        marker = "goal-control-" + uuid4().hex
        row.checkpoint["barrier"] = dict(action=action, key=obj.key, marker=marker)
        enqueue(marker)
    elif action == "pause_goal":
        raise Conflict("GOAL_NOT_RESUMABLE")
    else:
        manager.update_goal_info(data["session_code"], None)
        row.current = {}
        row.checkpoint = dict(removed=True, origin=row.checkpoint.get("origin"))
        settle(obj, "applied", goal_version=current["goal_version"], goal_status="cancelled")
        reject_pending(row)
    row.save()
    return obj.receipt


def emit(events, frame):
    if frame:
        events.append(("goal_snapshot", frame))


def _closed_tool_batch(history):
    """All parallel calls must have exactly one result before entering steer again."""
    results = []
    for message in reversed(history):
        if isinstance(message, ToolMessage):
            results.append(message.tool_call_id)
            continue
        if not isinstance(message, AIMessage) or not results:
            return False
        expected = [call.get("id") for call in message.tool_calls]
        return len(results) == len(expected) == len(set(results)) and set(results) == set(expected)
    return False


class GoalRun:
    @transaction.atomic
    def __init__(self, binding, writer, manager):
        self.manager = manager
        self.key, self.run_id = binding[:64], binding[64:]
        self.writer = writer
        row = self.read()
        self.text = row.current.get("goal_content", "")
        self.explicit = bool(self.text)
        self.manual = row.checkpoint.get("manual", False)
        self.supplements = list(row.checkpoint.get("supplements", []))
        self.restored_tasks = None
        self.first = True
        self.read_checkpoint = None
        self.checkpoint_id = row.checkpoint.get("checkpoint_id") if self.manual else None
        self.markers = markers(self.key)

    def restore_markers(self, records):
        restore_markers(records, self.markers)

    @transaction.atomic
    def read(self):
        try:
            return GoalSession.objects.select_for_update().get(pk=self.key, run_id=self.run_id)
        except GoalSession.DoesNotExist as exc:
            raise Conflict("GOAL_STALE") from exc

    @staticmethod
    def _validated(checkpoint, run_id, token, terminal):
        values = checkpoint.values
        history = list(values.get("messages") or [])
        pending = tuple(checkpoint.next)
        closed = _closed_tool_batch(history)
        allowed = pending == ("model",) or (pending == ("steer",) and closed) or (not pending and terminal)
        if (
            values.get("goal_run_id") != run_id
            or (token and values.get("goal_boundary") != token)
            or not history
            or getattr(checkpoint, "interrupts", ())
            or getattr(history[-1], "tool_calls", None)
            or (isinstance(history[-1], ToolMessage) and not closed)
            or not allowed
        ):
            raise Conflict("GOAL_NOT_RESUMABLE")
        return values, history

    def _verify_checkpoint(self, cp, *, terminal):
        if not self.read_checkpoint or not cp.get("boundary"):
            return False
        try:
            checkpoint = self.read_checkpoint()
            self._validated(checkpoint, self.run_id, cp["boundary"], terminal)
            config = getattr(checkpoint, "config", None) or {}
            if checkpoint_id := config.get("configurable", {}).get("checkpoint_id"):
                cp["checkpoint_id"] = checkpoint_id
            return True
        except Conflict:
            return False
        except Exception:
            logger.exception("Unable to verify goal checkpoint")
            return False

    def restore(self, checkpoint, messages):
        """Resume at a model boundary or after a fully resolved tool batch."""
        cp = self.read().checkpoint
        previous = cp["previous"]
        values, history = self._validated(
            checkpoint, previous["run_id"], previous["checkpoint"].get("boundary"), previous["checkpoint"].get("safe")
        )
        self.restored_tasks = [TeamTaskRecord.model_validate(t) for t in values.get("task_list") or []]
        if cp.get("followup"):
            if not messages or not isinstance(messages[-1], HumanMessage):
                raise Conflict("GOAL_SOURCE_CHANGED")
            history.append(messages[-1])
        return history

    @transaction.atomic
    def start(self):
        row = self.read()
        frames = []
        cp = row.checkpoint
        cp.pop("previous", None)
        cp.pop("checkpoint_id", None)
        cp.pop("boundary", None)
        if key := cp.pop("command", None):
            settle(GoalCommand.objects.get(pk=key), "applied", goal_version=row.current["goal_version"])
        if self.restored_tasks is not None:
            cp["tasks"] = [t.model_dump(mode="json") for t in self.restored_tasks]
        cancel = cp.pop("cancel", None)
        if cancel:
            frames.append(cancel)
        if row.current and (self.text or row.current["tasks"]):
            restored = [TeamTaskRecord.model_validate(t) for t in cp.get("tasks", [])]
            if frame := change(row.current, "running", tasks=project(restored)):
                frames.append(frame)
            elif cp.get("resume") or self.manual:
                frames.append(deepcopy(row.current))
        if self.text or cancel:
            self.manager.update_goal_info(self.writer.session_code, info(row))
        row.save()
        return frames

    @transaction.atomic
    def boundary(self, state, inputs):
        row = self.read()
        current, cp = row.current, row.checkpoint
        updates, events = {}, []
        if not current or not cp.get("active"):
            return updates, events, [], True
        if self.explicit:
            # Bind this exact boundary to the saved graph, including same-run edits.
            cp["boundary"] = uuid4().hex
            updates.update(goal_run_id=self.run_id, goal_boundary=cp["boundary"])
        previous_status = current["goal_status"]
        tasks = state.get("task_list") or []
        last = (state.get("messages") or [None])[-1]
        final = isinstance(last, AIMessage) and not last.tool_calls and not (self.first and self.manual)
        accepted = state.get("goal_accepted_run") == self.run_id
        if self.first and not cp.get("resume"):
            tasks = [TeamTaskRecord.model_validate(t) for t in cp.get("tasks", [])]
            if self.explicit or "task_list" in state:
                updates.update(task_list=Overwrite(tasks) if "task_list" in state else tasks)
        if self.explicit:
            updates["goal_accepted_run"] = ""
        self.first = False
        rows = project(tasks)
        cp["tasks"] = [task.model_dump(mode="json") for task in tasks]
        if current["goal_status"] == "running" and (self.text or rows or current["revision"]):
            complete = (
                final
                and not inputs
                and not cp.get("stopping")
                and not cp.get("barrier")
                and (accepted if self.text else bool(rows))
                and all(t["status"] in ("completed", "skipped") for t in rows)
            )
            emit(events, change(current, "completed" if complete else None, tasks=rows))
        halt = bool(cp.get("stopping"))
        if halt:
            inputs = []
            cp["halting"] = True
        if barrier := cp.get("barrier"):
            for index, item in enumerate(inputs):
                if item["message_id"] == barrier["marker"]:
                    # Apply every preceding edit before settling the stop in end().
                    inputs = inputs[:index]
                    cp["halting"] = halt = True
                    cp["pause" if barrier["action"] == "pause_goal" else "delete"] = barrier["key"]
                    break
        if self.text and current["goal_status"] != previous_status:
            self.manager.update_goal_info(self.writer.session_code, info(row))
        row.save()
        return updates, events, inputs, halt

    @transaction.atomic
    def apply(self, item, message_id, events, update):
        row = self.read()
        obj = GoalCommand.objects.filter(pk=digest(row.key, item["message_id"])).first()
        if not obj:
            # A control marker must never become a HumanMessage if a publisher rolls back.
            return not item["message_id"].startswith("goal-control-")
        rec = obj.receipt
        current = row.current
        if rec["status"] != "accepted":
            return False
        if (
            rec["run"] != row.run_id
            or not current
            or not row.checkpoint.get("active")
            or row.checkpoint.get("stopping")
        ):
            settle(obj, "rejected", code="GOAL_ENDED", message="执行已结束")
            return False
        mode = rec["mode"]
        if mode == "keep":
            if self.text:
                self.supplements.append(item["content"])
                row.checkpoint["supplements"] = self.supplements
                row.save(update_fields=["checkpoint"])
            settle(obj, "applied", goal_version=current["goal_version"])
            return True
        previous = info(row)
        edit = mode == "enable"
        if not self.text or rec["goal_id"] != current["goal_id"] or current["goal_status"] != "running":
            settle(obj, "rejected", code="GOAL_NOT_EDITABLE", message="目标已结束")
            return False
        if edit and self.text == item["content"]:
            settle(obj, "unchanged")
            return False
        prop = {
            "builtin_property": {
                "message_id": message_id,
                "steering": True,
                "input_id": item["message_id"],
            },
            "turn_id": row.checkpoint["turn"],
        }
        if edit:
            prop["goal_mode"] = True
        payload = dict(
            session_code=self.writer.session_code,
            role="user",
            status="complete",
            content=item["content"],
            message_id=message_id,
            property=prop,
        )
        saved = self.writer.client.api.create_chat_session_content(json=payload, headers=self.writer._get_headers())[
            "data"
        ]
        if not saved or not (saved.get("id") or logical(saved)):
            raise ValueError("Goal edit persistence was not confirmed")
        source_id = logical(saved) or message_id
        item["display"] = {"property": prop, "goal_saved": True, "id": source_id}
        # change() projects cancellation onto the old card only. Preserve the
        # unmodified records for the next version and for the model's TaskList.
        inherited = deepcopy(current["tasks"])
        emit(
            item.setdefault("before", []),
            change(current, "cancelled", reason="revised" if edit else "mode_cancelled"),
        )
        new_text = item["content"] if edit else ""
        row.current = card(source_id, new_text, current if edit else None)
        if edit:
            remember_marker(row.key, source_id)
            emit(item.setdefault("after", []), change(row.current, tasks=inherited))
        target = info(row)
        try:
            self.manager.update_goal_info(self.writer.session_code, target)
        except Exception:
            # A lost PUT response may still mean the platform committed the edit.
            session = self.manager.retrieve_session(self.writer.session_code)
            actual = session.get("session_property") or {}
            if "goal_info" not in actual or actual["goal_info"] != target:
                # Compensate only our own newly created record, never another writer's edit.
                if actual.get("goal_info") == previous and saved.get("id") and source_id == message_id:
                    self.writer.client.api.destroy_chat_session_content(
                        path_params={"id": saved["id"]}, headers=self.writer._get_headers()
                    )
                raise
        self.text = new_text
        if edit:
            self.markers.add(source_id)
        if not edit:
            row.checkpoint["tasks"] = []
            update["task_list"] = Overwrite([])
        update["goal_accepted_run"] = ""
        row.save()
        settle(
            obj,
            "applied",
            goal_version=row.current["goal_version"] if edit else current["goal_version"],
            source_message_id=source_id,
        )
        return True

    def end(self, error=False, interrupt=False):
        try:
            return self._end(error, interrupt)
        except Exception:
            # Even a failed platform patch must not leave the producer lock active.
            failed(self.key + self.run_id)
            raise

    @transaction.atomic
    def _end(self, error, interrupt):
        row = self.read()
        cp = row.checkpoint
        if not cp.get("active"):
            return []
        if cp.get("previous"):
            # The reservation never reached start(), so the previous run still owns recovery.
            failed(self.key + self.run_id)
            return []
        cp.update(active=False, interrupt=interrupt)
        current = row.current
        frame = None
        cp.pop("barrier", None)
        delete = cp.pop("delete", None)
        if delete and self.text:
            frame = change(current, "cancelled", reason="removed")
            settle(
                GoalCommand.objects.get(pk=delete),
                "applied",
                goal_version=current["goal_version"],
                goal_status="cancelled",
            )
            row.checkpoint = cp = dict(removed=True, origin=cp.get("origin"))
            row.current = {}
        elif current["goal_status"] == "running" and (current["revision"] or current["goal_content"]):
            stopping = cp.pop("stopping", False)
            halting = cp.pop("halting", False)
            pause = cp.pop("pause", None)
            safe = not interrupt and self._verify_checkpoint(cp, terminal=not error and (halting or not stopping))
            cp["safe"] = safe
            if stopping and not safe and not self.text:
                frame = change(current, "cancelled", reason="user_stop")
                cp["removed"] = True
            elif interrupt or (safe and (error or stopping or halting)):
                frame = change(current, "paused")
            else:
                frame = change(current, "failed")
            if pause:
                obj = GoalCommand.objects.get(pk=pause)
                if safe and halting and not interrupt:
                    settle(obj, "applied", goal_version=current["goal_version"], goal_status="paused")
                else:
                    settle(obj, "rejected", code="GOAL_NOT_RESUMABLE", message="无法确认安全检查点")
        if frame and self.text:
            self.manager.update_goal_info(self.writer.session_code, None if cp.get("removed") else info(row))
        _release_card(row)
        reject_pending(row)
        row.save()
        return [frame] if frame else []


def prepare(agent, kw, manager):
    run = GoalRun(kw.goal_binding, agent.event_handler, manager)
    row = run.read()
    if not row.checkpoint.get("active") or not row.current:
        raise Conflict("GOAL_STALE")
    if not kw.resume and not kw.goal_action and not kw.input:
        users = [m for m in agent.chat_history if m.role == "user"]
        if (
            not users
            or logical(users[-1].model_dump()) != row.checkpoint["origin"]
            or (
                (not row.checkpoint.get("followup") or row.checkpoint.get("revising"))
                and run.text
                and plain(users[-1].content) != run.text
            )
        ):
            raise Conflict("GOAL_SOURCE_CHANGED")
    kw._goals = run


def failed(binding):
    """Release only the reservation that failed before the producer could emit a terminal frame."""
    if binding:
        _release(binding)


@transaction.atomic
def _release(binding):
    row = GoalSession.objects.select_for_update().filter(pk=binding[:64], run_id=binding[64:]).first()
    if row and row.checkpoint.get("active"):
        if previous := row.checkpoint.get("previous"):
            if key := row.checkpoint.get("command"):
                settle(GoalCommand.objects.get(pk=key), "rejected", code="GOAL_NOT_RESUMABLE", message="恢复未启动")
            row.run_id = previous["run_id"]
            row.checkpoint = previous["checkpoint"]
            row.current = {}
            row.save()
            return
        row.checkpoint.update(active=False, safe=False)
        _release_card(row)
        reject_pending(row)
        row.save()


@transaction.atomic
def hard_stop(key, run_id, manager, session_code):
    row = GoalSession.objects.select_for_update().filter(pk=key).first()
    if not row or not row.checkpoint.get("active") or not row.current:
        return
    if run_id and run_id != row.run_id:
        raise Conflict("GOAL_STALE")
    if row.current["goal_status"] == "running":
        # Only the producer can read the compiled graph after cancellation has settled.
        row.checkpoint["stopping"] = True
        row.save(update_fields=["checkpoint"])
    return row.run_id
