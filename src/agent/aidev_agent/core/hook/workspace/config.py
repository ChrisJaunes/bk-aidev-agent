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

工作区 hook 配置：从 ``BKAI_AGENT_HOOKS`` 解析点位、脚本与超时。

解析函数不抛异常：整份配置非法时返回空列表；单条非法时只忽略该条。
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from aidev_agent.core.hook.protocol import HookPoint

__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "HOOKS_ENV_NAME",
    "HOOK_PV_ENV_NAME",
    "WorkspaceHook",
    "hook_pv_id",
    "load_workspace_hooks",
]

logger = logging.getLogger(__name__)

HOOKS_ENV_NAME = "BKAI_AGENT_HOOKS"
HOOK_PV_ENV_NAME = "BKAI_AGENT_HOOK_PV_ID"

DEFAULT_TIMEOUT_SECONDS = 5
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 30

_TOOLS_POINTS = frozenset({HookPoint.TOOL_PRE, HookPoint.TOOL_POST})


@dataclass(frozen=True)
class WorkspaceHook:
    """一条通过校验的工作区 hook；不可变，装配期产出后只读。"""

    name: str
    point: HookPoint
    script: str
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    tools: tuple[str, ...] | None = None


def load_workspace_hooks(environ: Mapping[str, str] | None = None) -> list[WorkspaceHook]:
    """解析 ``BKAI_AGENT_HOOKS``；任何异常都降级为空列表，不阻断 Agent 构建。"""

    source = os.environ if environ is None else environ
    raw = source.get(HOOKS_ENV_NAME)
    if raw is None or not str(raw).strip():
        return []

    try:
        data: Any = json.loads(raw)
    except (TypeError, ValueError):
        logger.error("[Hook][Workspace] invalid JSON in %s, workspace hooks disabled", HOOKS_ENV_NAME)
        return []

    if not isinstance(data, dict):
        logger.error("[Hook][Workspace] %s must be a JSON object, workspace hooks disabled", HOOKS_ENV_NAME)
        return []
    items = data.get("hooks")
    if not isinstance(items, list):
        logger.error("[Hook][Workspace] %s.hooks must be a list, workspace hooks disabled", HOOKS_ENV_NAME)
        return []

    hooks: list[WorkspaceHook] = []
    seen: set[tuple[HookPoint, str]] = set()
    for index, item in enumerate(items):
        try:
            hook = _parse_hook(item, index)
        except Exception:  # noqa: BLE001 - 单条解析异常只影响该条
            logger.warning("[Hook][Workspace] ignored index=%s reason=parse_error", index, exc_info=True)
            continue
        if hook is None:
            continue
        key = (hook.point, hook.name)
        if key in seen:
            logger.warning(
                "[Hook][Workspace] ignored index=%s point=%s name=%s reason=duplicate_name",
                index,
                hook.point.value,
                hook.name,
            )
            continue
        seen.add(key)
        hooks.append(hook)
    return hooks


def hook_pv_id(environ: Mapping[str, str] | None = None) -> str:
    """读取测试通道的 agent 级 PV UUID；未设置时返回空串。"""

    source = os.environ if environ is None else environ
    raw = source.get(HOOK_PV_ENV_NAME)
    return str(raw).strip() if raw else ""


def _parse_hook(item: Any, index: int) -> WorkspaceHook | None:
    if not isinstance(item, dict):
        logger.warning("[Hook][Workspace] ignored index=%s reason=not_object", index)
        return None

    point = _parse_point(item.get("point"), index)
    if point is None:
        return None

    script = _parse_script(item.get("script"), index)
    if script is None:
        return None

    timeout = _parse_timeout(item.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS), index, point, script)
    if timeout is None:
        return None

    name = _parse_name(item.get("name"), script, index, point)
    if name is None:
        return None

    tools = _parse_tools(item, point, index, name)

    return WorkspaceHook(name=name, point=point, script=script, timeout_seconds=timeout, tools=tools)


def _parse_point(raw: Any, index: int) -> HookPoint | None:
    try:
        return HookPoint(raw)
    except (TypeError, ValueError):
        logger.warning("[Hook][Workspace] ignored index=%s reason=invalid_point point=%r", index, raw)
        return None


def _parse_script(raw: Any, index: int) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        logger.warning("[Hook][Workspace] ignored index=%s reason=invalid_script", index)
        return None
    script = raw.strip()
    if script.startswith("/") or ".." in script or "\x00" in script or "\\" in script:
        logger.warning("[Hook][Workspace] ignored index=%s reason=invalid_script script=%r", index, script)
        return None
    return script


def _parse_timeout(raw: Any, index: int, point: HookPoint, script: str) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int) or not MIN_TIMEOUT_SECONDS <= raw <= MAX_TIMEOUT_SECONDS:
        logger.warning(
            "[Hook][Workspace] ignored index=%s point=%s script=%s reason=invalid_timeout timeout=%r",
            index,
            point.value,
            script,
            raw,
        )
        return None
    return raw


def _parse_name(raw: Any, script: str, index: int, point: HookPoint) -> str | None:
    if raw is None:
        return script.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if not isinstance(raw, str) or not raw.strip():
        logger.warning(
            "[Hook][Workspace] ignored index=%s point=%s reason=invalid_name name=%r", index, point.value, raw
        )
        return None
    return raw.strip()


def _parse_tools(item: dict, point: HookPoint, index: int, name: str) -> tuple[str, ...] | None:
    if "tools" not in item:
        return None
    if point not in _TOOLS_POINTS:
        logger.warning(
            "[Hook][Workspace] ignored field index=%s point=%s name=%s field=tools", index, point.value, name
        )
        return None
    raw = item.get("tools")
    if not isinstance(raw, list) or any(not isinstance(tool, str) or not tool for tool in raw):
        logger.warning(
            "[Hook][Workspace] ignored field index=%s point=%s name=%s field=tools reason=invalid_value",
            index,
            point.value,
            name,
        )
        return None
    return tuple(raw)
