# -*- coding: utf-8 -*-
"""工作区 hook 沙箱客户端测试：目标解析、PV 完整性、命令模板与失败分类。"""

from __future__ import annotations

import json
import logging

from langchain_core.messages import HumanMessage

from aidev_agent.core.hook.protocol import HookIdentity, HookPoint
from aidev_agent.core.hook.workspace.config import WorkspaceHook
from aidev_agent.core.hook.workspace.sandbox import (
    RESULT_ALLOW,
    RESULT_INVALID_OUTPUT,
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
    def __init__(self, *, result=None, error=None, sandbox_id="sbx-1") -> None:
        self.result = result or ExecuteResult(output="", exit_code=0, stdout='{"action":"allow"}')
        self.error = error
        self.sandbox_id = sandbox_id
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
    command = executor._build_command("hooks/audit.py", '{"a":1}')

    assert "ROOT=/app/.storage/agent" in command
    assert "SCRIPT=hooks/audit.py" in command
    assert "realpath -e" in command
    assert "base64 -d | python3 \"$REAL\"" in command
    assert "printf %s" in command


def test_command_template_neutralises_shell_metacharacters() -> None:
    executor = _executor({"paas_sandbox_a": FakeBackend()})
    command = executor._build_command("evil;rm -rf /", "{}")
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
