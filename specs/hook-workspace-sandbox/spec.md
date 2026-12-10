# Agent Hook 工作区版本：脚本放工作区、在沙箱内执行

- 变更名: hook-workspace-sandbox
- 工作分支: feat/hook_sbx
- 类型: 功能
- 仓库: git@github.com:ChrisJaunes/bk-aidev-agent.git
- 执行顺序: 无

## 范围

本变更在既有 6 点位 hook 链路上补齐「配置来源」与「执行载体」两个缺口：hook 定义不再只能由调用方在进程内注入 `HookSet`，而是由环境变量给出配置，脚本存放在智能体工作区、以只读 PV 挂载进沙箱，在沙箱内执行。执行结果按点位回写原生对象，能力边界为**可改写**。

1. 配置来源：装配期从环境变量读取 hook 配置 JSON，声明启用哪些点位、每条 hook 的脚本相对路径、可选工具名范围与超时。未配置即完全不启用。
2. 脚本位置：脚本固定位于智能体工作区 `$STORAGE_PATH/agent`（部署环境为 `/app/.storage/agent`），以只读方式随 PV 挂载进沙箱；SDK 只读该目录，不写、不建、不删。
3. 执行载体：脚本在**该会话已有的 PaaS 沙箱**内执行，复用与 PTC 相同的 runtime 解析、PV 挂载与沙箱复用/失效重建机制，不为 hook 新建或额外持有沙箱；SDK 进程内不执行用户脚本。
4. 点位覆盖：`turn_start`、`model_pre`、`model_post`、`tool_pre`、`tool_post`、`turn_end` 六个点位全量支持，触发时机与既有进程内 hook 逐点一致。
5. 输入契约：每次触发把该点位的原生 payload 序列化为 JSON 经 stdin 传入，同时携带点位、hook 名、agent/session/turn 标识；不含任何平台凭据。
6. 输出契约：stdout 单行 JSON，支持 `allow`（不干预）、`deny`（拒绝）、`rewrite`（改写）、`result`（仅 `tool_pre`，直接给出工具结果）、`retry`（仅 `model_post`，要求重调模型）。改写覆盖改工具入参、替换工具结果、改写模型输入与输出。
7. 顺序与短路：同点位多条 hook 按配置顺序串行，后者看到前者的改写结果；任一 hook `deny` 立即短路，后续 hook 不再执行。
8. 失败语义：全点位 fail-open。超时、非零退出、输出不可解析、沙箱不可用一律跳过该 hook 并记 warning，本轮继续；只有脚本显式 `deny` 才改变控制流。
9. 工作区注入：`pv_node` 接受平台下发的 agent 级 PV（挂载点 `agent`、只读）并与会话 PV 并列下发；平台未下发时允许环境变量注入卷用于测试。
10. 可观测：每次执行产出一条结构化日志（点位、hook、标识、耗时、结果）。不新增 AG-UI 事件，不写平台 DB，前端零改动。

## 非目标

- 不做平台侧改造：hook 脚本的上传、版本管理、工作区 PV 的创建与挂载下发、hook 配置界面都不在本仓，本仓只消费环境变量与已挂载的工作区。本期平台侧代码零 diff。
- 不新增 HTTP 路由、不新增请求字段、不改 AG-UI 事件类型与字段、不改平台 `agent_info` 配置键。
- 不把 hook 的触发与结果上报为 AG-UI 事件或前端可见节点；不做 hook 的持久化审计（不写平台 DB）。
- 不实现用户脚本的运行时装包：脚本只能使用沙箱镜像内已有的解释器与标准库，本期不为 hook 安装第三方依赖。
- 不做 `matcher` 的正则 / 通配 DSL：工具范围仅支持工具名精确匹配列表。
- 不做配置热加载与跨轮缓存失效：同一轮内配置取值固定；配置变更以下一轮重新装配生效。
- 不做 hook 之间的依赖编排、重试与补偿：脚本失败按 fail-open 跳过，不自动重试。
- 不为无 PV 能力的 runtime（`local`、`bubblewrap`、`agent_run`）提供 hook 执行路径：这些环境一律跳过，不降级为进程内执行。
- 不改动进程内 hook 的点位语义、超时、合并规则与零回归口径。
- 不做 hook 脚本的签名校验、沙箱逃逸加固与网络策略调整：沿用既有沙箱隔离与只读 PV 能力。

## 跨仓边界

