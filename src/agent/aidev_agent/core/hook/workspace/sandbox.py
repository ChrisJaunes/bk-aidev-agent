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

工作区 hook 沙箱执行客户端：解析 PaaS 目标、校验 PV、拼装命令、执行与分类。

调用约定：脚本固定位于沙箱内 ``$STORAGE_PATH/agent``（只读 PV 挂载），
命令把 JSON 经 base64 管道送入脚本 stdin：

``printf %s '<base64>' | base64 -d | python3 "<realpath>"``

退出码 ``90`` 表示脚本路径非法或越界，``91`` 表示工作区不可用。
"""

from __future__ import annotations

import base64
import logging
import re
import shlex
import time
from dataclasses import dataclass
from typing import Any

from aidev_agent.core.hook.protocol import HookIdentity, HookPoint
from aidev_agent.core.hook.workspace.codec import (
    MAX_INPUT_BYTES,
    MAX_OUTPUT_BYTES,
    InvalidOutput,
    encode_request,
    parse_output,
)
from aidev_agent.core.hook.workspace.config import WorkspaceHook

__all__ = [
    "RESULT_ALLOW",
    "RESULT_DENY",
    "RESULT_INVALID_OUTPUT",
    "RESULT_RESULT",
    "RESULT_RETRY",
    "RESULT_REWRITE",
    "RESULT_SCRIPT_ERROR",
    "RESULT_TIMEOUT",
    "RESULT_WORKSPACE_UNAVAILABLE",
    "HookOutcome",
    "WorkspaceSandboxExecutor",
]

logger = logging.getLogger(__name__)

RESULT_ALLOW = "allow"
RESULT_DENY = "deny"
RESULT_REWRITE = "rewrite"
RESULT_RESULT = "result"
RESULT_RETRY = "retry"
RESULT_TIMEOUT = "timeout"
RESULT_INVALID_OUTPUT = "invalid_output"
RESULT_SCRIPT_ERROR = "script_error"
RESULT_WORKSPACE_UNAVAILABLE = "workspace_unavailable"

_PAAS_RUNTIME_PREFIX = "paas_sandbox"
_POINT_BUDGET_SECONDS = 30.0
_SAFE_STORAGE_PATH = re.compile(r"/[A-Za-z0-9._/-]*")
_EXIT_SCRIPT_ERROR = 90
_EXIT_WORKSPACE_UNAVAILABLE = 91


@dataclass(frozen=True)
class HookOutcome:
    """一次执行的分类结果；``action`` 仅在成功解析到脚本返回时非空。"""

    result: str
    action: Any = None


class WorkspaceSandboxExecutor:
    """按会话沙箱执行工作区 hook 脚本；所有失败 fail-open。"""

    def __init__(self, resolver: Any) -> None:
        self._resolver = resolver
        self._target: str | None = None
        self._target_resolved = False
        self._budget: dict[tuple[str, str], float] = {}
        self._warned: set[tuple[str, str]] = set()

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------
    def run(
        self,
        point: HookPoint,
        hook: WorkspaceHook,
        identity: HookIdentity,
        payload: Any,
        state: dict | None,
    ) -> HookOutcome:
        """执行一次 hook 并输出恰好一条结构化日志。"""

        started = time.monotonic()
        budget_key = (str(identity.turn_id), point.value)
        outcome = self._execute(point, hook, identity, payload, state, budget_key)
        duration = time.monotonic() - started
        self._budget[budget_key] = self._budget.get(budget_key, 0.0) + duration
        logger.info(
            "[Hook][Workspace] point=%s hook=%s agent=%s session=%s turn=%s duration_ms=%s result=%s",
            point.value,
            hook.name,
            identity.agent_code,
            identity.session_code,
            identity.turn_id,
            int(duration * 1000),
            outcome.result,
        )
        return outcome

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------
    def _execute(
        self,
        point: HookPoint,
        hook: WorkspaceHook,
        identity: HookIdentity,
        payload: Any,
        state: dict | None,
        budget_key: tuple[str, str],
    ) -> HookOutcome:
        if self._budget.get(budget_key, 0.0) >= _POINT_BUDGET_SECONDS:
            self._warn_budget(budget_key)
            return HookOutcome(RESULT_TIMEOUT)

        try:
            request = encode_request(point, hook.name, identity, payload)
        except Exception:  # noqa: BLE001 - 编码失败按 fail-open 跳过
            logger.warning("[Hook][Workspace] encode failed point=%s hook=%s", point.value, hook.name, exc_info=True)
            return HookOutcome(RESULT_INVALID_OUTPUT)
        if len(request.encode("utf-8")) > MAX_INPUT_BYTES:
            logger.warning(
                "[Hook][Workspace] input too large point=%s hook=%s bytes=%s",
                point.value,
                hook.name,
                len(request.encode("utf-8")),
            )
            return HookOutcome(RESULT_INVALID_OUTPUT)

        backend = self._backend_for(state, identity)
        if backend is None:
            return HookOutcome(RESULT_WORKSPACE_UNAVAILABLE)

        storage_path = self._storage_path_for(backend)
        if not storage_path:
            self._warn_once(identity.turn_id, "workspace", point, hook)
            return HookOutcome(RESULT_WORKSPACE_UNAVAILABLE)

        command = self._build_command(hook.script, request, storage_path)
        try:
            result = backend.execute(
                command,
                timeout=int(hook.timeout_seconds),
                max_output_size=MAX_OUTPUT_BYTES + 1,
                state=state,
            )
        except Exception:  # noqa: BLE001 - HTTP 超时 / 连接异常统一按 timeout
            logger.warning(
                "[Hook][Workspace] execute failed point=%s hook=%s", point.value, hook.name, exc_info=True
            )
            return HookOutcome(RESULT_TIMEOUT)

        exit_code = getattr(result, "exit_code", None)
        if exit_code == _EXIT_WORKSPACE_UNAVAILABLE:
            self._warn_once(identity.turn_id, "workspace", point, hook)
            return HookOutcome(RESULT_WORKSPACE_UNAVAILABLE)
        if exit_code == _EXIT_SCRIPT_ERROR:
            logger.warning(
                "[Hook][Workspace] script path rejected point=%s hook=%s script=%s", point.value, hook.name, hook.script
            )
            return HookOutcome(RESULT_SCRIPT_ERROR)
        if exit_code != 0:
            logger.warning(
                "[Hook][Workspace] script exited non-zero point=%s hook=%s exit_code=%s",
                point.value,
                hook.name,
                exit_code,
            )
            return HookOutcome(RESULT_SCRIPT_ERROR)

        stdout = getattr(result, "stdout", None)
        try:
            action = parse_output(point, stdout or "")
        except InvalidOutput as error:
            logger.warning(
                "[Hook][Workspace] invalid output point=%s hook=%s reason=%s", point.value, hook.name, error
            )
            return HookOutcome(RESULT_INVALID_OUTPUT)
        return HookOutcome(action.action, action)

    # ------------------------------------------------------------------
    # 运行时目标与 PV 判定
    # ------------------------------------------------------------------
    def _runtime_target(self) -> str:
        if self._target_resolved:
            return self._target or ""
        self._target_resolved = True
        resolver = self._resolver
        if resolver is None:
            return ""
        try:
            if resolver.has_runtime("ptc") and str(resolver.canonical_runtime("ptc")).startswith(_PAAS_RUNTIME_PREFIX):
                self._target = "ptc"
                return self._target
            for name in resolver.runtime_names():
                if str(resolver.canonical_runtime(name)).startswith(_PAAS_RUNTIME_PREFIX):
                    self._target = name
                    break
        except Exception:  # noqa: BLE001 - 解析失败整轮跳过
            logger.warning("[Hook][Workspace] runtime resolution failed", exc_info=True)
            self._target = None
        return self._target or ""

    def _backend_for(self, state: dict | None, identity: HookIdentity) -> Any | None:
        target = self._runtime_target()
        if not target:
            self._warn_once(identity.turn_id, "runtime", None, None)
            return None
        pv_list = (state or {}).get("runtime_paas_sbx_pv") or []
        has_agent_pv = any(_is_agent_pv(pv) for pv in pv_list if isinstance(pv, dict))
        if not has_agent_pv:
            self._warn_once(identity.turn_id, "workspace", None, None)
            return None
        try:
            backend = self._resolver.resolve_backend(target)
        except Exception:  # noqa: BLE001 - 未知运行时按不可用处理
            logger.warning("[Hook][Workspace] resolve backend failed target=%s", target, exc_info=True)
            self._warn_once(identity.turn_id, "runtime", None, None)
            return None
        if not hasattr(backend, "sandbox_id"):
            self._warn_once(identity.turn_id, "runtime", None, None)
            return None
        if getattr(backend, "sandbox_id", None) is None and not any(
            _is_session_pv(pv) for pv in pv_list if isinstance(pv, dict)
        ):
            # 新建沙箱要求会话 PV 完整，否则会造出缺会话卷的沙箱
            self._warn_once(identity.turn_id, "workspace", None, None)
            return None
        return backend

    # ------------------------------------------------------------------
    # 命令拼装
    # ------------------------------------------------------------------
    def _build_command(self, script: str, request: str, storage_path: str) -> str:
        """拼装命令：工作区根由沙箱内 ``$STORAGE_PATH`` 解析，缺省值与 PV 挂载根同源。"""
        encoded = base64.b64encode(request.encode("utf-8")).decode("ascii")
        quoted_script = shlex.quote(script)
        quoted_payload = shlex.quote(encoded)
        return "\n".join(
            [
                f'ROOT="${{STORAGE_PATH:-{storage_path}}}"',
                'ROOT="${ROOT%/}/agent"',
                'case "$ROOT" in /*) ;; *) exit 91 ;; esac',
                f"SCRIPT={quoted_script}",
                'case "$SCRIPT" in /*) exit 90 ;; esac',
                'case "$SCRIPT" in *..*) exit 90 ;; esac',
                '[ -d "$ROOT" ] && [ -n "$(ls -A "$ROOT" 2>/dev/null)" ] || exit 91',
                'TARGET="$ROOT/$SCRIPT"',
                'REAL="$(realpath -e -- "$TARGET" 2>/dev/null)" || exit 90',
                'case "$REAL" in "$ROOT"/*) ;; *) exit 90 ;; esac',
                f"printf %s {quoted_payload} | base64 -d | python3 \"$REAL\"",
            ]
        )

    @staticmethod
    def _storage_path_for(backend: Any) -> str:
        """取沙箱存储根，与 ``PaasSandboxBackend._build_volume_mounts`` 使用同一属性。"""
        value = getattr(backend, "storage_path", "")
        if not isinstance(value, str):
            return ""
        normalized = value.strip().rstrip("/")
        if not normalized or not _SAFE_STORAGE_PATH.fullmatch(normalized):
            logger.warning("[Hook][Workspace] invalid storage path for workspace root: %r", value)
            return ""
        return normalized

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    def _warn_once(self, turn_id: str, kind: str, point: HookPoint | None, hook: WorkspaceHook | None) -> None:
        key = (str(turn_id), kind)
        if key in self._warned:
            return
        self._warned.add(key)
        logger.warning(
            "[Hook][Workspace] skipped turn=%s reason=%s point=%s hook=%s",
            turn_id,
            kind,
            point.value if point else "",
            hook.name if hook else "",
        )

    def _warn_budget(self, budget_key: tuple[str, str]) -> None:
        key = (budget_key[0], f"budget:{budget_key[1]}")
        if key in self._warned:
            return
        self._warned.add(key)
        logger.warning("[Hook][Workspace] budget exhausted turn=%s point=%s", budget_key[0], budget_key[1])


def _is_agent_pv(pv: dict) -> bool:
    return pv.get("type") == "paas-sbx-pv" and pv.get("mount_path") == "agent" and pv.get("read_only") is True


def _is_session_pv(pv: dict) -> bool:
    return pv.get("type") == "paas-sbx-pv" and pv.get("mount_path") == "session"
