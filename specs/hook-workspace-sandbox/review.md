# 代码评审

## 最新结论
- 结论: 通过，但有改进建议
- 评审版本: e54ecfe016ade30b58ebaeaa4fefbb86e4598412

### 阻塞项
无。前两轮的 F-1（工作区根硬编码 `/app/.storage`）与 F-2（`$STORAGE_PATH` 带尾斜杠导致 `case "$REAL" in "$ROOT"/*)` 失配）均已在本轮版本中消除。

### 改进建议
- W-1 `sandbox.py:117-126` 的 `run()` 对每次调用无条件写一条结构化日志。运行时或工作区不可用、整点位跳过时每个 hook 仍各写一条，与 REQ-3「全部工作区 hook 跳过，每轮最多记一条 warning，不逐 hook 刷日志」的口径有偏差；建议跳过路径只保留 `_warn_once`。
- W-2 T-7 真实只读 PV 端到端验收（ACC-15 / ACC-18）仍未执行，`tasks.md` 也未勾选；建议在具备 `BKPAAS_APP_ID` / `BKPAAS_APP_SECRET` / `ACCESS_TOKEN` / `SANDBOX_SNAPSHOT` 的环境补跑 `test_workspace_e2e.py -m slow` 并回填记录。本变更两轮阻塞项都是路径类问题，真实链路仍是剩余风险最高的验证缺口。
- W-3 `turn_end` 返回 `deny` 时 `handlers.py:105-110` 抛 `HookAbort`，与 REQ-6 一致，但与 ACC-11「`turn_end` 返回值一律忽略」及方案 §8 冲突；建议在规格中明确该点位语义。
- W-4 归一化只去掉一层尾斜杠：`STORAGE_PATH=/x//` 时 `ROOT=/x//agent` 仍与 `realpath` 结果失配（本地实测 exit 90），而挂载侧 `PaasSandboxBackend.storage_path` 的 `rstrip("/")` 会去掉全部尾斜杠。实际配置不会出现双尾斜杠，故不阻塞；若要彻底一致，可改为循环去尾斜杠或 `ROOT="$(printf %s "$ROOT" | sed 's:/*$::')/agent"`。

<details>
<summary>自动校验信息</summary>

```spec_verdict
{
  "verdict": "PASS_WITH_WARNING",
  "change_name": "hook-workspace-sandbox",
  "iteration": 3,
  "reviewed_sha": "e54ecfe016ade30b58ebaeaa4fefbb86e4598412",
  "blocking": [],
  "warnings": [
    {
      "id": "W-1",
      "evidence": "sandbox.py:117-126 每次 run 无条件写结构化日志，跳过场景逐 hook 各一条，与 REQ-3 每轮最多一条 warning 的口径偏差",
      "suggestion": "跳过路径只保留 _warn_once"
    },
    {
      "id": "W-2",
      "evidence": "tasks.md T-7 未勾选；test_workspace_e2e.py 因缺 BKPAAS_APP_ID/BKPAAS_APP_SECRET/ACCESS_TOKEN/SANDBOX_SNAPSHOT 整文件 skip",
      "suggestion": "具备凭据与沙箱镜像的环境补跑 -m slow 并回填"
    },
    {
      "id": "W-3",
      "evidence": "handlers.py:105-110 turn_end deny 抛 HookAbort，与 ACC-11、plan §8 冲突",
      "suggestion": "规格明确 turn_end 的 deny 语义"
    },
    {
      "id": "W-4",
      "evidence": "本地实测 STORAGE_PATH=/tmp/wst4// 时命令 exit 90；${ROOT%/} 只去一层尾斜杠，paas_backend.storage_path 用 rstrip 去全部",
      "suggestion": "如需完全一致，改为循环去尾斜杠"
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

## 第 3 轮

- 评审范围：`e54ecfe0` 相对上一轮评审版本 `b59495e9` 的增量（3 文件，+34/-5）：`workspace/sandbox.py`、`tests/core/hook/test_workspace_sandbox.py`、`tasks.md`。远端 SHA 经 `git ls-remote` 校验为 `e54ecfe0`，与代码实现交付一致；`spec.md`（`185935d9..HEAD`）与 `plan.md`（`7d07c802..HEAD`）仍无改动。
- F-2 复核：已修复。命令改为先 `ROOT="${STORAGE_PATH:-<backend.storage_path>}"`、再 `ROOT="${ROOT%/}/agent"`，尾斜杠在拼接前被归一化；新增 `test_storage_path_with_trailing_slash_finds_script`，并给三条依赖本地 bash 的用例补 `pytest.mark.skipif(os.name != "posix")`（W-4 已处理）。
- 独立取证（命令层）：按 `_build_command` 现版本原样执行同一份脚本，`STORAGE_PATH=<ws>`、`STORAGE_PATH=<ws>/`、不设置该变量三种情况均输出 `rewrite`、exit 0；`hooks/../hooks/ok.py` 仍被拒为 exit 90，路径逃逸防护未被归一化削弱。
- 独立取证（测试层）：本机 Linux 实跑 `tests/core/hook -m "not slow"` → **128 passed、6 deselected**；`tests/core/nodes` + `tests/core/tools/ptc` → **887 passed、31 deselected、1 xfailed**；`tests/core/nodes/test_pv.py` + `tests/core/tools/runtime_tools/test_paas_backend_pv.py` + `tests/core/hook/test_workspace_sandbox.py` → **101 passed**。约定验证无失败。
- 上游口径说明：测试节点最新交付中的 UI E2E（模板实例化 + 浏览器输入）与本节点评审对象不同；其引用的 SDK 侧 FAIL 报告针对上一版本 `e6a956b1`，该版本的 Windows 失败用例本轮已被 `skipif` 处理，故不构成本轮阻塞。
- 遗留：T-7 真实只读 PV E2E 仍因缺 PaaS 凭据 skip（W-2），W-1/W-3 口径建议未改，W-4 新增双尾斜杠的极端情形。均不作为返工理由。
- 结论：F-1、F-2 均验收通过，本轮未发现正确性、安全或数据阻塞项，判定 `PASS_WITH_WARNING`。
