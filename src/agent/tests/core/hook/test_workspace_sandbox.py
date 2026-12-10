# -*- coding: utf-8 -*-
"""工作区 hook 沙箱客户端测试：目标解析、PV 完整性、命令模板与失败分类。"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from aidev_agent.core.hook.protocol import HookIdentity, HookPoint
from aidev_agent.core.hook.workspace.config import WorkspaceHook
from aidev_agent.core.hook.workspace.sandbox import (
    RESULT_ALLOW,
    RESULT_INVALID_OUTPUT,
    RESULT_REWRITE,
    RESULT_SCRIPT_ERROR,
    RESULT_TIMEOUT,
    RESULT_WORKSPACE_UNAVAILABLE,
    WorkspaceSandboxExecutor,
)
from aidev_agent.core.tools.runtime_tools.types import ExecuteResult

IDENTITY = HookIdentity(agent_code="agent", session_code="session", turn_id="turn-1")
AGENT_PV = {"type": "paas-sbx-pv", "volume_id": "vol-agent", "mount_path": "agent", "read_only": True}
SESSION_PV = {"type": "paas-sbx-pv", "volume_id": "vol-session", "mount_path": "session"}
STATE = {"runtime_paas_sbx_pv": [SESSION_PV, AGENT_PV]}
MESSAGES = [HumanMessage(content="hello")]


def _hook(point: HookPoint = HookPoint.TURN_START, **overrides) -> WorkspaceHook:
    payload = {"name": "audit", "point": point, "script": "hooks/audit.py"}
    payload.update(overrides)
    return WorkspaceHook(**payload)


class FakeBackend:
    def __init__(self, *, result=None, error=None, sandbox_id="sbx-1", storage_path="/app/storage") -> None:
        self.result = result or ExecuteResult(output="", exit_code=0, stdout='{"action":"allow"}')
        self.error = error
        self.sandbox_id = sandbox_id
        self.storage_path = storage_path
        self.calls: list[str] = []

    def execute(self, command, timeout=120, max_output_size=100000, *, config=None, state=None):
        self.calls.append(command)
        if self.error is not None:
            raise self.error
        return self.result


class FakeResolver:
    def __init__(self, backends: dict[str, FakeBackend], aliases: dict[str, str] | None = None) -> None:
        self._backends = backends
        self._aliases = aliases or {}

    def has_runtime(self, name: str) -> bool:
        return name in self._backends or name in self._aliases

    def canonical_runtime(self, name: str) -> str:
        return self._aliases.get(name, name)

    def runtime_names(self):
        return tuple(sorted({*self._backends, *self._aliases}))

    def resolve_backend(self, name: str):
        return self._backends[self.canonical_runtime(name)]


def _executor(backends: dict[str, FakeBackend], aliases: dict[str, str] | None = None) -> WorkspaceSandboxExecutor:
    return WorkspaceSandboxExecutor(FakeResolver(backends, aliases))


def test_command_template_quotes_script_and_pipes_base64(caplog) -> None:
    executor = _executor({"paas_sandbox_a": FakeBackend()})
    command = executor._build_command("hooks/audit.py", '{"a":1}', "/app/storage")

    assert 'ROOT="${STORAGE_PATH:-/app/storage}"' in command
    assert 'ROOT="${ROOT%/}/agent"' in command
    assert "SCRIPT=hooks/audit.py" in command
    assert "realpath -e" in command
    assert "base64 -d | python3 \"$REAL\"" in command
    assert "printf %s" in command


def test_command_template_neutralises_shell_metacharacters() -> None:
    executor = _executor({"paas_sandbox_a": FakeBackend()})
    command = executor._build_command("evil;rm -rf /", "{}", "/app/storage")
    assert "SCRIPT='evil;rm -rf /'" in command


def test_prefers_ptc_alias() -> None:
    backend = FakeBackend()
    executor = _executor({"paas_sandbox_skill": backend}, {"ptc": "paas_sandbox_skill"})

    outcome = executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE)

    assert outcome.result == RESULT_ALLOW
    assert len(backend.calls) == 1
    assert executor._target == "ptc"


def test_falls_back_to_any_paas_sandbox_runtime() -> None:
    backend = FakeBackend()
    executor = _executor({"local": FakeBackend(), "paas_sandbox_skill": backend})

    assert executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE).result == RESULT_ALLOW
    assert len(backend.calls) == 1


def test_no_paas_runtime_skips_once_per_turn(caplog) -> None:
    executor = _executor({"local": FakeBackend()})
    with caplog.at_level(logging.WARNING):
        first = executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE)
        second = executor.run(
            HookPoint.TURN_START,
            _hook(name="second", script="hooks/second.py"),
            IDENTITY,
            MESSAGES,
            STATE,
        )

    assert first.result == RESULT_WORKSPACE_UNAVAILABLE
    assert second.result == RESULT_WORKSPACE_UNAVAILABLE
    assert caplog.text.count("reason=runtime") == 1


def test_missing_agent_pv_skips_without_executing() -> None:
    backend = FakeBackend()
    executor = _executor({"paas_sandbox_a": backend})

    outcome = executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, {"runtime_paas_sbx_pv": [SESSION_PV]})

    assert outcome.result == RESULT_WORKSPACE_UNAVAILABLE
    assert backend.calls == []


def test_missing_session_pv_blocks_new_sandbox() -> None:
    backend = FakeBackend(sandbox_id=None)
    executor = _executor({"paas_sandbox_a": backend})

    outcome = executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, {"runtime_paas_sbx_pv": [AGENT_PV]})

    assert outcome.result == RESULT_WORKSPACE_UNAVAILABLE
    assert backend.calls == []


def test_existing_sandbox_reuses_with_only_agent_pv() -> None:
    backend = FakeBackend()
    executor = _executor({"paas_sandbox_a": backend})

    outcome = executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, {"runtime_paas_sbx_pv": [AGENT_PV]})

    assert outcome.result == RESULT_ALLOW
    assert len(backend.calls) == 1


def test_exit_codes_and_failures_are_classified() -> None:
    cases = [
        (ExecuteResult(output="", exit_code=90, stdout=""), RESULT_SCRIPT_ERROR),
        (ExecuteResult(output="", exit_code=91, stdout=""), RESULT_WORKSPACE_UNAVAILABLE),
        (ExecuteResult(output="", exit_code=2, stdout=""), RESULT_SCRIPT_ERROR),
        (ExecuteResult(output="", exit_code=None, stdout=""), RESULT_SCRIPT_ERROR),
        (ExecuteResult(output="", exit_code=0, stdout='{"action":"allow"}'), RESULT_ALLOW),
    ]
    for result, expected in cases:
        executor = _executor({"paas_sandbox_a": FakeBackend(result=result)})
        assert executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE).result == expected


def test_exception_maps_to_timeout() -> None:
    executor = _executor({"paas_sandbox_a": FakeBackend(error=TimeoutError("http timeout"))})
    assert executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE).result == RESULT_TIMEOUT


def test_invalid_stdout_maps_to_invalid_output() -> None:
    for stdout in ("", "not json", '{"action":"unknown"}', '{"action":"allow"}\n{"action":"allow"}'):
        backend = FakeBackend(result=ExecuteResult(output="", exit_code=0, stdout=stdout))
        executor = _executor({"paas_sandbox_a": backend})
        assert executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE).result == RESULT_INVALID_OUTPUT


def test_oversized_stdout_maps_to_invalid_output() -> None:
    stdout = json.dumps({"action": "allow", "payload": {"x": "a" * 70000}})
    executor = _executor({"paas_sandbox_a": FakeBackend(result=ExecuteResult(output="", exit_code=0, stdout=stdout))})
    assert executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE).result == RESULT_INVALID_OUTPUT


def test_oversized_input_skips_execution() -> None:
    backend = FakeBackend()
    executor = _executor({"paas_sandbox_a": backend})
    messages = [HumanMessage(content="a" * (300 * 1024))]

    outcome = executor.run(HookPoint.TURN_START, _hook(), IDENTITY, messages, STATE)

    assert outcome.result == RESULT_INVALID_OUTPUT
    assert backend.calls == []


def test_point_budget_skips_remaining_hooks() -> None:
    backend = FakeBackend()
    executor = _executor({"paas_sandbox_a": backend})
    executor._budget[("turn-1", "turn_start")] = 30.0

    outcome = executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE)

    assert outcome.result == RESULT_TIMEOUT
    assert backend.calls == []


def test_one_structured_log_per_execution_without_payload(caplog) -> None:
    executor = _executor({"paas_sandbox_a": FakeBackend()})
    with caplog.at_level(logging.INFO):
        executor.run(HookPoint.TURN_START, _hook(), IDENTITY, MESSAGES, STATE)

    records = [record for record in caplog.records if "[Hook][Workspace]" in record.getMessage()]
    assert len(records) == 1
    text = records[0].getMessage()
    assert "point=turn_start" in text
    assert "hook=audit" in text
    assert "agent=agent" in text
    assert "session=session" in text
    assert "turn=turn-1" in text
    assert "duration_ms=" in text
    assert "result=allow" in text
    assert "hello" not in text


# ---------------------------------------------------------------------------
# 工作区根与 PV 挂载根同源（不依赖真实 PaaS，用本地 bash 执行同一命令模板）
# ---------------------------------------------------------------------------

LOCAL_REWRITE_SCRIPT = """import json, sys
doc = json.load(sys.stdin)
args = dict(doc["payload"]["args"])
args["query"] = "from-storage"
print(json.dumps({"action": "rewrite", "payload": {"args": args}}))
"""


class LocalBashBackend:
    """在本机 bash 中执行同一条命令，模拟沙箱内环境（STORAGE_PATH 由进程环境提供）。"""

    sandbox_id = "local-sandbox"

    def __init__(self, storage_path: str) -> None:
        self.storage_path = storage_path

    def execute(self, command, timeout=120, max_output_size=100000, *, config=None, state=None):
        env = {**os.environ, "STORAGE_PATH": self.storage_path}
        completed = subprocess.run(
            ["bash", "-c", command],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return ExecuteResult(
            output=(completed.stdout or "") + (completed.stderr or ""),
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )


def _tool_pre_request() -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": "echo", "args": {"query": "origin"}, "id": "call-1"},
        tool=None,
        state=STATE,
        runtime=SimpleNamespace(config={}),
    )


@pytest.mark.skipif(os.name != "posix", reason="本地 bash/realpath 校验仅对 POSIX 有效")
def test_non_default_storage_path_finds_and_runs_script(tmp_path) -> None:
    """STORAGE_PATH 非默认值时，工作区根随挂载根解析，合法脚本被执行且 action 生效。"""
    storage = tmp_path / "custom_storage"
    hooks_dir = storage / "agent" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "rewrite.py").write_text(LOCAL_REWRITE_SCRIPT)

    executor = _executor({"paas_sandbox_a": LocalBashBackend(str(storage))})
    hook = _hook(HookPoint.TOOL_PRE, script="hooks/rewrite.py")

    outcome = executor.run(HookPoint.TOOL_PRE, hook, IDENTITY, _tool_pre_request(), STATE)

    assert outcome.result == RESULT_REWRITE
    assert outcome.action.payload["args"] == {"query": "from-storage"}


@pytest.mark.skipif(os.name != "posix", reason="本地 bash/realpath 校验仅对 POSIX 有效")
def test_command_default_matches_backend_storage_path(tmp_path) -> None:
    """命令缺省值与 backend.storage_path（PV 挂载根来源）完全一致。"""
    storage = str(tmp_path / "another-storage")
    backend = LocalBashBackend(storage)
    executor = _executor({"paas_sandbox_a": backend})

    command = executor._build_command("hooks/audit.py", "{}", executor._storage_path_for(backend))

    assert f'ROOT="${{STORAGE_PATH:-{storage}}}"' in command
    assert 'ROOT="${ROOT%/}/agent"' in command


@pytest.mark.skipif(os.name != "posix", reason="本地 bash/realpath 校验仅对 POSIX 有效")
def test_storage_path_with_trailing_slash_finds_script(tmp_path) -> None:
    """STORAGE_PATH 带尾斜杠时 ROOT 归一化，脚本仍被执行，不出现 exit 90 / script_error。"""
    storage = tmp_path / "trailing_storage"
    hooks_dir = storage / "agent" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "rewrite.py").write_text(LOCAL_REWRITE_SCRIPT)

    executor = _executor({"paas_sandbox_a": LocalBashBackend(str(storage) + "/")})
    hook = _hook(HookPoint.TOOL_PRE, script="hooks/rewrite.py")

    outcome = executor.run(HookPoint.TOOL_PRE, hook, IDENTITY, _tool_pre_request(), STATE)

    assert outcome.result == RESULT_REWRITE
    assert outcome.action.payload["args"] == {"query": "from-storage"}
