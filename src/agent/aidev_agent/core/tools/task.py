# -*- coding: utf-8 -*-
"""使用 LangGraph Command 进行状态更新的任务管理工具。

工具返回 Command 对象来更新 LangGraph 状态中的 task_list 字段。
使用 ToolRuntime 进行状态访问和 tool_call_id 注入。
"""

from __future__ import annotations

import enum
import json
import time
from hashlib import blake2s
from typing import Annotated, Any, Dict, List, Optional

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class TeamTaskStatus(str, enum.Enum):
    """任务状态枚举。"""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    DELETED = "deleted"


class TeamTaskRecord(BaseModel):
    """独立任务管理的任务记录。"""

    task_id: str = Field(description="稳定的任务 ID")
    subject: str = Field(description="简要任务标题")
    description: Optional[str] = Field(default=None, description="详细任务描述")
    active_form: Optional[str] = Field(default=None, description="在加载动画中显示的进行时形式")
    status: TeamTaskStatus = Field(default=TeamTaskStatus.PENDING)
    owner: Optional[str] = Field(default=None, description="负责此任务的成员")
    blocked_by: Optional[List[str]] = Field(default=None, description="阻塞此任务的任务 ID 列表")
    blocks: Optional[List[str]] = Field(default=None, description="此任务阻塞的任务 ID 列表")
    metadata: Optional[Dict[str, Any]] = Field(default=None, description="自定义元数据字典")
    created_at_ms: int = Field(default_factory=lambda: int(time.time() * 1000))
    updated_at_ms: Optional[int] = Field(default=None)

    def mark_updated(self) -> None:
        self.updated_at_ms = max(int(time.time() * 1000), _task_revision(self) + 1)


def _coerce_metadata(metadata: Optional[Dict[str, Any] | str]) -> Optional[Dict[str, Any]]:
    """将 metadata 兼容处理为字典，支持模型生成 JSON 字符串的情况。"""
    if metadata is None:
        return None
    if isinstance(metadata, str):
        try:
            parsed = json.loads(metadata)
            return parsed if isinstance(parsed, dict) else {"value": metadata}
        except (json.JSONDecodeError, TypeError):
            return {"value": metadata}
    return metadata


def _get_task_list(state: dict | None) -> List[TeamTaskRecord]:
    """从状态中获取任务列表，不存在则返回空列表。"""
    if state is None:
        return []
    return [task.model_copy(deep=True) for task in state.get("task_list") or []]


def _task_revision(task: TeamTaskRecord) -> int:
    """同一 task_id 冲突时，更新时间优先于创建时间。"""
    return task.updated_at_ms or task.created_at_ms or 0


def merge_task_list(
    left: Optional[List[TeamTaskRecord]],
    right: Optional[List[TeamTaskRecord]],
) -> List[TeamTaskRecord]:
    """按 task_id 合并两次写入。新 ID 追加；同一 ID 保留修订时间更新的那条。"""
    merged = [] if left is None else list(left)
    index = {task.task_id: position for position, task in enumerate(merged)}
    for task in right or []:
        position = index.get(task.task_id)
        if position is None:
            index[task.task_id] = len(merged)
            merged.append(task)
            continue
        if _task_revision(task) > _task_revision(merged[position]):
            merged[position] = task
    return merged


def _make_update_command(task_list: List[TeamTaskRecord], content: str, tool_call_id: str) -> Command:
    """创建一个 Command 来更新状态中的 task_list 并包含一条 ToolMessage。"""
    return Command(
        update={
            "task_list": task_list,
            "messages": [ToolMessage(content=content, tool_call_id=tool_call_id)],
        }
    )


def _make_readonly_command(content: str, tool_call_id: str) -> Command:
    """创建一个仅返回 ToolMessage 而不修改状态的 Command。"""
    return Command(
        update={
            "messages": [ToolMessage(content=content, tool_call_id=tool_call_id)],
        }
    )


_TaskText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TaskCreateItem(BaseModel):
    """一个待创建的任务。"""

    model_config = ConfigDict(extra="forbid")

    subject: _TaskText = Field(description="简要任务标题")
    description: _TaskText = Field(description="详细任务描述，包含上下文和验收标准")
    active_form: Optional[str] = Field(default=None, description="进行时描述，如正在运行测试")
    owner: Optional[str] = Field(default=None, description="任务负责人（智能体名称）")
    metadata: Optional[Dict[str, Any] | str] = Field(default=None, description="自定义元数据")