- 本仓切片：环境变量配置解析、工作区脚本定位与只读校验、沙箱执行与协议编解码、6 点位处理器接入、`pv_node` 的 agent 级 PV 接入、单测与真实 PV 的 E2E 验证。
- 平台侧（`bk-aidev` 后端与内置插件）：工作区 PV 的创建、脚本内容上传、只读挂载与 PV 配置随请求下发归平台，本期不改造；平台未下发时功能以环境变量注入卷的方式可独立验收。
- PaaS 沙箱服务：只读挂载（`read_only`）、资源上限、空闲超时能力已具备（见 `src/agent/docs/paas_sandbox_readonly_mount.md`），本期不新增 PaaS 接口、不改沙箱镜像。
- 与 PTC 变更的关系：同一套 runtime 解析、同一 PV、同一沙箱实例；本变更不改 PTC 的开关、预算与协议，PTC 内层工具调用照常触发 `tool_pre` / `tool_post`。
- 执行顺序：无跨仓强序。平台未接入前，本仓可用自建 PV 完成端到端验收。

## 用户故事

- 作为智能体作者，我希望把 hook 脚本放进工作区、用配置声明点位，就能在不改 SDK 代码、不发版的前提下给智能体加策略。
- 作为智能体作者，我希望 hook 能改写工具入参、替换工具结果、改写模型输入输出，而不只是做旁路观测。
- 作为平台研发，我希望工作区 hook 与 PTC 共用同一套沙箱与 PV 机制，不引入第二套运行时和第二份挂载逻辑。
- 作为平台研发，我希望 hook 脚本只读挂载、不可被智能体自身的文件工具改写，避免被约束方篡改策略。
- 作为验收方，我希望用「自建 PV + 环境变量」就能判定改写、拒绝、降级三类行为，不依赖平台改造、真实模型与真实 AK。

## 需求

### REQ-1 配置来源与启用条件

- 装配期从环境变量 `BKAI_AGENT_HOOKS` 读取 hook 配置 JSON；未设置、为空或为空白字符串时功能完全不启用：不注册任何工作区处理器、不产生任何沙箱调用。
- 配置为非法 JSON 或顶层不是对象时，整份配置忽略并记 `error` 日志，功能不启用，本轮按未配置行为运行。
- 配置中单条 hook 缺少必填字段、`point` 不在 6 点位内、`timeout_seconds` 越界或 `script` 非法时，仅该条忽略并记 `warning`，其余 hook 照常生效。
- 配置结构固定为：

```json
{
  "hooks": [
    {
      "name": "block-rm",
      "point": "tool_pre",
      "script": "hooks/block_rm.py",
      "tools": ["execute"],
      "timeout_seconds": 5
    }
  ]
}
```

- `name` 在同一点位内唯一；缺省时按 `script` 派生，重复时后者忽略并记 `warning`。
- `tools` 仅对 `tool_pre` / `tool_post` 生效，缺省表示该点位全部工具；其余点位出现该字段时忽略并记 `warning`。
- `timeout_seconds` 取值 1–30，缺省 5，与既有进程内处理器默认超时一致。

### REQ-2 工作区脚本定位与只读约束

- `script` 必须是相对于工作区挂载根 `$STORAGE_PATH/agent` 的相对路径；部署环境即 `/app/.storage/agent/<script>`。
- 绝对路径、包含 `..` 的路径、解析后落在挂载根之外的路径（含符号链接指向外部）一律拒绝执行并记 `warning`，该条 hook 在本轮失效。
- SDK 不得在工作区写入、创建或删除任何文件；hook 的读写只发生在沙箱内对该只读挂载的读取，以及 SDK 侧临时目录。
- 工作区挂载不存在或为空时，登记为「工作区不可用」，按 REQ-8 跳过，不报错。

### REQ-3 执行载体

- 脚本必须在该会话的 PaaS 沙箱内执行，复用与 PTC 相同的 runtime 解析、PV 挂载与沙箱复用/失效重建机制（PTC 未启用时按同一机制自行解析同一 PaaS 目标），不得为 hook 单独创建沙箱、常驻进程或监听端口。
- 每次 hook 触发对应一次沙箱命令执行；同一轮内不缓存执行结果。
- 当会话未绑定 PaaS 沙箱能力（`local` / `bubblewrap` / `agent_run` 等 runtime，或未挂载工作区 PV）时，全部工作区 hook 跳过，每轮最多记一条 `warning`，不逐 hook 刷日志。
- 沙箱执行不得阻塞事件循环：异步链路上的触发必须以非阻塞方式等待结果。

### REQ-4 点位与触发时机

