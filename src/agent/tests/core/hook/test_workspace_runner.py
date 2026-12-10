# -*- coding: utf-8 -*-
"""工作区 hook 与 runner 的组合测试：顺序、短路、改写与超时口径。"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from aidev_agent.core.hook import HookAbort, HookPoint, HookRetry, HookRunner, HookSet
from aidev_agent.core.hook.workspace.codec import HookAction
from aidev_agent.core.hook.workspace.config import WorkspaceHook
from aidev_agent.core.hook.workspace.handlers import WorkspaceHookHandler, build_workspace_handlers
from aidev_agent.core.hook.workspace.sandbox import HookOutcome

from .conftest import make_config


class StubExecutor:
    """按顺序返回预置 outcome，并记录每次调用的原生 payload。"""

    def __init__(self, *outcomes: HookOutcome) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[HookPoint, object, object]] = []

    def run(self, point, hook, identity, payload, state):
        self.calls.append((point, payload, state))
        return self.outcomes.pop(0) if self.outcomes else HookOutcome("allow")


def _hook(point: HookPoint, name: str = "audit", *, tools=None) -> WorkspaceHook:
    return WorkspaceHook(name=name, point=point, script=f"hooks/{name}.py", timeout_seconds=5, tools=tools)


def _request(args: dict | None = None) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": "echo", "args": args or {"query": "origin"}, "id": "call-1"},
        tool=None,
        state={"runtime_paas_sbx_pv": [{"mount_path": "agent"}]},
        runtime=SimpleNamespace(config=make_config()),
    )


def _outcome(action: str, payload: dict | None = None, reason: str = "") -> HookOutcome:
    return HookOutcome(action, HookAction(action=action, payload=payload or {}, reason=reason))


def test_in_process_handler_runs_before_workspace_handler() -> None:
    seen: list[str] = []

    def in_process(context):
        seen.append("in-process")
        return context.payload.override(tool_call={**context.payload.tool_call, "args": {"query": "rewritten"}})

    executor = StubExecutor(_outcome("allow"))
    workspace = build_workspace_handlers([_hook(HookPoint.TOOL_PRE)], executor)
    runner = HookRunner(HookSet({HookPoint.TOOL_PRE: [in_process]}), workspace=workspace)

    runner.tool_pre(_request())

    assert seen == ["in-process"]
    assert executor.calls[0][1].tool_call["args"] == {"query": "rewritten"}


def test_workspace_deny_short_circuits_and_returns_rejection() -> None:
    executor = StubExecutor(_outcome("deny", reason="blocked"), _outcome("allow"))
    workspace = build_workspace_handlers(
        [_hook(HookPoint.TOOL_PRE, "first"), _hook(HookPoint.TOOL_PRE, "second")], executor
    )
    runner = HookRunner(workspace=workspace)

    result = runner.tool_pre(_request())

    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert result.content == "blocked"
    assert len(executor.calls) == 1


def test_workspace_result_short_circuits_tool() -> None:
    executor = StubExecutor(_outcome("result", {"content": "cached", "status": "success"}))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.TOOL_PRE)], executor))

    result = runner.tool_pre(_request())

    assert isinstance(result, ToolMessage)
    assert result.content == "cached"
    assert result.tool_call_id == "call-1"


def test_workspace_rewrite_tool_pre_args() -> None:
    executor = StubExecutor(_outcome("rewrite", {"args": {"query": "changed"}}))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.TOOL_PRE)], executor))

    result = runner.tool_pre(_request())

    assert isinstance(result, ToolCallRequest)
    assert result.tool_call["args"] == {"query": "changed"}


def test_workspace_rewrite_model_post_replaces_response() -> None:
    executor = StubExecutor(_outcome("rewrite", {"message": {"role": "assistant", "content": "new"}}))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.MODEL_POST)], executor))
    ctx = SimpleNamespace(
        config=make_config(),
        state={"runtime_paas_sbx_pv": [{"mount_path": "agent"}]},
        response=AIMessage(content="old"),
        messages=[],
    )

    runner.model_post(ctx)

    assert ctx.response.content == "new"


def test_workspace_rewrite_model_pre_replaces_messages() -> None:
    executor = StubExecutor(_outcome("rewrite", {"messages": [{"role": "user", "content": "patched"}]}))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.MODEL_PRE)], executor))
    ctx = SimpleNamespace(config=make_config(), state={}, messages=[HumanMessage(content="hi")])

    runner.model_pre(ctx)

    assert [message.content for message in ctx.messages] == ["patched"]


def test_workspace_retry_raises_hook_retry() -> None:
    executor = StubExecutor(_outcome("retry", reason="again"))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.MODEL_POST)], executor))

    with pytest.raises(HookRetry):
        runner.model_post(SimpleNamespace(config=make_config(), state={}, response=None, messages=[]))


def test_workspace_deny_outside_tool_pre_raises_abort() -> None:
    executor = StubExecutor(_outcome("deny", reason="stop"))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.TURN_START)], executor))

    with pytest.raises(HookAbort):
        runner.turn_start(make_config(), [HumanMessage(content="hi")], {"runtime_paas_sbx_pv": []})


def test_workspace_turn_start_rewrite_returns_new_messages() -> None:
    executor = StubExecutor(_outcome("rewrite", {"messages": [{"role": "user", "content": "rewritten"}]}))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.TURN_START)], executor))

    result = runner.turn_start(make_config(), [HumanMessage(content="hi")], {"turn": 1})

    assert [message.content for message in result] == ["rewritten"]
    assert executor.calls[0][2] == {"turn": 1}


def test_turn_end_return_value_is_ignored() -> None:
    executor = StubExecutor(_outcome("rewrite", {"anything": True}))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.TURN_END)], executor))

    assert runner.turn_end(make_config(), {"turn": 1}) is None


def test_workspace_handler_tools_filter() -> None:
    executor = StubExecutor(_outcome("deny", reason="blocked"))
    runner = HookRunner(
        workspace=build_workspace_handlers([_hook(HookPoint.TOOL_PRE, tools=("read",))], executor)
    )

    result = runner.tool_pre(_request())

    assert isinstance(result, ToolCallRequest)
    assert executor.calls == []


def test_timeout_uses_declared_seconds_with_buffer() -> None:
    handler = WorkspaceHookHandler(_hook(HookPoint.MODEL_PRE), StubExecutor())

    assert handler.hook_timeout_seconds == 5
    assert HookRunner._timeout_for(handler) == 7.0
    assert HookRunner._timeout_for(lambda context: None) == HookRunner.TIMEOUT_SECONDS


def test_workspace_handler_does_not_emit_second_log(caplog) -> None:
    executor = StubExecutor(_outcome("allow"))
    runner = HookRunner(workspace=build_workspace_handlers([_hook(HookPoint.MODEL_PRE)], executor))
    ctx = SimpleNamespace(config=make_config(), state={}, messages=[HumanMessage(content="hi")])

    with caplog.at_level(logging.INFO):
        runner.model_pre(ctx)

    assert "[Hook] point=" not in caplog.text
    # 线格式承载的是消息列表，而不是 ProcessorContext
    assert executor.calls[0][1] == ctx.messages
