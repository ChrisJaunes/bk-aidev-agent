# Agent Hook 工作区版本 技术方案

- 变更名: hook-workspace-sandbox
- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 规格: specs/hook-workspace-sandbox/spec.md

## 背景与目标

现状的 6 点位 hook 只能由调用方在进程内注入 `HookSet`，脚本无法随智能体工作区分发、也无法在沙箱内执行。本方案在 SDK 侧补齐「环境变量配置 + 工作区只读脚本 + 会话沙箱内执行」三件事：装配期从 `BKAI_AGENT_HOOKS` 解析点位与脚本，运行时把原生 payload 编码为 JSON 喂给沙箱内脚本，按脚本返回的 `allow|deny|rewrite|result|retry` 回写原生对象。能力边界为可改写，失败语义为全点位 fail-open，未配置时与基线逐项一致。

## 非目标

- 平台侧零 diff：不新增 HTTP 路由/请求字段/AG-UI 事件/`agent_info` 配置键；工作区 PV 的创建与下发、脚本上传与版本管理都在平台。
- 不为 `local` / `bubblewrap` / `agent_run` 提供执行路径，不降级为进程内执行。
- 不新增第三方依赖、常驻进程、监听端口与后台线程池；不装运行时依赖、不做脚本签名与沙箱加固。
- 不做 `matcher` DSL、配置热加载、hook 间编排与自动重试。
- 不改动进程内 `HookSet` 的签名、语义、超时与合并规则。

## 现状

| 关注点 | 位置 | 与目标的差距 |
| --- | --- | --- |
| 点位分发 | `core/hook/runner.py:91-144` | 只有进程内 handler；同点位串行、后者见前者结果是既有语义，可直接复用顺序规则 |
| 超时 | `core/hook/runner.py:83, 202-223` | 固定 `TIMEOUT_SECONDS=5.0`，无法按 hook 取 1–30 秒 |
| 协议 | `core/hook/protocol.py:52-73` | `HookContext` 只有 `point/identity/payload`，拿不到 LangGraph state，无法给沙箱传 PV |
| 装配 | `core/graphs/react/graph.py:1568` | 仅 `_hook_handlers is not None` 时建 `HookRunner`；`turn_start`/`turn_end` 节点随之增删（`:1479-1481`） |
| 配置 | `config.py` | 导入期读 env 并缓存，无法按轮覆盖；hook 无任何入口 |
| PV | `core/nodes/pv.py:44-53, 182-279`；`services/agent/chat.py:110-121, 1090` | 只认 `mount_path="session"`；`pv_node` 只在有 tool_call 时惰性建卷，且早退分支会丢弃非 session PV 的处理 |
| 载体 | `core/tools/ptc/session.py:80-82`；`graph.py:1203` | PTC 经 resolver 的 `ptc` 别名复用 backend；backend 按 `{runtime}_{skill}` 注册，无通用 `paas_sandbox` 目标 |
| 只读挂载 | `core/tools/runtime_tools/paas_backend.py:597-606` | `read_only` 已透传，`mount_path` 由 PV 记录拼接 `STORAGE_PATH` |
| 沙箱执行 | `paas_backend.py:470-505, 1002-1035` | `exec_command` 只有 `cmd`，无 stdin 参数；`execute` 的 `max_output_size` 只截断 `output`，`stdout` 原文需自行限长 |
| 拒绝消息 | `utils/tool_result.py:38-64` | 已有 hook 专用拒绝结果构造，`status="error"` |

## 方案对比

**决策点 1：hook 触发早于会话 PV 创建（`turn_start`/`model_pre` 在 `pv_node` 之前）**

- 方案 A（选定）：hook 可建沙箱，但要求 PV 完整。state 里已有会话 PV（平台绑定或上一轮 `pv_node` 写入）或沙箱已存在时正常执行；PV 不完整时该点位跳过，每轮最多一条 warning。
- 方案 B：hook 触发时按 `pv_node` 同机制解析/创建会话 PV 并写回 state。首轮全点位生效，但把建卷提前到首个 hook，需处理与 `pv_node` 的写回竞争，且无沙箱工具的轮次也会建卷。
- 方案 C：只挂 agent PV 建沙箱。最简，但会产生缺会话卷的沙箱；该沙箱被 PTC/工具复用后，会话文件在沙箱内不可见，风险高于收益。

