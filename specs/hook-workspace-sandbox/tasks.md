# Agent Hook 工作区版本 任务清单

- 变更名: hook-workspace-sandbox
- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 规格: specs/hook-workspace-sandbox/spec.md
- 方案: specs/hook-workspace-sandbox/plan.md
- 执行顺序: T-1 → T-2 → T-3 → T-4 → T-5 → T-7；T-6 与 T-1～T-5 并行，T-7 需 T-5、T-6 完成

## T-1 配置解析与逐条校验

- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 文件: `src/agent/aidev_agent/core/hook/workspace/__init__.py`、`src/agent/aidev_agent/core/hook/workspace/config.py`、`src/agent/tests/core/hook/test_workspace_config.py`
- 需求: REQ-1、REQ-12
- 依赖: 无
- 验证: `cd src/agent && make test path=tests/core/hook/test_workspace_config.py`
- [x] 完成标准：`BKAI_AGENT_HOOKS` 未设置/空串/空白返回空列表且不抛异常；非法 JSON 或顶层非对象记 error 后返回空列表；单条 hook 缺字段、`point` 非法、`timeout_seconds` 越界（含 `bool`）、`script` 为绝对路径或含 `..`/NUL 时只忽略该条并记 warning；`tools` 只对 `tool_pre`/`tool_post` 生效，其余点位忽略并记 warning；同点位重名后者忽略；`name` 缺省按 `script` 派生；用例覆盖上述每条分支。

## T-2 协议编解码与 action 语义

- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 文件: `src/agent/aidev_agent/core/hook/workspace/codec.py`、`src/agent/tests/core/hook/test_workspace_codec.py`
- 需求: REQ-5、REQ-6
- 依赖: T-1
- 验证: `cd src/agent && make test path=tests/core/hook/test_workspace_codec.py`
- [x] 完成标准：6 个点位的 payload 编码与 REQ-5 表格逐字段一致；`turn_end` 编码为 `{"finished": true}`；输入 > 256 KB 判为跳过；stdout 空/多行/非法 JSON/> 64 KB 判 `invalid_output`；`result` 仅 `tool_pre`、`retry` 仅 `model_post`，非法组合与未知 `action` 判 `invalid_output`；`rewrite` 对 `tool_pre` 只改 `args` 且用 `ToolCallRequest.override`，对 `tool_post` 改 `content`/合法 `status`，对 `model_post` 重建 `AIMessage`，对 `turn_start`/`model_pre` 重建消息列表；缺字段或类型不符时保持原值并记 warning。

## T-3 沙箱执行客户端

- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 文件: `src/agent/aidev_agent/core/hook/workspace/sandbox.py`、`src/agent/aidev_agent/core/tools/runtime_tools/provider.py`、`src/agent/aidev_agent/core/tools/runtime_tools/paas_backend.py`、`src/agent/tests/core/hook/test_workspace_sandbox.py`
- 需求: REQ-2、REQ-3、REQ-8、REQ-9
- 依赖: T-1
- 验证: `cd src/agent && make test path=tests/core/hook/test_workspace_sandbox.py`
- [x] 完成标准：目标解析按 `ptc` 别名 → 任一 `paas_sandbox_*` → 跳过的顺序生效（`RuntimeBackendResolver` 新增只读 `runtime_names()`）；PV 不完整或沙箱未创建时不建沙箱并记一条 warning（`PaasSandboxBackend` 新增只读 `sandbox_id` 供判定）；命令模板对恶意 `script`（绝对路径、`..`、符号链接逃逸）返回 `script_error`，工作区缺失/为空返回 `workspace_unavailable`，两者用 90/91 区分；HTTP 超时归 `timeout`；`stdout` 超 64 KB 归 `invalid_output`；同点位累计 30 秒后跳过剩余 hook；每次执行恰好一条固定字段日志，且不含脚本内容、完整入参与消息正文；每轮「工作区不可用/无运行时」warning 去重。

## T-4 Runner 组合与 6 点位接入

- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 文件: `src/agent/aidev_agent/core/hook/runner.py`、`src/agent/aidev_agent/core/hook/protocol.py`、`src/agent/aidev_agent/core/hook/workspace/handlers.py`、`src/agent/aidev_agent/core/nodes/tool/hook_wrapper.py`、`src/agent/tests/core/hook/test_workspace_runner.py`
- 需求: REQ-4、REQ-7
- 依赖: T-2、T-3
- 验证: `cd src/agent && make test path=tests/core/hook/test_workspace_runner.py`
- [x] 完成标准：每个点位先跑进程内 handler 再跑工作区 handler，同层按配置顺序串行且后者看到前者改写结果；任一 `deny` 立即短路后续；`tool_pre` 的 `deny` 返回带 `reason` 的 `status="error"` `ToolMessage` 且工具不执行，其余点位 `deny` 抛 `HookAbort`，`model_post` 的 `retry` 抛 `HookRetry`；`result` 直接作为工具结果短路；`HookContext` 携带 state（`turn_start`/`turn_end` 由节点传入、`model_pre`/`model_post` 取 `ctx.state`、`tool_pre` 取 `request.state`）；工作区 handler 用 `hook_timeout_seconds`，进程内 handler 仍 5 秒；工作区 handler 不产生第二条日志。

## T-5 装配接入与零回归

- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 文件: `src/agent/aidev_agent/core/graphs/react/graph.py`、`src/agent/tests/core/hook/test_workspace_assembly.py`、`src/agent/tests/core/hook/test_zero_regression.py`
- 需求: REQ-1、REQ-11、REQ-12
- 依赖: T-1、T-4
- 验证: `cd src/agent && make test path=tests/core/hook`
- [x] 完成标准：`build()` 在 `_prepare_ptc()` 之后装配工作区 hook；配置为空或 resolver 缺失时不创建工作区组件；`hook_runner` 在「进程内 handler 或工作区 hook 至少一个存在」时创建；两者都无时不建 runner、不插 `turn_start`/`turn_end` 节点、state 无新键、无新增日志与沙箱调用；`hook_handlers` 为空但配置存在时工作区 hook 仍生效；装配期解析异常被捕获并降级，Agent 构建不失败；既有 `tests/core/hook` 与 `test_zero_regression.py` 全绿。

## T-6 agent 级 PV 注入与归一化

- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 文件: `src/agent/aidev_agent/core/nodes/pv.py`、`src/agent/aidev_agent/services/agent/chat.py`、`src/agent/tests/core/nodes/test_pv.py`
- 需求: REQ-10
- 依赖: 无
- 验证: `cd src/agent && make test path=tests/core/nodes/test_pv.py`
- [x] 完成标准：`mount_path="agent"` 且 `read_only=True` 的 PV 被归一化写入 `runtime_paas_sbx_pv`，缺 `read_only` 或为 `False` 时不进挂载列表并记 warning；agent PV 的 reducer 身份固定为 `("paas-sbx-pv", "agent")`，平台换卷时覆盖而非追加；`pv_node` 在入口归一化并按需用 `BKAI_AGENT_HOOK_PV_ID` 注入 `source="env"`，且所有早退路径都不丢 agent PV；`chat.py` 的初始 state 同样注入，使 `turn_start` 可见；`_build_volume_mounts` 对 agent PV 透传 `read_only=true`。

## T-7 真实只读 PV 端到端验收

- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 文件: `src/agent/tests/core/hook/test_workspace_e2e.py`、`src/agent/tests/core/hook/conftest.py`
- 需求: REQ-3、REQ-10
- 依赖: T-5、T-6
- 验证: `cd src/agent && uv run --no-sync pytest -c pyproject.toml tests/core/hook/test_workspace_e2e.py -m slow -vv`（缺 `BKPAAS_APP_ID`/`BKPAAS_APP_SECRET`/`ACCESS_TOKEN`/`SANDBOX_SNAPSHOT` 时自动 skip）
- [ ] 完成标准：用真实 PaaS 建一个只读 agent 级 PV、上传 `rewrite` 与 `deny` 两份脚本，经 `BKAI_AGENT_HOOK_PV_ID` + `BKAI_AGENT_HOOKS` 注入、以 fake 模型跑一轮，能分别观测到改写生效与拒绝生效，且没有 hook 失败导致的轮次中断；沙箱内 `$STORAGE_PATH/agent` 可见且不可写；脚本超时、非零退出、多行输出三种失败均不中断本轮。