| 点位 | 触发时机 | payload 语义 |
| --- | --- | --- |
| `turn_start` | 图入口、每轮开始处理前一次 | 本轮输入消息列表 |
| `model_pre` | 每次模型链调用前 | 本次将发送的消息列表 |
| `model_post` | 每次模型调用成功后（位于质量门禁之后、重试单元内） | 模型输出消息 |
| `tool_pre` | 每次工具调用前（代理解包之后、净化/脱敏/审批之前） | 工具调用请求 |
| `tool_post` | 每次工具调用后（净化链最内层） | 工具结果消息 |
| `turn_end` | 本轮走到终点时一次 | 无负载；中断与异常的轮次不触发 |

- 触发时机必须与既有进程内 hook 逐点一致，不得新增、跳过或改变触发次数。
- PTC 代码模式内的工具调用同样触发 `tool_pre` / `tool_post`，语义与普通工具调用一致。

### REQ-5 输入契约

- 每次触发向脚本 stdin 写入一个 JSON 对象，字段固定为：

```json
{
  "point": "tool_pre",
  "hook": "block-rm",
  "identity": {"agent_code": "", "session_code": "", "turn_id": ""},
  "payload": {}
}
```

- `payload` 按点位取以下形态：

| 点位 | payload |
| --- | --- |
| `turn_start` / `model_pre` | `{"messages": [{"role": "...", "content": "...", "tool_calls": [...]?, "tool_call_id": "...?", "name": "...?"}]}` |
| `model_post` | `{"message": {"role": "assistant", "content": "...", "tool_calls": [...]?}}` |
| `tool_pre` | `{"tool_call_id": "...", "name": "...", "args": {}}` |
| `tool_post` | `{"tool_call_id": "...", "name": "...", "content": "...", "status": "..."}` |
| `turn_end` | `{"finished": true}` |

- 输入中不得包含平台凭据、AK/SK、运行时配置对象与工具内部对象；工具参数按调用实际入参传递。
- 单次输入序列化后超过 256 KB 时，跳过该 hook 并记 `warning`，不截断后执行。

### REQ-6 输出契约与改写语义

- 脚本必须向 stdout 输出**单行** JSON 对象；退出码非 0、输出为空、非法 JSON、多行输出或超过 64 KB 时按 REQ-8 处理。
- 顶层 `action` 取值与语义：

| action | 适用点位 | 语义 |
| --- | --- | --- |
| `allow` | 全部 | 不干预，保持当前值继续 |
| `deny` | 全部 | 拒绝：`tool_pre` 时该工具不执行、模型收到带 `reason` 的错误工具结果；其余点位终止本轮并回传 `reason` |
| `rewrite` | 全部 | 用 `payload` 覆盖当前值：`tool_pre` 改工具入参，`tool_post` 替换工具结果，`turn_start` / `model_pre` 改消息列表，`model_post` 改模型输出 |
| `result` | 仅 `tool_pre` | 直接以 `payload.content` / `payload.status` 作为工具结果并短路，工具不执行 |
| `retry` | 仅 `model_post` | 要求重新调用模型，`reason` 进入重试异常，受既有模型重试上限约束 |

- `rewrite` 的 `payload` 必须与 REQ-5 中该点位的 payload 同构；缺字段按不干预处理并记 `warning`。
- 无法识别的 `action`、非法的 action-点位组合、`rewrite` 后 payload 不合法，一律按 REQ-8 处理（跳过该 hook，保持当前值）。
- 改写后的对象必须继续流经该调用路径上既有的校验、净化、脱敏与审批环节，不得绕过任何在本路径已生效的处理步骤。

### REQ-7 顺序、合并与短路

- 同一点位的多条工作区 hook 按配置数组顺序串行执行，后一条收到的 payload 是前一条改写后的结果。
- 任一 hook 返回 `deny` 时立即短路：同点位后续工作区 hook 不再执行，进程内处理器在该点位之后的执行按 REQ-7 的顺序规则终止。
- 同一 `tool_pre` 点位内，进程内处理器先执行、工作区 hook 后执行；`deny` 在任一层生效即短路。
- 多个 `rewrite` 叠加时以最后一条生效的结果为准，中间结果必须逐条传给下一条。

### REQ-8 失败语义（全点位 fail-open）

