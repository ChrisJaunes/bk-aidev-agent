# 代码评审

## 最新结论
- 结论: 需要返工
- 评审版本: e6a956b106fb096882ce9dffa403b93ee0de8817

### 阻塞项

**F-2 命令对 `$STORAGE_PATH` 未做归一化：带尾斜杠时 `case "$REAL" in "$ROOT"/*)` 必然失配，全部 hook 归为 `script_error` 静默跳过**

- 证据：
  - `core/hook/workspace/sandbox.py:270` 生成 `ROOT="${STORAGE_PATH:-<backend.storage_path>}/agent"`，后续为 `case "$REAL" in "$ROOT"/*) ;; *) exit 90 ;; esac`。`ROOT` 直接取沙箱环境变量原值，未去尾斜杠；`REAL` 则由 `realpath -e` 归一化。`STORAGE_PATH=/app/.storage/` 时 `ROOT=/app/.storage//agent`、`REAL=/app/.storage/agent/hooks/x.py`，shell 模式匹配不做路径归一化，失配 → `exit 90`。
  - 带尾斜杠的取值在仓库文档里就是常态：`docs/paas_sandbox_readonly_mount.md:413`、`docs/scripts/paas_sandbox_readonly_live.py:88` 的示例均为 `"STORAGE_PATH": "/app/.storage/"`；`PaasSandboxBackend.storage_path`（`paas_backend.py:359-361`）自身 `rstrip("/")`，说明该情况本应被处理，但 shell 侧没有对应处理。
  - 本地按 `sandbox.py` 生成的命令原样执行同一份脚本：`STORAGE_PATH=<ws>` → 输出 `{"action":"allow"}`、exit 0；`STORAGE_PATH=<ws>/` → exit 90；不设置该变量（走缺省值）→ exit 0。
- 影响：`exit 90` 被映射为 `script_error`（`sandbox.py:186-192`），按 REQ-8 fail-open 跳过该 hook。在文档给出的 `STORAGE_PATH=/app/.storage/` 配置下 6 个点位一次也不执行，只在日志留下「script path rejected」，与 F-1 属同类静默整体失效，且该问题由本轮 F-1 修复引入（上一版为常量 `/app/.storage/agent`，无此失配）。
- 修复后可判定标准：
  1. 命令内拼接 `/agent` 前对工作区根做归一化（如先 `ROOT="${STORAGE_PATH:-<backend.storage_path>}"`、再 `ROOT="${ROOT%/}/agent"`），使 `STORAGE_PATH` 带或不带尾斜杠时 `ROOT` 都等于挂载根；
  2. 新增不依赖 PaaS 的用例：`STORAGE_PATH=<dir>/`（带尾斜杠）时合法脚本仍被执行、`action` 生效，不得出现 `exit 90` / `script_error`；
  3. `tests/core/hook` 全量回归保持全绿。

### 改进建议
- W-1 `sandbox.py:117-126` 的 `run()` 对每次调用无条件写一条结构化日志。运行时或工作区不可用、整点位跳过时每个 hook 仍各写一条，与 REQ-3「全部工作区 hook 跳过，每轮最多记一条 warning，不逐 hook 刷日志」的口径有偏差；建议跳过路径只保留 `_warn_once`。
- W-2 T-7 真实只读 PV 端到端验收（ACC-15 / ACC-18）仍未执行，`tasks.md` 也未勾选；建议在具备 `BKPAAS_APP_ID` / `BKPAAS_APP_SECRET` / `ACCESS_TOKEN` / `SANDBOX_SNAPSHOT` 的环境补跑 `test_workspace_e2e.py -m slow` 并回填记录。本轮 F-2 正是只有真实链路或等价 shell 级用例才能暴露的问题。
- W-3 `turn_end` 返回 `deny` 时 `handlers.py:105-110` 抛 `HookAbort`，与 REQ-6 一致，但与 ACC-11「`turn_end` 返回值一律忽略」及方案 §8 冲突；建议在规格中明确该点位语义。
- W-4 本轮新增两条用例在 Windows 上失败（`_storage_path_for` 的 `_SAFE_STORAGE_PATH` 只收 POSIX 绝对路径，`tmp_path` 为 `C:\...` 时返回空）。该用例依赖 `bash`/`realpath`，只对 POSIX 有意义，不构成产品缺陷；建议加 `pytest.mark.skipif(os.name != "posix")` 或归一化路径，避免非 Linux 主机无法跑绿。

<details>
<summary>自动校验信息</summary>

