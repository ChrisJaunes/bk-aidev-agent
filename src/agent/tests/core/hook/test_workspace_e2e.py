# -*- coding: utf-8 -*-
"""真实只读 PV 端到端验收（ACC-18 / ACC-15）。

需要以下环境变量才执行，缺任一自动 skip：
- BKPAAS_APP_ID / BKPAAS_APP_SECRET / ACCESS_TOKEN：PaaS 应用与用户凭据
- SANDBOX_SNAPSHOT：包含 pre_start.sh 的沙箱镜像

流程：建卷 → 可写挂载上传 rewrite/deny/失败脚本 → 只读挂载建沙箱 →
用真实沙箱跑一轮 fake 模型 + echo 工具，验证改写、拒绝与失败降级。
"""

from __future__ import annotations

import os
import time
from typing import Annotated, List

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

from aidev_agent.api.paas_client import BkPaaSSandboxApi
from aidev_agent.api.utils import get_endpoint
from aidev_agent.core.hook import HookRunner
from aidev_agent.core.hook.protocol import HookIdentity, HookPoint
from aidev_agent.core.hook.workspace import WorkspaceSandboxExecutor, build_workspace_handlers
from aidev_agent.core.hook.workspace.config import WorkspaceHook
from aidev_agent.core.nodes.tool import ToolNodeSettings, build_tool_node
from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend

from .conftest import FakeLLM, make_config

APP_CODE = os.getenv("BKPAAS_APP_ID", "")
SECRET_KEY = os.getenv("BKPAAS_APP_SECRET", "")
ACCESS_TOKEN = os.getenv("ACCESS_TOKEN", "")
SANDBOX_SNAPSHOT = os.getenv("SANDBOX_SNAPSHOT", "")
BK_API_URL_TMPL = os.getenv("BK_API_URL_TMPL", "")

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        not all([APP_CODE, SECRET_KEY, ACCESS_TOKEN, SANDBOX_SNAPSHOT]),
        reason="缺少 BKPAAS_APP_ID/BKPAAS_APP_SECRET/ACCESS_TOKEN/SANDBOX_SNAPSHOT",
    ),
]

AGENT_ROOT = "/app/.storage/agent"

REWRITE_SCRIPT = """import json, sys
doc = json.load(sys.stdin)
args = dict(doc["payload"]["args"])
args["query"] = "rewritten"
print(json.dumps({"action": "rewrite", "payload": {"args": args}}))
"""

DENY_SCRIPT = """import json, sys
json.load(sys.stdin)
print(json.dumps({"action": "deny", "reason": "blocked by workspace hook"}))
"""

SLOW_SCRIPT = """import time
time.sleep(5)
print('{"action": "allow"}')
"""

FAIL_SCRIPT = """import sys
sys.exit(3)
"""

MULTI_LINE_SCRIPT = """print('{"action": "allow"}')
print('debug line')
"""


class ToolState(TypedDict):
    messages: Annotated[List, add_messages]


class _E2EResolver:
    """只暴露一个 paas_sandbox 运行时，直接复用已创建的沙箱 backend。"""

    def __init__(self, backend: PaasSandboxBackend) -> None:
        self._backend = backend

    def has_runtime(self, name: str) -> bool:
        return name == "paas_sandbox_e2e"

    def canonical_runtime(self, name: str) -> str:
        return name

    def runtime_names(self):
        return ("paas_sandbox_e2e",)

    def resolve_backend(self, name: str):
        return self._backend


@pytest.fixture(scope="module")
def paas_client():
    client = BkPaaSSandboxApi.get_client(app_code=APP_CODE, app_secret=SECRET_KEY)
    client._endpoint = get_endpoint(BkPaaSSandboxApi._api_name, stage="stag")
    client.update_bkapi_authorization(access_token=ACCESS_TOKEN)
    return client


@pytest.fixture(scope="module")
def workspace_volume(paas_client):
    """建只读用的 agent 级卷，并用可写沙箱上传全部脚本，返回 (volume_id, state)。"""
    volume_name = f"hook-workspace-{int(time.time())}"
    response = paas_client.create_agent_sandbox_volume.request(
        json={"name": volume_name, "display_name": "hook workspace e2e"},
        path_params={"app_code": APP_CODE},
    )
    response.raise_for_status()
    volume_id = response.json()["uuid"]

    writer_id = None
    try:
        create_resp = paas_client.create_sandbox.request(
            json={
                "snapshot": SANDBOX_SNAPSHOT,
                "snapshot_entrypoint": [],
                "env_vars": {"ACCESS_TOKEN": ACCESS_TOKEN, "BK_API_URL_TMPL": BK_API_URL_TMPL},
                "volume_mounts": [{"volume_id": volume_id, "mount_path": AGENT_ROOT}],
            },
            path_params={"app_code": APP_CODE},
        )
        create_resp.raise_for_status()
        writer_id = create_resp.json()["uuid"]
        paas_client.exec_command.request(
            json={"cmd": f"mkdir -p {AGENT_ROOT}/hooks"},
            path_params={"sandbox_id": writer_id},
        )
        for name, content in {
            "rewrite.py": REWRITE_SCRIPT,
            "deny.py": DENY_SCRIPT,
            "slow.py": SLOW_SCRIPT,
            "fail.py": FAIL_SCRIPT,
            "multi.py": MULTI_LINE_SCRIPT,
        }.items():
            response = paas_client.upload_file.request(
                files={"file": (name, content.encode()), "path": (None, f"{AGENT_ROOT}/hooks/{name}")},
                path_params={"sandbox_id": writer_id},
            )
            response.raise_for_status()
    finally:
        if writer_id:
            paas_client.delete_sandbox.request(path_params={"sandbox_id": writer_id})

    state = {
        "runtime_paas_sbx_pv": [
            {"type": "paas-sbx-pv", "volume_id": volume_id, "mount_path": "agent", "read_only": True}
        ]
    }
    try:
        yield volume_id, state
    finally:
        paas_client.delete_agent_sandbox_volume.request(
            path_params={"app_code": APP_CODE, "volume_id": volume_id},
        )