@tool
def TaskCreate(
    tasks: Annotated[List[TaskCreateItem], Field(min_length=1)],
    runtime: ToolRuntime = None,
) -> Command:
    """一次创建一个或多个任务。将已确定的步骤合并到一次调用中，单个任务也使用数组。
    返回 JSON 的 tasks 数组仅包含本次新建任务，与输入顺序一致。
    调用 TaskGet、TaskUpdate 或设置依赖时原样复制 task_id，不要添加 # 或使用工具调用 ID。

    Args:
        tasks: 非空任务数组，每项必填 subject 和 description，可选 active_form、owner 和 metadata。
    """
    tool_call_id = runtime.tool_call_id if runtime else ""
    records = _get_task_list(runtime.state if runtime else None)
    created = []
    # 并行调用可读到相同的初始列表。用调用 ID 区分批次，位置区分同批条目，重放同一输入时 ID 稳定。
    for position, item in enumerate(tasks, start=len(records)):
        spec = TaskCreateItem.model_validate(item)
        token = blake2s(f"{tool_call_id}:{position}".encode(), digest_size=6).hexdigest()
        record = TeamTaskRecord(
            task_id=f"task_{token}",
            subject=spec.subject,
            description=spec.description,
            active_form=spec.active_form,
            owner=spec.owner,
            metadata=_coerce_metadata(spec.metadata),
        )
        records.append(record)
        created.append({"task_id": record.task_id, "subject": record.subject, "status": record.status.value})
    return _make_update_command(records, json.dumps({"tasks": created}, ensure_ascii=False), tool_call_id)


@tool
def TaskGet(
    task_id: str,
    runtime: ToolRuntime = None,
) -> Command:
    """根据 task_id 检索单个任务的完整详情，包括描述、依赖关系和元数据。

    Args:
        task_id: 原样使用 TaskCreate 或 TaskList 返回的 task_id
    """
    state = runtime.state if runtime else None
    tool_call_id = runtime.tool_call_id if runtime else ""

    tasks = _get_task_list(state)
    for task in tasks:
        if task.task_id == task_id:
            # 仅显示未完成的阻塞任务（排除已完成和已删除的）
            open_blocked_by = []
            if task.blocked_by:
                for bid in task.blocked_by:
                    blocker = next((t for t in tasks if t.task_id == bid), None)
                    if blocker and blocker.status not in (
                        TeamTaskStatus.COMPLETED,
                        TeamTaskStatus.SKIPPED,
                        TeamTaskStatus.DELETED,
                    ):
                        open_blocked_by.append(bid)

            result = {
                "task_id": task.task_id,
                "subject": task.subject,
                "description": task.description,
                "status": task.status.value,
                "owner": task.owner,
                "active_form": task.active_form,
                "blocked_by": open_blocked_by if open_blocked_by else None,
                "blocks": task.blocks,
                "metadata": task.metadata,
                "created_at_ms": task.created_at_ms,
                "updated_at_ms": task.updated_at_ms,
            }
            return _make_readonly_command(content=json.dumps(result, ensure_ascii=False), tool_call_id=tool_call_id)

    return _make_readonly_command(content=json.dumps({"error": f"Task {task_id} not found"}), tool_call_id=tool_call_id)


class TaskUpdateItem(BaseModel):
    """同一任务的多项变更须合并为一项。"""

    model_config = ConfigDict(extra="forbid")

    task_id: _TaskText = Field(description="原样复制 TaskCreate 或 TaskList 返回的 task_id")
    status: Optional[TeamTaskStatus] = Field(default=None, description="新状态。跳过时须在 description 中说明原因")
    subject: Optional[str] = Field(default=None, description="新的任务标题")
    description: Optional[str] = Field(default=None, description="新的任务描述或跳过原因")
    active_form: Optional[str] = Field(default=None, description="进行时描述")
    owner: Optional[str] = Field(default=None, description="新的任务负责人")
    metadata: Optional[Dict[str, Any] | str] = Field(default=None, description="合并元数据，值为 null 的键会删除")
    add_blocked_by: Optional[List[str]] = Field(default=None, description="阻塞此任务的任务 ID 列表")
    add_blocks: Optional[List[str]] = Field(default=None, description="此任务阻塞的任务 ID 列表")


def _link_tasks(blocker: TeamTaskRecord, blocked: TeamTaskRecord) -> None:
    """同时写入依赖双方，确保 reducer 能识别另一端的变更。"""
    if blocked.task_id not in (blocker.blocks or []):
        blocker.blocks = [*(blocker.blocks or []), blocked.task_id]
        blocker.mark_updated()
    if blocker.task_id not in (blocked.blocked_by or []):
        blocked.blocked_by = [*(blocked.blocked_by or []), blocker.task_id]
        blocked.mark_updated()