选择 A 的理由：REQ-3 要求复用同一沙箱，沙箱一旦建成其挂载集合即固定；宁可少执行一个点位的 hook，也不能造出错沙箱。B 的收益（首轮 `model_pre` 生效）只在「会话尚未绑定 PV」时才有差别，可用 E2E 里预先绑定 PV 覆盖。

**决策点 2：agent 级 PV 的「平台下发」通道**

- 方案 A（选定）：只认 `state.runtime_paas_sbx_pv` 中已存在的 agent PV，外加测试通道 `BKAI_AGENT_HOOK_PV_ID`；`pv_node` 负责归一化并把缺 `read_only` 的卷判为不可用。
- 方案 B：新增 `agent_info` 配置键承接。会改平台契约，与本期平台零 diff 冲突。

**决策点 3：运行时目标绑定**

- 方案 A（选定）：优先 `ptc` 别名（同一 backend、同一沙箱）；PTC 未启用时复用任一已注册的 `paas_sandbox_*` backend；都没有则整轮跳过。
- 方案 B：hook 按 skill 名自行新建 backend。会出现第二个沙箱，违背 REQ-3 且与 PTC 的沙箱复用失效。

**决策点 4：stdin 契约落地**

- 方案 A（选定）：用 `base64 -d | python3 <script>` 管道把 JSON 送到脚本的标准输入，脚本侧零改动；路径校验与前置检查放进同一命令，用独立退出码区分失败类别。
- 方案 B：JSON 进 argv。偏离 REQ-5。
- 方案 C：SDK 先写入沙箱临时文件。多一次写盘与一次额外读取，且脚本需改读取方式。

**决策点 5：超时**

- 方案 A（选定）：`HookRunner` 支持 handler 声明的 `hook_timeout_seconds`，工作区 handler 用配置值（1–30 秒，默认 5）；无该属性的进程内 handler 仍用 5 秒。
- 方案 B：把 `TIMEOUT_SECONDS` 改成可变配置。会改到进程内 hook 的超时口径，违背 REQ-11。

**决策点 6：工作区 hook 的接入形态**

- 方案 A（选定）：在 `HookRunner` 内做「进程内 handler → 工作区 handler」的点位组合。
- 方案 B：把每个工作区 hook 包成普通 callable 塞进 `HookSet`。实现少改一处，但拿不到 state、无法按 handler 设超时、`tool_pre` 的 `deny` 需要返回 `ToolMessage` 而不是抛异常，协议细节会漏进 handler 层。

## 决策

### 1. 模块划分

新增 `aidev_agent/core/hook/workspace/`：

| 文件 | 职责 |
| --- | --- |
| `config.py` | `BKAI_AGENT_HOOKS` 解析与逐条校验，产出不可变的 `WorkspaceHook` 列表；读 `BKAI_AGENT_HOOK_PV_ID` |
| `codec.py` | 原生对象 ↔ REQ-5 线格式编码；stdout 单行 JSON 解析；`action` 合法性校验与改写应用 |
| `sandbox.py` | 运行时目标解析、PV 完整性判定、命令拼装、沙箱执行、失败分类、30 秒点位预算、结构化日志 |
| `handlers.py` | 把每条配置组装成带 `hook_point`/`hook_name`/`hook_timeout_seconds` 的 handler |
| `__init__.py` | 只导出装配层需要的入口 |

### 2. 配置解析（REQ-1、REQ-12）

- 读取时机：`ReActAgentBuilder._prepare_workspace_hooks()` 内直接读 `os.environ`，不落 `config.py` 的导入期缓存，保证测试可按用例覆盖、且同一轮内取值固定。
- 未设置/空串/纯空白 → 返回空列表，装配层完全不创建工作区组件。
- 整份非法 JSON 或顶层非对象 → `logger.error` 后返回空列表。
- 逐条校验：`point` 必须是 6 点位之一；`script` 必须是非空相对路径且不含 `..`、不以 `/` 开头、不含 NUL；`timeout_seconds` 为 `int`（排除 `bool`）且 1–30，缺省 5；`tools` 只在 `tool_pre`/`tool_post` 生效，必须是字符串列表，其余点位出现该字段记 warning 后忽略。
- `name` 缺省按 `script` 派生（文件名去后缀）；同点位重名时后者忽略并记 warning。
- 任一条失败只影响该条；解析函数本身不抛异常（REQ-12）。

