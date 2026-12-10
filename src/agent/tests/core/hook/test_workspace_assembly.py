# -*- coding: utf-8 -*-
"""工作区 hook 装配测试：配置为空 / 无 resolver / 装配异常时的降级与 runner 创建条件。"""

from __future__ import annotations

import json
import logging

from aidev_agent.core.graphs.react import graph as graph_module
from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.hook import HookSet

HOOKS_ENV = "BKAI_AGENT_HOOKS"
VALID_CONFIG = json.dumps(
    {"hooks": [{"name": "audit", "point": "turn_start", "script": "hooks/audit.py"}]}
)


class FakeResolver:
    def __init__(self) -> None:
        self._names = ("ptc",)

    def has_runtime(self, name: str) -> bool:
        return name in self._names

    def canonical_runtime(self, name: str) -> str:
        return "paas_sandbox_skill" if name == "ptc" else name

    def runtime_names(self):
        return self._names


def _builder(*, with_resolver: bool = True) -> ReActAgentBuilder:
    builder = ReActAgentBuilder()
    if with_resolver:
        builder.set_runtime_backend_resolver(FakeResolver())
    return builder


def test_no_config_creates_no_workspace_components(monkeypatch, caplog) -> None:
    monkeypatch.delenv(HOOKS_ENV, raising=False)
    builder = _builder()

    with caplog.at_level(logging.INFO):
        builder._prepare_workspace_hooks()

    assert builder._workspace_handlers is None
    assert builder._build_hook_runner() is None
    assert "[Hook][Workspace]" not in caplog.text


def test_config_without_resolver_creates_no_components(monkeypatch) -> None:
    monkeypatch.setenv(HOOKS_ENV, VALID_CONFIG)
    builder = _builder(with_resolver=False)

    builder._prepare_workspace_hooks()

    assert builder._workspace_handlers is None


def test_invalid_config_creates_no_components(monkeypatch) -> None:
    monkeypatch.setenv(HOOKS_ENV, "{bad json")
    builder = _builder()

    builder._prepare_workspace_hooks()

    assert builder._workspace_handlers is None


def test_assembly_exception_degrades(monkeypatch, caplog) -> None:
    monkeypatch.setenv(HOOKS_ENV, VALID_CONFIG)
    builder = _builder()
    monkeypatch.setattr(graph_module, "load_workspace_hooks", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    with caplog.at_level(logging.WARNING):
        builder._prepare_workspace_hooks()

    assert builder._workspace_handlers is None
    assert "assembly degraded" in caplog.text


def test_valid_config_builds_handlers_and_runner(monkeypatch) -> None:
    monkeypatch.setenv(HOOKS_ENV, VALID_CONFIG)
    builder = _builder()

    builder._prepare_workspace_hooks()

    assert builder._workspace_handlers
    runner = builder._build_hook_runner()
    assert runner is not None


def test_runner_is_created_when_only_workspace_hooks_exist(monkeypatch) -> None:
    monkeypatch.setenv(HOOKS_ENV, VALID_CONFIG)
    builder = _builder()
    builder.set_hook_handlers(HookSet())
    builder._prepare_workspace_hooks()

    assert builder._hook_handlers is not None
    assert builder._build_hook_runner() is not None


def test_runner_is_created_when_only_in_process_handlers_exist(monkeypatch) -> None:
    monkeypatch.delenv(HOOKS_ENV, raising=False)
    builder = _builder()
    builder.set_hook_handlers(HookSet())

    assert builder._build_hook_runner() is not None


def test_default_builder_has_no_workspace_state() -> None:
    builder = _builder()

    assert builder._workspace_handlers is None
    assert builder._workspace_executor is None