def _apply_task_update(item: TaskUpdateItem, records: Dict[str, TeamTaskRecord]) -> None:
    task = records[item.task_id]
    description = item.description
    if item.status == TeamTaskStatus.SKIPPED:
        if not description or not description.strip():
            raise ValueError("跳过时必须说明原因")
        description = f"{task.description or task.subject}（跳过原因：{description}）"

    if item.status is not None:
        task.status = item.status
    if item.subject is not None:
        task.subject = item.subject
    if description is not None:
        task.description = description
    if item.active_form is not None:
        task.active_form = item.active_form
    if item.owner is not None:
        task.owner = item.owner

    metadata = _coerce_metadata(item.metadata)
    if metadata is not None:
        if task.metadata is None:
            task.metadata = {}
        for key, value in metadata.items():
            if value is None:
                task.metadata.pop(key, None)
            else:
                task.metadata[key] = value

    for blocker_id in item.add_blocked_by or []:
        _link_tasks(records[blocker_id], task)
    for blocked_id in item.add_blocks or []:
        _link_tasks(task, records[blocked_id])
    task.mark_updated()


@tool
def TaskUpdate(
    tasks: Annotated[List[TaskUpdateItem], Field(min_length=1)],
    runtime: ToolRuntime = None,
) -> Command:
    """一次更新一个或多个任务。单个任务也使用数组，每个 task_id 只出现一次。
    可同时将上一步设为 completed、下一步设为 in_progress。使用 deleted 删除任务。
    整批成功后按输入顺序返回 tasks，每项包含 task_id 和更新后的 status。任一项无效则整批不写入。

    Args:
        tasks: 非空更新数组，每项包含 task_id 及要修改的字段，未提供的字段保持不变。
    """
    tool_call_id = runtime.tool_call_id if runtime else ""
    # 所有改动只作用于副本，整批成功后才通过一个 Command 提交。
    records = _get_task_list(runtime.state if runtime else None)
    by_id = {task.task_id: task for task in records}
    updated = {}
    for raw in tasks:
        item = TaskUpdateItem.model_validate(raw)
        try:
            if item.task_id in updated:
                raise ValueError("Duplicate task_id")
            if not item.model_dump(exclude_none=True, exclude={"task_id"}):
                raise ValueError("No fields to update")
            for key in (item.task_id, *(item.add_blocks or []), *(item.add_blocked_by or [])):
                if key not in by_id:
                    raise ValueError(f"Task {key} not found")
            _apply_task_update(item, by_id)
        except ValueError as exc:
            error = {"task_id": item.task_id, "error": str(exc)}
            return _make_readonly_command(json.dumps(error, ensure_ascii=False), tool_call_id)
        updated[item.task_id] = {"task_id": item.task_id, "status": by_id[item.task_id].status.value}

    content = json.dumps({"tasks": list(updated.values())}, ensure_ascii=False)
    return _make_update_command(records, content, tool_call_id)


@tool
def TaskList(
    runtime: ToolRuntime = None,
) -> Command:
    """列出任务列表中所有任务的摘要信息（task_id、subject、status、owner、blockedBy）。"""
    state = runtime.state if runtime else None
    tool_call_id = runtime.tool_call_id if runtime else ""

    tasks = _get_task_list(state)
    result = []
    for task in tasks:
        # 跳过已删除的任务
        if task.status == TeamTaskStatus.DELETED:
            continue

        # 仅显示未完成的阻塞任务（排除已完成和已删除的）
        open_blocked_by = []
        if task.blocked_by:
            for bid in task.blocked_by:
                blocker = next((t for t in tasks if t.task_id == bid), None)
                if blocker and blocker.status not in (TeamTaskStatus.COMPLETED, TeamTaskStatus.DELETED):
                    open_blocked_by.append(bid)

        result.append(
            {
                "task_id": task.task_id,
                "subject": task.subject,
                "status": task.status.value,
                "owner": task.owner,
                "blockedBy": open_blocked_by if open_blocked_by else None,
            }
        )

    content = json.dumps({"tasks": result}, ensure_ascii=False)
    return _make_readonly_command(content=content, tool_call_id=tool_call_id)


def get_task_tools() -> List[BaseTool]:
    """创建通过 LangGraph 状态运作的任务管理工具。

    工具使用 ToolRuntime 进行状态访问，返回 Command 对象
    来更新 LangGraph 状态中的 task_list 字段。

    Returns:
        工具实例列表：TaskCreate、TaskGet、TaskUpdate、TaskList
    """
    return [TaskCreate, TaskGet, TaskUpdate, TaskList]
