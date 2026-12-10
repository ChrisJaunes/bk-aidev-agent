# 代码评审

## 最新结论
- 结论: 需要返工
- 评审版本: 5d55f01fa1e3bddd3453802fb4a1af8e7fb52b6b

### 阻塞项

**F-1 工作区根目录硬编码 `/app/.storage`，与 PV 实际挂载根不同源，非默认配置下全部 hook 静默失效**

- 证据：
  - `core/hook/workspace/sandbox.py:75` 固定 `_DEFAULT_STORAGE_PATH = "/app/.storage"`，`_build_command`（`sandbox.py:262-265`）据此拼 `ROOT=<常量>/agent`；`graph.py:1235` 构造 `WorkspaceSandboxExecutor(resolver)` 时未传入任何 storage 路径，也没有读取沙箱环境变量。
  - 同一份卷的挂载根由 `core/tools/runtime_tools/paas_backend.py:603` 决定：`self._env_vars.get("STORAGE_PATH", "/app/storage")`。两处取值的来源不同，默认值也不同（`/app/storage` 对 `/app/.storage`）。
  - 仓库自身规则 `core/graphs/react/skill_middleware.py:152` 明确写着「STORAGE_PATH 已经写入系统环境变量，不允许去推测 STORAGE_PATH 的值」；`docs/paas_sandbox_readonly_mount.md:291` 的示例即为 `STORAGE_PATH=/app/storage`，`:413` 才是 `/app/.storage/`。
  - 已审批方案 `plan.md:114` 的命令模板为 `ROOT="${STORAGE_PATH:-/app/.storage}/agent"`；实现的「两处必要修正」说明中也未记录这处改动。
- 影响：只要沙箱内 `STORAGE_PATH` 不是 `/app/.storage`（包括不注入该变量时后端默认的 `/app/storage`），agent PV 会挂到 `<STORAGE_PATH>/agent`，而命令仍去 `/app/.storage/agent` 找脚本，命中 `exit 91` → 归为 `workspace_unavailable`，按 REQ-8 fail-open 全部跳过。结果是 `BKAI_AGENT_HOOKS` 看起来已启用、实际 6 个点位一次也不执行，REQ-1/2/4/5/6/7 的能力在该配置下无法被观测，且没有任何错误提示。本仓 `tests/core/hook` 全部用 FakeBackend（只断言命令字符串），本地也没有覆盖该分支的用例，因此「全绿」不构成反证。
- 修复后可判定标准：
  1. 沙箱内命令的工作区根与 agent PV 的挂载根同源，即由沙箱环境 `$STORAGE_PATH` 解析（缺省值与 `paas_backend._build_volume_mounts` 一致），不再使用与挂载脱钩的常量；
  2. 新增一条不依赖真实 PaaS 的用例：当 `STORAGE_PATH` 为非默认值（如 `/app/storage` 或任意临时目录），且 agent PV 挂在该值下的 `agent` 目录时，合法脚本能被找到并执行（不出现 `exit 91` / `workspace_unavailable`，`action` 生效）；
  3. 原有用例与 `tests/core/hook` 回归保持全绿。

### 改进建议
- W-1 `sandbox.py:117-127` 的 `run()` 对每次调用无条件写一条结构化日志。当运行时或工作区不可用、整点位跳过时，每个 hook 仍各写一条，与 REQ-3「全部工作区 hook 跳过，每轮最多记一条 warning，不逐 hook 刷日志」的口径有偏差；建议跳过路径只保留 `_warn_once` 的 warning，不再逐 hook 输出结构化日志。
- W-2 T-7 真实只读 PV 端到端验收（ACC-15 / ACC-18）仍未执行，`tasks.md` 也未勾选，本轮只能确认命令模板在本地 bash 下的行为（合法脚本 exit 0、越界/绝对路径/符号链接逃逸 exit 90、空目录 exit 91）。建议在具备 `BKPAAS_APP_ID` / `BKPAAS_APP_SECRET` / `ACCESS_TOKEN` / `SANDBOX_SNAPSHOT` 的环境补跑 `test_workspace_e2e.py -m slow`，并把结果回填 `tasks.md`。
- W-3 `turn_end` 返回 `deny` 时 `handlers.py:105-110` 抛 `HookAbort`，与 REQ-6「全部点位可 deny」一致，但与 ACC-11「`turn_end` 返回值一律忽略、不影响本轮结束结果」和方案 §8「`turn_end` 只执行、只记日志」存在口径冲突；建议在规格里明确 `turn_end` 的 `deny` 语义（忽略或终止），避免后续实现漂移。

<details>
<summary>自动校验信息</summary>