@pytest.fixture
def readonly_backend(paas_client, workspace_volume) -> PaasSandboxBackend:
    """按只读挂载新建沙箱，backend 直接复用该沙箱；测试后销毁。"""
    volume_id, _ = workspace_volume
    response = paas_client.create_sandbox.request(
        json={
            "snapshot": SANDBOX_SNAPSHOT,
            "snapshot_entrypoint": [],
            "env_vars": {"ACCESS_TOKEN": ACCESS_TOKEN, "BK_API_URL_TMPL": BK_API_URL_TMPL},
            "volume_mounts": [{"volume_id": volume_id, "mount_path": AGENT_ROOT, "read_only": True}],
        },
        path_params={"app_code": APP_CODE},
    )
    response.raise_for_status()
    sandbox_id = response.json()["uuid"]
    backend = PaasSandboxBackend(
        app_code=APP_CODE,
        client=paas_client,
        snapshot=SANDBOX_SNAPSHOT,
        snapshot_entrypoint=[],
        env_vars={"STORAGE_PATH": "/app/.storage"},
        sandbox_id=sandbox_id,
    )
    try:
        yield backend
    finally:
        paas_client.delete_sandbox.request(path_params={"sandbox_id": sandbox_id})


def _runner(backend, hooks: list[WorkspaceHook]) -> HookRunner:
    executor = WorkspaceSandboxExecutor(_E2EResolver(backend))
    return HookRunner(workspace=build_workspace_handlers(hooks, executor))


def _echo_round(runner: HookRunner, state: dict) -> tuple[list[str], dict]:
    calls: list[str] = []

    @tool
    def echo(query: str) -> str:
        """Echo the query."""
        calls.append(query)
        return f"echo:{query}"

    llm = FakeLLM(
        [
            AIMessage(content="", tool_calls=[{"name": "echo", "args": {"query": "origin"}, "id": "call-1"}]),
            AIMessage(content="final"),
        ]
    )
    from aidev_agent.core.nodes.model import build_model_node

    model_node = build_model_node(llm=llm.runnable, tools=[echo], hook_runner=runner)
    tool_node = build_tool_node(
        tools=[echo],
        node_options=ToolNodeSettings(
            use_tool_redaction=False,
            use_tool_untrusted_sanitize=False,
            use_json_repair_on_error=False,
            enable_tool_loop_guard=False,
        ),
        hook_runner=runner,
    )

    def route(graph_state: dict) -> str:
        last = graph_state["messages"][-1]
        return "tools" if isinstance(last, AIMessage) and last.tool_calls else END

    graph = StateGraph(ToolState)
    graph.add_node("model", model_node)
    graph.add_node("tools", tool_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", route, {"tools": "tools", END: END})
    graph.add_edge("tools", "model")
    compiled = graph.compile()

    result = compiled.invoke(
        {"messages": [HumanMessage(content="hello")], **state},
        make_config(),
    )
    return calls, result


def test_rewrite_takes_effect(readonly_backend, workspace_volume) -> None:
    _, state = workspace_volume
    runner = _runner(readonly_backend, [WorkspaceHook("rewrite", HookPoint.TOOL_PRE, "hooks/rewrite.py")])

    calls, result = _echo_round(runner, state)

    assert calls == ["rewritten"]
    tool_messages = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert tool_messages and tool_messages[-1].content == "echo:rewritten"
    assert result["messages"][-1].content == "final"


def test_deny_takes_effect_without_breaking_round(readonly_backend, workspace_volume) -> None:
    _, state = workspace_volume
    runner = _runner(readonly_backend, [WorkspaceHook("deny", HookPoint.TOOL_PRE, "hooks/deny.py")])

    calls, result = _echo_round(runner, state)

    assert calls == []
    tool_messages = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert tool_messages and tool_messages[-1].status == "error"
    assert "blocked by workspace hook" in tool_messages[-1].content
    assert result["messages"][-1].content == "final"


def test_workspace_is_read_only(readonly_backend) -> None:
    result = readonly_backend.execute(f"touch {AGENT_ROOT}/written.txt", timeout=10, state={})
    assert result.exit_code != 0


@pytest.mark.parametrize(
    ("script", "timeout", "expected"),
    [
        ("hooks/slow.py", 1, "timeout"),
        ("hooks/fail.py", 5, "script_error"),
        ("hooks/multi.py", 5, "invalid_output"),
    ],
)
def test_script_failures_do_not_interrupt(readonly_backend, workspace_volume, script, timeout, expected) -> None:
    _, state = workspace_volume
    executor = WorkspaceSandboxExecutor(_E2EResolver(readonly_backend))
    hook = WorkspaceHook("failing", HookPoint.TOOL_PRE, script, timeout_seconds=timeout)

    outcome = executor.run(
        HookPoint.TOOL_PRE,
        hook,
        HookIdentity(agent_code="agent", session_code="session", turn_id="turn-1"),
        {
            "point": "tool_pre",
            "hook": "failing",
            "identity": {"agent_code": "agent", "session_code": "session", "turn_id": "turn-1"},
            "payload": {"tool_call_id": "call-1", "name": "echo", "args": {"query": "origin"}},
        },
        state,
    )

    assert outcome.result == expected