### 3. 协议编解码（REQ-5、REQ-6）

- 编码：`turn_start`/`model_pre` → `{"messages": [...]}`；`model_post` → `{"message": {...}}`；`tool_pre` → `{"tool_call_id","name","args"}`；`tool_post` → `{"tool_call_id","name","content","status"}`；`turn_end` → `{"finished": true}`。外层固定 `point`/`hook`/`identity`/`payload`。`content` 允许 `str` 或内容块列表，其余类型在编码侧降级为 `str(content)`。
- 输入限长：序列化后 > 256 KB 时跳过该 hook 并记 `warning`（不截断执行）。
- 解析：stdout 去首尾空白后必须是单行 JSON 对象，字节数 > 64 KB、空输出、非法 JSON、含换行一律视为 `invalid_output`。
- `action` 校验：`result` 仅 `tool_pre`、`retry` 仅 `model_post`，其余组合非法即 `invalid_output`；未知 `action` 同理。
- 改写应用：
  - `tool_pre`：只取 `payload.args`（必须为对象），用 `ToolCallRequest.override(tool_call={**old, "args": args})` 生成新请求；`name` 与当前不一致时记 warning 并忽略改名（改工具名会绕过工具绑定，不在 REQ-6 的「改工具入参」范围内）。
  - `tool_post`：替换 `content`（`str` 或内容块列表）；`status` 只能是 `success`/`error`，否则保留原值并记 warning。
  - `model_post`：重建 `AIMessage`（`content` + `tool_calls`）。
  - `turn_start`/`model_pre`：按 `role` 重建 `SystemMessage`/`HumanMessage`/`AIMessage`/`ToolMessage`。
  - `turn_end`：返回值一律忽略。
  - 缺字段、类型不符、`rewrite` 后不可构造 → 按 fail-open 跳过该 hook，保留当前值。

### 4. 沙箱执行客户端（REQ-2、REQ-3、REQ-8、REQ-9）

- 目标解析（惰性，首次执行时解析并缓存）：`resolver.has_runtime("ptc")` 且 `canonical_runtime("ptc")` 以 `paas_sandbox` 开头 → 用 `"ptc"`；否则在 `resolver.runtime_names()` 中取第一个 `canonical_runtime` 以 `paas_sandbox` 开头的名字；都没有 → 整轮跳过，只记一条 warning。为此在 `RuntimeBackendResolver` 增加只读的 `runtime_names()`。
- PV 完整性（决策点 1）：要求 state 中存在归一化后的 agent PV；若要**新建**沙箱，还要求 state 中存在会话 PV。判定「沙箱已存在」用 `PaasSandboxBackend` 新增的只读属性 `sandbox_id`（非 `None` 即已创建）；已存在的沙箱直接复用，不再要求会话 PV。
- 命令模板（固定，不允许脚本路径参与 shell 拼接）：

```sh
ROOT="${STORAGE_PATH:-/app/.storage}/agent"
[ -d "$ROOT" ] && [ -n "$(ls -A "$ROOT" 2>/dev/null)" ] || exit 91
TARGET="$ROOT"/<quoted-script>
case "$TARGET" in /*) exit 90 ;; esac
REAL="$(realpath -e -- "$TARGET" 2>/dev/null)" || exit 90
case "$REAL" in "$ROOT"/*) ;; *) exit 90 ;; esac
printf %s '<base64-json>' | base64 -d | python3 "$REAL"
```

- 退出码映射：`90` → `script_error`（路径非法/越界/不存在），`91` → `workspace_unavailable`，`0` → 解析 stdout，其它非零 → `script_error`；HTTP 超时或连接异常 → `timeout`。
- `execute(command, timeout=hook.timeout_seconds, max_output_size=65537, state=<runtime state>)`；因 `execute` 只截断合并输出，脚本原始 `stdout` 超过 64 KB 由客户端自行判 `invalid_output`。
- 预算：按 `(turn_id, point)` 累计实际耗时，达到 30 秒后跳过该点位剩余工作区 hook 并记 warning；`turn_id` 变化时重置。
- 日志：每次执行一条，字段固定为 `point`、`hook`、`agent`、`session`、`turn`、`duration_ms`、`result`；`result` 取 REQ-9 的 9 个类别；不记录脚本内容、完整入参与消息正文，只记录消息条数/工具名/字节数。
- 「工作区不可用」「无 PaaS 运行时」按轮去重，每轮最多一条 warning（以 `turn_id` 为键）。