```spec_verdict
{
  "verdict": "REWORK",
  "change_name": "hook-workspace-sandbox",
  "iteration": 1,
  "reviewed_sha": "5d55f01fa1e3bddd3453802fb4a1af8e7fb52b6b",
  "blocking": [
    {
      "id": "F-1",
      "severity": "correctness",
      "requirement_ids": ["REQ-2", "REQ-3"],
      "evidence": "core/hook/workspace/sandbox.py:75 固定 /app/.storage 并在 :262-265 拼 ROOT；graph.py:1235 未传 storage_path；core/tools/runtime_tools/paas_backend.py:603 挂载根取 _env_vars['STORAGE_PATH']（默认 /app/storage）；docs/paas_sandbox_readonly_mount.md:291 示例为 /app/storage；skill_middleware.py:152 禁止推测 STORAGE_PATH；plan.md:114 冻结模板为 ${STORAGE_PATH:-/app/.storage}。两者不同源时命令 exit 91 → workspace_unavailable → 全部 hook 静默跳过。",
      "acceptance": "命令中的工作区根由沙箱环境 $STORAGE_PATH 解析且与 paas_backend 挂载根同源；新增不依赖 PaaS 的用例：STORAGE_PATH 为非默认值时合法脚本仍被执行（不落 workspace_unavailable，action 生效）；tests/core/hook 回归全绿。"
    }
  ],
  "warnings": [
    {
      "id": "W-1",
      "evidence": "sandbox.py:117-127 每次 run 无条件写结构化日志，运行时/工作区不可用时逐 hook 各一条，与 REQ-3 每轮最多一条 warning 的口径有偏差",
      "suggestion": "跳过路径只保留 _warn_once，不逐 hook 输出结构化日志"
    },
    {
      "id": "W-2",
      "evidence": "tasks.md T-7 未勾选；test_workspace_e2e.py 因缺 BKPAAS_APP_ID/BKPAAS_APP_SECRET/ACCESS_TOKEN/SANDBOX_SNAPSHOT 整文件 skip，ACC-15/ACC-18 无真实环境证据",
      "suggestion": "在具备 PaaS 凭据与沙箱镜像的环境补跑 -m slow 并回填验证记录"
    },
    {
      "id": "W-3",
      "evidence": "handlers.py:105-110 对 turn_end 的 deny 抛 HookAbort，与 ACC-11 及 plan §8 的 turn_end 口径冲突",
      "suggestion": "在规格中明确 turn_end 的 deny 语义后再统一实现"
    }
  ]
}
```

</details>

## 第 1 轮

- 评审范围：`feat/hook_sbx` 相对任务基线 `9055666a` 的累计改动（24 个文件，+3065/-57），含 `specs/hook-workspace-sandbox/{spec,plan,tasks}.md` 与 `core/hook/workspace/` 新模块、`runner.py`/`protocol.py`/`graph.py`/`pv.py`/`paas_backend.py`/`provider.py`/`chat.py`/`hook_wrapper.py` 改造及 6 个新增测试文件。
- 规则核对：`spec.md` 与需求澄清交付一致，`plan.md` 与方案交付一致，实现提交未改动 `spec.md` / `plan.md`（`git diff 185935d9..HEAD`、`7d07c802..HEAD` 均为空），`tasks.md` 仅更新勾选与验证记录。工作分支远端存在且 SHA 与交付一致（`5d55f01f`）。
- 需求核对：REQ-1 配置解析（非法 JSON 记 error 返回空、单条忽略、`tools` 点位约束、重名后者忽略、超时 1–30 且排除 `bool`）、REQ-5/6 编解码与 `allow|deny|rewrite|result|retry` 语义、REQ-7「进程内 → 工作区」顺序与 `deny` 短路、REQ-8 全点位 fail-open 与 30 秒点位预算、REQ-9 固定字段日志且不含正文、REQ-10 agent PV 归一化与 `read_only` 显式拒绝、REQ-11/12 未配置时不建 runner 与装配期降级，均能在代码中逐条对上，未发现除 F-1 外的正确性、安全或数据问题。
- 独立取证：工作分支 `git ls-remote` 为 `5d55f01f`；本地按 `sandbox.py` 的命令模板原样执行 6 组场景——合法脚本 exit 0 并收到 stdin JSON，`..`/绝对路径/符号链接逃逸/不存在文件 exit 90，空目录与目录缺失 exit 91，含空格与分号的文件名未被 shell 拆分。该结果证明模板的路径校验与 base64 管道本身可用，但不覆盖 F-1 的路径来源问题。
- T-7 未运行：环境缺 PaaS 凭据，`test_workspace_e2e.py` 整文件 skip，ACC-15/ACC-18 无真实环境证据（见 W-2）。实现自述的 T-1～T-6 与回归通过记录未被本轮推翻，按评审约定未重跑。
- 结论：F-1 属非默认配置下整条能力的静默失效，构成返工项；其余为改进建议。整体判定 `REWORK`。