```spec_verdict
{
  "verdict": "REWORK",
  "change_name": "hook-workspace-sandbox",
  "iteration": 2,
  "reviewed_sha": "e6a956b106fb096882ce9dffa403b93ee0de8817",
  "blocking": [
    {
      "id": "F-2",
      "severity": "correctness",
      "requirement_ids": ["REQ-2", "REQ-8"],
      "evidence": "sandbox.py:266-271 ROOT 取 $STORAGE_PATH 原值未去尾斜杠，case \"$REAL\" in \"$ROOT\"/* 与 realpath 归一化结果失配；本地实测 STORAGE_PATH=<ws> exit 0、STORAGE_PATH=<ws>/ exit 90；docs/paas_sandbox_readonly_mount.md:413 与 docs/scripts/paas_sandbox_readonly_live.py:88 示例即为 /app/.storage/；paas_backend.storage_path 自身 rstrip('/')",
      "acceptance": "拼接 /agent 前归一化 ROOT 的尾斜杠；新增 STORAGE_PATH 带尾斜杠时合法脚本仍生效的用例（无 exit 90 / script_error）；tests/core/hook 全绿"
    }
  ],
  "warnings": [
    {
      "id": "W-1",
      "evidence": "sandbox.py:118-128 每次 run 无条件写结构化日志，跳过场景逐 hook 各一条",
      "suggestion": "跳过路径只保留 _warn_once"
    },
    {
      "id": "W-2",
      "evidence": "tasks.md T-7 未勾选；test_workspace_e2e.py 因缺 PaaS 凭据整文件 skip",
      "suggestion": "具备凭据与沙箱镜像的环境补跑 -m slow 并回填"
    },
    {
      "id": "W-3",
      "evidence": "handlers.py:105-110 turn_end deny 抛 HookAbort，与 ACC-11、plan §8 冲突",
      "suggestion": "规格明确 turn_end 的 deny 语义"
    },
    {
      "id": "W-4",
      "evidence": "新增 test_non_default_storage_path_finds_and_runs_script / test_command_default_matches_backend_storage_path 在 Windows 失败（C:\\ 路径被 _SAFE_STORAGE_PATH 拒绝）",
      "suggestion": "加 skipif(os.name != 'posix') 或归一化路径；不影响 Linux 目标平台"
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

## 第 2 轮

- 评审范围：`e6a956b1` 相对上一轮评审版本 `5d55f01f` 的增量（5 文件，+198/-16）：`workspace/sandbox.py`、`runtime_tools/paas_backend.py`、`tests/core/hook/test_workspace_sandbox.py`、`tasks.md` 与上一轮 `review.md`。远端 SHA 经 `git ls-remote` 校验为 `e6a956b1`，与代码实现交付一致；`spec.md`、`plan.md` 仍未被改动。
- F-1 复核：已修复。工作区根改为 `ROOT="${STORAGE_PATH:-<backend.storage_path>}/agent"`，缺省值取自新增的 `PaasSandboxBackend.storage_path`（`_build_volume_mounts`、`_resolve_path` 同步改为复用该属性），`/app/.storage` 常量已移除；`_storage_path_for` 先按白名单校验再注入。本地 shell 实测 `STORAGE_PATH=<自定义目录>` 与不设置该变量两种情况下脚本均被执行、`rewrite` 生效，不再落 `exit 91`。
- F-2：F-1 的修法引入的新问题——`ROOT` 直接采用 `$STORAGE_PATH` 原值，带尾斜杠时 `case "$REAL" in "$ROOT"/*)` 失配，`exit 90` → `script_error`，全部 hook 静默跳过；仓库文档与 live 脚本示例恰为 `/app/.storage/`。本地实测同一脚本在 `STORAGE_PATH=<ws>` 下 exit 0、`STORAGE_PATH=<ws>/` 下 exit 90，构成返工项。
- 约定验证：本轮在本机 Linux 实际执行 `python -m pytest -c pyproject.toml tests/core/hook -m "not slow"` → **127 passed、6 deselected**；`tests/core/nodes/test_pv.py` + `tests/core/tools/runtime_tools/test_paas_backend_pv.py` → **83 passed**，与交付记录一致，未发现约定验证失败。测试节点报告的 2 条 Windows 失败在本机 Linux 不复现，且该用例依赖 `bash`/`realpath`，仅列 W-4。
- 改进建议延续：W-1（跳过路径逐 hook 日志）、W-2（T-7 真实只读 PV E2E 仍缺证据）、W-3（`turn_end` deny 口径）均未处理，按规则不作为返工理由。
- 结论：F-1 验收通过，F-2 构成新的 correctness 阻塞项，整体判定 `REWORK`。
