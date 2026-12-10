# -*- coding: utf-8 -*-
"""工作区 hook 配置解析测试：整份忽略、单条忽略、字段校验与重名去重。"""

from __future__ import annotations

import json
import logging

from aidev_agent.core.hook.protocol import HookPoint
from aidev_agent.core.hook.workspace.config import (
    HOOKS_ENV_NAME,
    WorkspaceHook,
    load_workspace_hooks,
)


def _config(*hooks: dict) -> dict[str, str]:
    return {HOOKS_ENV_NAME: json.dumps({"hooks": list(hooks)})}


def _hook(**overrides) -> dict:
    payload = {"name": "block-rm", "point": "tool_pre", "script": "hooks/block_rm.py"}
    payload.update(overrides)
    return payload


def test_unset_empty_and_blank_return_empty() -> None:
    assert load_workspace_hooks({}) == []
    assert load_workspace_hooks({HOOKS_ENV_NAME: ""}) == []
    assert load_workspace_hooks({HOOKS_ENV_NAME: "   \n\t "}) == []


def test_invalid_json_returns_empty(caplog) -> None:
    with caplog.at_level(logging.ERROR):
        assert load_workspace_hooks({HOOKS_ENV_NAME: "{not json"}) == []
    assert "invalid JSON" in caplog.text


def test_top_level_not_object_returns_empty(caplog) -> None:
    with caplog.at_level(logging.ERROR):
        assert load_workspace_hooks({HOOKS_ENV_NAME: "[]"}) == []
    assert "must be a JSON object" in caplog.text


def test_hooks_field_not_list_returns_empty() -> None:
    assert load_workspace_hooks({HOOKS_ENV_NAME: json.dumps({"hooks": {}})}) == []


def test_valid_hook_defaults() -> None:
    hooks = load_workspace_hooks(_config(_hook(name=None)))
    assert hooks == [
        WorkspaceHook(
            name="block_rm",
            point=HookPoint.TOOL_PRE,
            script="hooks/block_rm.py",
            timeout_seconds=5,
            tools=None,
        )
    ]


def test_blank_name_derives_from_script() -> None:
    hooks = load_workspace_hooks(_config(_hook(name=None, script="hooks/audit.sh")))
    assert [hook.name for hook in hooks] == ["audit"]


def test_invalid_entries_are_skipped_individually(caplog) -> None:
    config = _config(
        _hook(name="no-point", point="not-a-point"),
        _hook(name="no-script", script=""),
        _hook(name="absolute", script="/etc/passwd"),
        _hook(name="traversal", script="../escape.py"),
        _hook(name="nul", script="hooks/a\x00.py"),
        _hook(name="too-small", timeout_seconds=0),
        _hook(name="too-large", timeout_seconds=31),
        _hook(name="bool-timeout", timeout_seconds=True),
        _hook(name="string-timeout", timeout_seconds="5"),
        _hook(name="ok", script="hooks/ok.py"),
    )
    with caplog.at_level(logging.WARNING):
        hooks = load_workspace_hooks(config)
    assert [hook.name for hook in hooks] == ["ok"]
    assert "reason=invalid_point" in caplog.text
    assert "reason=invalid_script" in caplog.text
    assert "reason=invalid_timeout" in caplog.text


def test_tools_only_apply_to_tool_points(caplog) -> None:
    config = _config(
        _hook(name="model-pre", point="model_pre", tools=["echo"]),
        _hook(name="tool-pre", point="tool_pre", tools=["echo", "read"]),
    )
    with caplog.at_level(logging.WARNING):
        hooks = load_workspace_hooks(config)
    by_name = {hook.name: hook for hook in hooks}
    assert by_name["model-pre"].tools is None
    assert by_name["tool-pre"].tools == ("echo", "read")
    assert "field=tools" in caplog.text


def test_invalid_tools_value_is_ignored(caplog) -> None:
    config = _config(_hook(tools="echo"), _hook(name="second", tools=[1, 2]))
    with caplog.at_level(logging.WARNING):
        hooks = load_workspace_hooks(config)
    assert {hook.name for hook in hooks} == {"block-rm", "second"}
    assert all(hook.tools is None for hook in hooks)
    assert "reason=invalid_value" in caplog.text


def test_duplicate_name_within_point_keeps_first(caplog) -> None:
    config = _config(
        _hook(name="dup", script="hooks/first.py"),
        _hook(name="dup", script="hooks/second.py"),
        _hook(name="dup", point="tool_post", script="hooks/third.py"),
    )
    with caplog.at_level(logging.WARNING):
        hooks = load_workspace_hooks(config)
    assert [(hook.point, hook.script) for hook in hooks] == [
        (HookPoint.TOOL_PRE, "hooks/first.py"),
        (HookPoint.TOOL_POST, "hooks/third.py"),
    ]
    assert "reason=duplicate_name" in caplog.text