- 超时（按 REQ-1 的 `timeout_seconds`）、退出码非 0、stdout 非法、输出超限、脚本路径非法、工作区不可用、沙箱创建或执行失败，全部按「跳过该 hook」处理并记 `warning`；本轮继续，当前值保持跳过前的值。
- 只有脚本显式返回 `deny`（或 `model_post` 的 `retry`）才改变控制流；其余一切失败都不得中断本轮、不得中断工具调用、不得向模型透出内部错误栈。
- 同一点位累计执行时间达到 30 秒时，跳过该点位剩余工作区 hook 并记 `warning`，已完成的结果保留。

### REQ-9 可观测

- 每次执行产出且仅产出一条结构化日志，字段固定：点位、hook 名、agent/session/turn 标识、耗时、结果类别（`allow` / `deny` / `rewrite` / `result` / `retry` / `timeout` / `invalid_output` / `script_error` / `workspace_unavailable`）。
- 日志不得记录脚本内容、完整工具入参与模型消息正文；只记录摘要级信息（如消息条数、工具名、字节数）。
- 不新增 AG-UI 事件、不改事件字段、不写平台 DB、不改前端。

### REQ-10 agent 级 PV 注入

- `pv_node` 必须识别平台下发的 agent 级 PV（`type=paas-sbx-pv`、`mount_path="agent"`、`read_only=true`），写入 `state.runtime_paas_sbx_pv`，与会话 PV 并列。
- 沙箱创建时必须按 PV 记录透传 `read_only`，使工作区在沙箱内为只读挂载；`read_only` 缺失时不得默认为可写。
- 平台未下发时，允许通过环境变量 `BKAI_AGENT_HOOK_PV_ID` 指定卷 UUID 作为测试通道；该通道仅测试用，平台下发存在时以下发为准。
- agent 级 PV 与 `BKAI_AGENT_HOOKS` 相互独立：只给 PV 不给配置不启用 hook，只给配置不给 PV 按 REQ-8 跳过。

### REQ-11 零回归

- 未设置 `BKAI_AGENT_HOOKS` 时，6 个点位不得新增任何沙箱调用、日志、事件与状态键；工具集合、提示词、AG-UI 事件序列、审批链路、会话落库结果与变更前逐项一致。
- 既有进程内 `HookSet` 注入路径的签名、语义、超时与合并规则不变；`hook_handlers` 为空但配置存在时，工作区 hook 仍必须生效。
- PTC 的开关、预算、协议与事件不变；未启用 hook 的 PTC 行为逐项一致。

### REQ-12 装配期容错

- 配置解析与校验全部在装配期完成，不进入请求热路径；装配期任一 hook 校验失败只影响该条 hook。
- 装配失败不得导致 Agent 构建失败：最坏情况是本轮无工作区 hook 生效。

## 验收

- ACC-1 当未设置 `BKAI_AGENT_HOOKS` 时，系统必须不产生任何沙箱执行、不新增日志与事件，且既有 hook / PTC / 审批测试全绿。
- ACC-2 当 `BKAI_AGENT_HOOKS` 为非法 JSON 时，系统必须整份忽略该配置、记 `error` 日志，并按未配置行为完成本轮。
- ACC-3 当配置中某条 hook 的 `point` 非法时，系统必须只忽略该条并记 `warning`，其余 hook 按配置生效。
- ACC-4 当 `script` 为绝对路径或包含 `..` 时，系统必须拒绝执行该 hook 并记 `warning`，本轮其余 hook 与主链路不受影响。
- ACC-5 当 `tool_pre` hook 返回 `rewrite` 并修改 `args` 时，系统必须用改写后的入参执行该工具，且工具结果与事件中的入参与改写值一致。
- ACC-6 当 `tool_pre` hook 返回 `deny` 时，系统必须不执行该工具，并向模型返回带 `reason` 的错误工具结果。
- ACC-7 当 `tool_pre` hook 返回 `result` 时，系统必须以该内容作为工具结果，工具不执行，且不产生该工具的执行副作用。
- ACC-8 当 `tool_post` hook 返回 `rewrite` 时，系统必须用改写后的内容替换工具结果，事件序列与工具调用条数不变。
- ACC-9 当 `model_pre` hook 返回 `rewrite` 时，系统必须使本次模型调用收到改写后的消息列表，会话历史落库内容不被改写。
- ACC-10 当 `model_post` hook 返回 `rewrite` 时，系统必须把改写后的消息作为本轮模型输出；当返回 `retry` 时，系统必须触发一次模型重调，且重调次数不超过既有重试上限。
- ACC-11 当 `turn_start` hook 返回 `rewrite` 时，系统必须按改写后的消息列表开始本轮；当 `turn_end` hook 返回任意值时，系统必须忽略其返回值且不影响本轮结束结果。
- ACC-12 当同点位配置两条 hook 且第一条 `rewrite`、第二条 `deny` 时，系统必须短路为拒绝，且第二条看到的是第一条改写后的 payload。
- ACC-13 当 hook 脚本超时、退出码非 0 或输出非单行合法 JSON 时，系统必须跳过该 hook 并记 `warning`，本轮正常结束，耗时不超过配置超时加单次沙箱开销。
- ACC-14 当会话未绑定 PaaS 沙箱或工作区 PV 缺失时，系统必须跳过全部工作区 hook，每轮最多一条 `warning`，主链路行为与未配置一致。
- ACC-15 当平台下发 `mount_path="agent"` 且 `read_only=true` 的 PV 时，沙箱内 `$STORAGE_PATH/agent` 必须可见且不可写；当通过 `BKAI_AGENT_HOOK_PV_ID` 注入卷时，同一链路必须可复现。
- ACC-16 当 hook 生效时，日志必须按 REQ-9 的固定字段输出，且不含脚本内容、完整工具入参与消息正文。
- ACC-17 当 PTC 代码模式内的工具调用触发 `tool_pre` 时，系统必须按同一契约执行 hook，`deny` 以工具失败形式回到代码环境，不中断整段代码执行。
- ACC-18 端到端：自建 agent 级只读 PV、上传一份 `rewrite` 脚本与一份 `deny` 脚本、通过 `BKAI_AGENT_HOOKS` 注入配置、以 fake 模型跑一轮，必须能分别观测到改写生效与拒绝生效，且无 hook 失败导致的轮次中断。
- ACC-19 当装配期读取配置或校验 hook 抛出异常时，系统必须捕获并降级为「该条/该份 hook 不生效」，Agent 构建与其他 hook 不得因此失败。