### 5. Runner 组合（REQ-4、REQ-7）

- `HookRunner.__init__(handlers=None, workspace=None)`：`handlers` 仍是进程内 `HookSet`，`workspace` 是点位到工作区 handler 元组的只读映射。
- 每个点位先跑进程内 handler，再跑工作区 handler；同一层内按配置顺序串行，后一条收到的 payload 是前一条改写后的值。任一 `deny` 立即短路后续（含进程内后续 handler），与既有 `HookAbort` 短路语义一致。
- `HookContext` 新增可选字段 `state`；`turn_start`/`turn_end` 由节点把 state 传入，`model_pre`/`model_post` 取 `ctx.state`，`tool_pre` 取 `request.state`，`tool_post` 由 wrapper 传入。
- 超时：`_timeout_for(handler)` 取 `hook_timeout_seconds`，缺省 5 秒；线程 join 取该值 + 2 秒缓冲，使沙箱自身的超时先返回并落到 `timeout` 类别。
- 日志：runner 对声明了 `hook_logs_itself` 的 handler 不再重复写 `[Hook]` 日志，保证「一次执行一条日志」。
- `tool_pre` 的 `deny` 由 handler 返回 `build_tool_rejection_message(request, reason)`（`reason` 为空时给固定文案），走既有短路返回；其它点位的 `deny` 抛 `HookAbort`，`model_post` 的 `retry` 抛 `HookRetry`。
- 触发时机与 payload 保持 REQ-4 表格，不新增/跳过触发次数；PTC 代码模式内的工具调用经同一 wrapper 触发。

### 6. 装配与零回归（REQ-1、REQ-11、REQ-12）

- `build()` 顺序：`_prepare_skills()` → `_prepare_ptc()` → `_prepare_workspace_hooks()`；工作区组件在配置为空或 resolver 缺失时不创建。
- `hook_runner = HookRunner(self._hook_handlers, workspace=workspace)`，创建条件改为「进程内 handler 或工作区 hook 至少一个存在」；两者都没有时行为与基线完全一致（不建 runner、不插 `turn_start`/`turn_end` 节点、不读 PV、不写日志）。
- 装配期任何解析/校验异常都被捕获并降级为「本轮无工作区 hook」，不影响 Agent 构建（REQ-12、ACC-19）。

### 7. agent 级 PV（REQ-10）

- `pv.py` 新增 agent PV 判定与归一化：`type="paas-sbx-pv"`、`mount_path="agent"`，必须有 `volume_id`；`read_only` 必须显式为 `True`，缺失或 `False` 时不进入挂载列表并记 warning（不得默认可写）。
- `_pv_identity` 为 agent PV 返回固定身份 `("paas-sbx-pv", "agent")`，平台更新卷时按 upsert 覆盖而不是追加。
- `pv_node` 在函数入口先归一化已有 agent PV、再按需从 `BKAI_AGENT_HOOK_PV_ID` 补一条（`source="env"`），并把结果合并进**所有**返回路径（含现有的早退 `{}`），避免会话 PV 早退时丢掉 agent PV。
- `services/agent/chat.py` 在 `_execute` 构造初始 state 时同样注入 agent PV，使 `turn_start` 也能拿到 PV；与 `pv_node` 用同一个 helper，靠 reducer 幂等去重。

### 8. 各点位的改写落地

| 点位 | 改写对象 | 落地方式 |
| --- | --- | --- |
| `turn_start` | 消息列表 | 复用现有节点返回 `RemoveMessage(REMOVE_ALL) + 新列表` |
| `model_pre` | `ctx.messages` | 直接替换 `ProcessorContext.messages`，会话落库内容不变 |
| `model_post` | `ctx.response` | 替换 `AIMessage`；`retry` 走既有 `RecoveryRetryError` |
| `tool_pre` | 工具入参/结果 | `override(tool_call=...)` 或返回 `ToolMessage`/`Command` |
| `tool_post` | 工具结果 | 替换 `ToolMessage.content/status`，继续流经净化链 |
| `turn_end` | 无 | 只执行、只记日志 |

## 接口与数据