## 验证记录

验证日期：2026-12-10；仓库：`bk-aidev-agent`；工作分支：`feat/hook_sbx`。

- T-1 通过：`cd src/agent && make test path=tests/core/hook/test_workspace_config.py` → 10 passed。
- T-2 通过：`cd src/agent && make test path=tests/core/hook/test_workspace_codec.py` → 27 passed。
- T-3 通过：`cd src/agent && make test path=tests/core/hook/test_workspace_sandbox.py` → 18 passed（含返工新增的同源与尾斜杠用例）。
- T-4 通过：`cd src/agent && make test path=tests/core/hook/test_workspace_runner.py` → 13 passed。
- T-5 通过：`cd src/agent && make test path=tests/core/hook` → 128 passed、6 deselected（slow 用例按 marker 排除）；`tests/core/graphs` 274 passed。
- T-6 通过：`cd src/agent && make test path=tests/core/nodes/test_pv.py` → 60 passed；`tests/core/tools/runtime_tools` 815 passed、23 skipped。
- T-7 未运行：环境缺少 `BKPAAS_APP_ID` / `BKPAAS_APP_SECRET` / `ACCESS_TOKEN` / `SANDBOX_SNAPSHOT`，`tests/core/hook/test_workspace_e2e.py` 按 skip 规则自动跳过（6 个用例），未观测真实只读 PV 行为。
- 既有回归：`tests/core/hook`、`tests/core/nodes`、`tests/core/tools/ptc`、`tests/services/test_chat.py`、`tests/services/agent` 全绿。
- 人工预览: 无可预览（本仓为 SDK，无部署环境可展示本轮改动）。

### 返工轮次 1（F-1）

- T-R1-1 [x] 工作区根与 PV 挂载根同源：命令改为 `ROOT="${STORAGE_PATH:-<backend.storage_path>}/agent"`，缺省值取 `PaasSandboxBackend.storage_path`（`_build_volume_mounts` 与 `_resolve_path` 共用该属性），移除 `sandbox.py` 中与挂载脱钩的 `/app/.storage` 常量；新增 `tests/core/hook/test_workspace_sandbox.py::test_non_default_storage_path_finds_and_runs_script`、`test_command_default_matches_backend_storage_path`，用本地 bash 按同一命令模板执行，`STORAGE_PATH` 为临时目录时脚本被找到并返回 `rewrite`，不再落 `exit 91` / `workspace_unavailable`。
- 验证：`make test path=tests/core/hook` → 127 passed、6 deselected；`make test path=tests/core/nodes/test_pv.py` → 60 passed；`make test path=tests/core/tools/runtime_tools` → 815 passed、23 skipped。
- 人工预览: 无可预览。

### 返工轮次 2（F-2）

- T-R2-1 [x] 工作区根尾斜杠归一化：命令改为先 `ROOT="${STORAGE_PATH:-<backend.storage_path>}"`、再 `ROOT="${ROOT%/}/agent"`，使 `STORAGE_PATH=/app/.storage/` 时 `ROOT` 与 `realpath` 归一化结果一致，不再落 `exit 90` / `script_error`；新增 `test_storage_path_with_trailing_slash_finds_script`（本地 bash 按同一命令模板执行，尾斜杠下返回 `rewrite`），两条本地 bash 用例补充 `posix` skipif（W-4）。
- 验证：`make test path=tests/core/hook` → 128 passed、6 deselected；`make test path=tests/core/nodes/test_pv.py` → 60 passed；`make test path=tests/core/tools/runtime_tools/test_paas_backend_pv.py` → 23 passed。
- 人工预览: 无可预览。
