# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making
蓝鲸智云 - AIDev (BlueKing - AIDev) available.
Copyright (C) 2025 THL A29 Limited,
a Tencent company. All rights reserved.
Licensed under the MIT License (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
either express or implied. See the License for the
specific language governing permissions and limitations under the License.
We undertake not to change the open source license (MIT license) applicable
to the current version of the project delivered to anyone in the future.

工作区 hook 处理器：把一条配置包装成 ``HookRunner`` 可直接调用的 handler。

handler 声明 ``hook_timeout_seconds`` 供 runner 取超时，声明 ``hook_logs_itself``
避免执行器与 runner 重复写日志；``deny`` / ``retry`` 通过协议异常改变控制流，
其余失败一律返回 ``None``（保持当前值）。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from aidev_agent.core.hook.protocol import HookAbort, HookContext, HookPoint, HookRetry
from aidev_agent.core.hook.workspace.codec import apply_rewrite
from aidev_agent.core.hook.workspace.config import WorkspaceHook
from aidev_agent.core.hook.workspace.sandbox import (
    RESULT_DENY,
    RESULT_RESULT,
    RESULT_RETRY,
    RESULT_REWRITE,
    HookOutcome,
    WorkspaceSandboxExecutor,
)
from aidev_agent.utils.tool_result import build_tool_rejection_message

__all__ = ["WorkspaceHookHandler", "build_workspace_handlers"]

logger = logging.getLogger(__name__)

_DEFAULT_DENY_REASON = "rejected by workspace hook"


class WorkspaceHookHandler:
    """单条工作区 hook 的 handler；可调用对象同时携带超时与日志约定。"""

    hook_logs_itself = True

    def __init__(self, hook: WorkspaceHook, executor: WorkspaceSandboxExecutor) -> None:
        self.hook = hook
        self._executor = executor
        self.hook_point = hook.point
        self.hook_name = hook.name
        self.hook_timeout_seconds = hook.timeout_seconds

    def __call__(self, context: HookContext) -> Any:
        if not self._matches(context):
            return None
        target = _target_of(context)
        outcome = self._executor.run(
            self.hook.point,
            self.hook,
            context.identity,
            target,
            context.state,
        )
        return self._apply(context, outcome, target)

    # ------------------------------------------------------------------
    # 工具名范围
    # ------------------------------------------------------------------
    def _matches(self, context: HookContext) -> bool:
        if not self.hook.tools:
            return True
        name = _tool_name(context.point, context.payload)
        return name in self.hook.tools

    # ------------------------------------------------------------------
    # action 落地
    # ------------------------------------------------------------------
    def _apply(self, context: HookContext, outcome: HookOutcome, target: Any) -> Any:
        if outcome.action is None:
            return None
        action = outcome.action
        if action.action == RESULT_DENY:
            return self._deny(context, action.reason)
        if action.action == RESULT_RETRY:
            raise HookRetry(action.reason)
        if action.action == RESULT_RESULT:
            return self._tool_result(context, action.payload)
        if action.action == RESULT_REWRITE:
            return apply_rewrite(context.point, target, action.payload)
        return None

    @staticmethod
    def _deny(context: HookContext, reason: str) -> Any:
        reason = reason or _DEFAULT_DENY_REASON
        if context.point is HookPoint.TOOL_PRE and isinstance(context.payload, ToolCallRequest):
            return build_tool_rejection_message(context.payload, reason)
        raise HookAbort(context.point, reason)

    def _tool_result(self, context: HookContext, payload: dict) -> ToolMessage | None:
        request = context.payload
        if not isinstance(request, ToolCallRequest):
            return None
        content = payload.get("content")
        if not isinstance(content, (str, list)):
            logger.warning("[Hook][Workspace] result ignored hook=%s reason=invalid_content", self.hook.name)
            return None
        status = payload.get("status", "success")
        if status not in {"success", "error"}:
            status = "success"
        tool_call = request.tool_call or {}
        try:
            return ToolMessage(
                content=content,
                tool_call_id=tool_call.get("id") or "",
                name=tool_call.get("name") or "",
                status=status,
            )
        except Exception:  # noqa: BLE001 - 构造失败按 fail-open 跳过
            logger.warning("[Hook][Workspace] result ignored hook=%s reason=invalid_message", self.hook.name)
            return None


def build_workspace_handlers(
    hooks: Iterable[WorkspaceHook], executor: WorkspaceSandboxExecutor
) -> dict[HookPoint, tuple[WorkspaceHookHandler, ...]]:
    """按点位聚合配置；保持配置数组顺序。"""

    grouped: dict[HookPoint, list[WorkspaceHookHandler]] = {}
    for hook in hooks:
        grouped.setdefault(hook.point, []).append(WorkspaceHookHandler(hook, executor))
    return {point: tuple(handlers) for point, handlers in grouped.items()}


def _target_of(context: HookContext) -> Any:
    """从点位原生 payload 取实际要编码/改写的对象。

    ``model_pre`` / ``model_post`` 的处理器入参是 ``ProcessorContext``，
    线格式只承载消息列表与模型输出消息，因此在这里取出对应字段。
    """
    if context.point is HookPoint.MODEL_PRE:
        return getattr(context.payload, "messages", None)
    if context.point is HookPoint.MODEL_POST:
        return getattr(context.payload, "response", None)
    return context.payload


def _tool_name(point: HookPoint, payload: Any) -> str:
    if point is HookPoint.TOOL_PRE and isinstance(payload, ToolCallRequest):
        return str((payload.tool_call or {}).get("name") or "")
    if point is HookPoint.TOOL_POST and isinstance(payload, ToolMessage):
        return str(payload.name or "")
    return ""