- 环境变量：`BKAI_AGENT_HOOKS`（JSON 配置）、`BKAI_AGENT_HOOK_PV_ID`（测试卷 UUID，平台下发存在时以下发为准）。
- 配置结构、stdin/stdout JSON、`action` 语义严格按 spec REQ-1/5/6，不新增字段。
- 新增 state 内容：`runtime_paas_sbx_pv` 中 `mount_path="agent"` 的条目；不新增其它 state key。
- 新增日志字段：见「决策 4」；不新增 AG-UI 事件、不写平台 DB。
- 新增内部接口：`RuntimeBackendResolver.runtime_names()`、`PaasSandboxBackend.sandbox_id`（只读属性）、`HookRunner(..., workspace=...)`、`HookContext.state`。

## 跨仓契约

- 平台侧本期零 diff。agent 级 PV 由平台后续放入请求 state 的 `runtime_paas_sbx_pv`（`mount_path="agent"`、`read_only=true`），SDK 只做归一化与挂载透传；平台未接入时用 `BKAI_AGENT_HOOK_PV_ID` 完成验收。
- 与 PTC 共用同一 resolver、同一 backend、同一沙箱与同一份 PV；不改 PTC 的开关、预算与协议。
- 脚本侧契约（stdin JSON / stdout 单行 JSON / 退出码 0）是 hook 作者与平台对接的外部契约，后续变更须回到 spec。

## 风险

1. **消息往返有损**：REQ-5 的 payload 只定义 `role/content/tool_calls/tool_call_id/name`，`rewrite` 重建消息会丢 `id` 与 `additional_kwargs`（如审批标记）。缓解：只在该 hook 返回 `rewrite` 时才重建；重建时保留原消息 `id`（按位置对齐）并只覆盖允许字段。仍无法覆盖 `additional_kwargs` 的自定义键，需在验收时确认可接受。
2. **首轮 `turn_start`/`model_pre` 可能不生效**：按决策点 1 的方案 A，会话未绑定 PV 时这两个点位会跳过。验收 ACC-9 时需预先绑定会话 PV，或在第二轮验证。
3. **超时双层**：沙箱 HTTP 超时与 runner 线程 join 同时存在；join = 配置超时 + 2 秒缓冲。若沙箱接口本身不响应，join 会先超时并丢弃结果，日志记 `timeout`，与脚本自身超时无法区分（REQ-9 只有 `timeout` 一个类别）。
4. **并发执行**：同点位串行，但工作区 hook 与工具/ PTC 执行可能落在同一沙箱上并发；PaaS 侧允许同沙箱多命令，但 PTC 的 `_gate` 不覆盖 hook。本期不引入跨组件的全局锁，只在文档与日志中标注。
5. **脚本输出污染**：脚本自行 print 调试信息会把 stdout 变成多行而非单行 JSON，按 `invalid_output` 跳过。属脚本作者契约，不做容错。
6. **`realpath -e` 依赖镜像内 coreutils**：沙箱镜像缺少 `realpath` 时命令以非零退出被归为 `script_error`（fail-open）。已在 E2E 中显式验证一次。
7. **构建期读 env**：同一容器内不同智能体若需要不同 hook 配置，无法区分；本期按「部署级配置」处理，平台接入后改为随请求下发。

## 测试策略

- **单元**：配置解析矩阵（缺字段/非法点位/越界超时/重复名/`tools` 误用）、编解码双向、`action` 合法性、命令模板拼装（含恶意 `script`）。
- **集成（FakeBackend）**：`HookRunner` 与工作区 handler 的组合顺序、`deny` 短路、`rewrite` 叠加、`result`/`retry`、超时与失败分类、30 秒预算、每轮 warning 去重；不改真实沙箱。
- **图装配**：未配置时 `HookRunner` 不创建、`turn_start`/`turn_end` 不插入、state 无新键；配置存在但 `hook_handlers` 为空时工作区 hook 仍生效。
- **PV**：`pv_node` 归一化、缺 `read_only` 拒绝、env 注入、早退路径不丢 agent PV、`_build_volume_mounts` 透传只读。
- **真实 PV E2E（`@pytest.mark.slow` + env skip）**：建只读卷、上传 `rewrite`/`deny` 脚本、注入 `BKAI_AGENT_HOOKS`、fake 模型跑一轮，校验改写与拒绝生效且无轮次中断。
- **回归**：`tests/core/hook` 全量、`tests/core/nodes/test_pv.py`、PTC 相关用例保持通过。