## 边界与非功能

- 性能：仅在存在配置时产生开销，每条 hook 每次触发一次沙箱执行；单条上限为配置超时（1–30 秒，默认 5 秒），同点位累计上限 30 秒；无配置时零额外调用。
- 并发：同点位串行执行，跨点位按其自然触发顺序执行；不得因 hook 引入新的并发写入或跨轮共享状态。
- 安全：脚本只读挂载、路径白名单校验、输入不含凭据、输出不做代码执行；hook 不得读取挂载根之外的文件，不得改写工作区。
- 资源：零新增第三方依赖、零常驻进程、零新增监听端口、零新增后台线程池。
- 兼容：只对具备 PV 能力的 PaaS 沙箱生效；其余 runtime 明确跳过，不静默降级为进程内执行。
- 可观测：日志字段固定，便于按点位与 hook 名聚合；失败可区分超时、脚本错误、输出非法与工作区不可用四类。

## 开放问题与假设

已确认（本轮澄清）：

1. 能力边界取「可改写」：可改工具入参、替换工具结果、改写模型输入输出。
2. hook 脚本始终位于 `/app/.storage/agent` 下，后续由平台注入（`pv_node` 获取平台配置）；测试时可手动注入或环境变量注入。
3. 失败语义取「全点位 fail-open」：跳过并记 `warning`，只有脚本显式 `deny` 才阻断。

未经确认的假设：

- 假设 1：平台侧注入使用的变量名与本规格一致（`BKAI_AGENT_HOOKS`，测试通道 `BKAI_AGENT_HOOK_PV_ID`）；若平台已有既定名称，接入时改名即可，不影响其余需求与验收。
- 假设 2：脚本以沙箱内 `python3 <script>` 方式执行，输入输出走 `stdin` / `stdout`；脚本只用镜像内已有的解释器与标准库，本期不为 hook 安装依赖。
- 假设 3：同点位「进程内处理器先、工作区 hook 后」；如平台要求相反顺序，仅调整 REQ-7 的顺序规则，不影响其余需求。
- 假设 4：PTC 代码模式内的工具调用同样触发 `tool_pre` / `tool_post`（与今日进程内 hook 一致），因此 ACC-17 纳入验收。
- 假设 5：agent 级 PV 的只读性由 PV 记录的 `read_only` 控制，SDK 只负责透传，不额外做写保护校验。
- 假设 6：`$STORAGE_PATH` 在部署环境为 `/app/.storage`；本地与离线测试可指向任意临时目录，路径解析规则不变。
- 假设 7：hook 配置随装配期读取一次，同一轮内不感知变更；平台修改配置后需下一轮重新装配生效。
