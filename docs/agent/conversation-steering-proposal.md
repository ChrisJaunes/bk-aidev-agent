# bk-aidev-agent 会话引导调研与设计方案

日期：2026-12-03。状态：待评审设计。代码基线：本地 HEAD `ab5aa0c359edb5e84b886fb657de8febb5e68353`。

更新：已基于 develop `bf56218e07ffda2368a2513f6af3c5ea2db320e2` 增补[三种消息后端方案](conversation-steering-backends.md)。首期存储选择与接收保证以补充方案为准；本文数据库收件箱设计保留为持久接收增强路线。

建议采用 **当前 run 内追加用户指令，在执行边界消费** 的 steer 机制：独立输入接口、持久化输入收件箱、单 producer 消费、LangGraph 图内提交消息、沿用现有 SSE 输出。第一版等待正在执行的模型请求或整批工具完成，不取消工具、不另起 Agent。

产品同时区分 steer、queue 和 stop。首期实现 steer 与现有 stop 的协作；queue 作为后续能力，协议预留但不以普通 chat 请求冒充。方案适用于普通 ReAct Chat，Flow、子 Agent 和外部 Agent 需分别声明能力。

## 功能语义

| 操作 | 用户意图 | 执行语义 | 示例 |
| --- | --- | --- | --- |
| Steer 引导当前任务 | 修正目标、补充信息、调整约束 | 追加到当前 run，在下一个可处理边界生效 | “先定位问题，暂时不要改代码” |
| Queue 下一项任务 | 当前目标完成后继续另一项工作 | 当前 run 结束后创建新 run | “做完后再补一份部署说明” |
| Stop 停止 | 取消当前运行 | 请求取消，不承诺回滚已发生的外部操作 | “停止执行” |
| Resume 恢复等待 | 回答问题或处理审批 | 恢复指定 interrupt | 回答 ask_user 或批准工具 |

Steer 的“已接收”表示服务端保存了输入；“已加入上下文”表示图已持久化这条输入；只有后续模型请求使用了该上下文，才说明模型有机会遵循它。三者不能只用一个“发送成功”状态表达。steer 也不保证模型一定正确遵循指令。

对于通常按请求固定输入的模型接口，框架通过下一次模型请求传入 steer，不把新文字直接塞进已经发出的 HTTP 请求。原生支持请求内 steering 的模型协议可作为后续适配能力，首期不依赖它。

## 主流 Agent 对比

产品事实与实现证据分开看：Codex 有明确协议；Claude Code 有交互和 SDK 文档；Cursor 有公开交互说明，但内部调度未开源。Pi 用作可检查的开源执行循环参考，不将其市场覆盖度等同于前三者。

| 对象 | 运行中输入如何处理 | 与当前任务的关系 | 对 bk-aidev-agent 的启示 |
| --- | --- | --- | --- |
| Codex App Server | `turn/steer`，要求 `expectedTurnId` 匹配当前 active turn；无 active turn 则失败 | 不产生新的 `turn/started`，不能借 steer 改 model、cwd、sandbox 等运行配置 | 明确目标运行标识；steer 与 start 分开；拒绝过期请求 |
| Claude Code CLI | 普通消息排队；工具执行期间的消息在工具完成后进入同一 turn；未消费消息在 turn 结束后按顺序发送 | UI 称为 queue 的普通消息，也可能实际引导当前任务 | 不能只比较按钮名称，要比较消费时机和回合归属 |
| Claude Agent SDK | streaming input 保持会话开放；工具期间发来的消息在工具完成后进入；如果 turn 先结束则新开 turn | 可合并回答前后请求；`interrupt()` 单独负责取消当前响应 | 输入流与输出流独立；结束边界策略必须明确 |
| Cursor | 公开发布说明区分执行边界引导、任务完成后排队、立即中断发送 | 通常工具调用后处理 steer；还提供独立 queue 和 interrupt 操作 | 交互应显式暴露意图；不要用“先 stop 再发送”代替默认 steer |
| Pi agent core | 独立 `steer()` 和 `followUp()`；当前代码在本批工具完成后消费 steer，Agent 本来将结束时再检查 follow-up | 执行循环有两个输入优先级 | 可参考双收件箱与结束前再次检查；不能混淆 Pi 的 turn 与项目业务 turn |

来源：[Codex App Server](https://learn.chatgpt.com/docs/app-server#steer-an-active-turn)、[Claude Code 运行中消息](https://code.claude.com/docs/en/interactive-mode#queue-messages-while-claude-works)、[Claude Agent SDK 输入](https://code.claude.com/docs/en/agent-sdk/streaming-vs-single-mode)、[Cursor 1.4 发布说明](https://cursor.com/en-US/changelog/1-4)、[Pi Agent 文档](https://github.com/badlogic/pi-mono/blob/main/packages/agent/README.md)、[Pi 执行循环](https://github.com/badlogic/pi-mono/blob/main/packages/agent/src/agent-loop.ts)。

Cursor 的 steer 依据是 2025-08-06 的公开发布说明；当前帮助页仍说明任务完成后的 queue。这里确认两种公开语义，不把旧版本快捷键或默认设置推定为所有当前客户端的统一行为。[当前 Agent 帮助](https://cursor.com/help/ai-features/agent)

Claude Code 当前文档还提供 send-now：部分可后台化工作继续运行，不能后台化的响应则中断后发送。这比普通 steer 更复杂，首期不照搬。Pi 旧版资料曾描述跳过剩余工具，当前 main 的文档与循环已采用本批工具完成后注入；本方案以当前代码为准。

共同模式是 **输入暂存 → 执行器检查 → 追加用户消息 → 下一次决策**。公开资料不足以确认闭源产品的持久化、宕机恢复和严格投递保证，因此下文这些保证是本项目的设计选择。

## 项目现状核对

| 层次 | 当前代码 | 与 steer 的关系 |
| --- | --- | --- |
| Web Chat | `src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat.py` 的 `_dispatch_chat` | 普通输入走新 Chat 调度；attach 只接入已有输出流，没有运行中输入分支 |
| Worker 调度 | `services/producer_dispatch.py` 的 `ChatDispatcher.execute` | 非 attach 会提交 Celery 任务；直接重复调用 Chat 不是 steer |
| 执行所有权 | `services/messages_handler/producer.py`、`streaming_helper.py` | 已有 producer 锁，可维持单会话执行权；还需 active run 的权威状态 |
| 跨进程通信 | `services/messages_handler/base.py` 及 Redis、RabbitMQ 实现 | 已有取消、输出和回放能力；目前接口没有 steer 收件箱契约 |
| ReAct 图 | `core/graphs/react/graph.py` 的 `_build_graph`、`_send_dispatch_route` | model → pv_node → Send 工具任务 → model；无工具时直接走结束；缺少输入消费与结束前门禁 |
| 模型状态 | `core/nodes/model/node.py` 的 `ModelState` 与 `_build_node_result` | messages 使用 `add_messages`；新指令应由节点返回写入状态，不能只改临时 prompt |
| 取消 | `services/agent/chat.py` 的 stop 与 `_stream`；`core/ag_ui/agent.py` | 已有 cancel checker 与取消终态；steer 应使用独立信号，避免误终止 run |
| 会话写入 | `services/event_handlers/base.py`、`agui_writer.py` | 已有 assistant/tool 持久化路径；新增 user 输入需保持稳定 ID 与执行顺序 |
| 前端 | `use-message-sender.ts`、`chat-business-manager.ts` | 当前 sendMessage 走 `agentModule.chat`，stopGeneration 单独停止；需要新增 steer 请求和状态合并 |
| 插件存储 | `aidev_bkplugin/models.py` | 已有 Django Checkpoint、Write 和事件模型，可新增运行控制与输入表 |

以上 SDK 路径均相对 `src/agent/aidev_agent/`，前端路径均相对 `src/frontend/ai-blueking/packages/ai-blueking/src/`。以代码为准：当前 Web 仍按 `BKAI_CHAT_USE_CELERY` 选择 Celery 或 inline，设计需覆盖两种路径，不能只依据文档假定所有请求已经强制 Celery。

当前关键缺口是 **运行控制与输入消费**，已有 SSE 输出队列不能直接当输入队列。尤其不能通过 `attach` 发送文字，也不能绕过 producer 锁再调用一次 `execute()`。

## 实现路线比对

| 路线 | 体验 | 改造与风险 | 结论 |
| --- | --- | --- | --- |
| Stop 后新开 Chat | 旧 run 取消，新 run 执行 | 看似改造少，但易丢工具状态、重复副作用，消息归属也变化 | 保留为显式操作，不作为 steer 实现 |
| 直接改数据库历史 | UI 能看到新消息 | 正在运行的图不会自动重读历史；临时 prompt、checkpoint 和 DB 可能分叉 | 不采用 |
| 单 producer 在图边界消费输入 | 保留当前任务和工具结果，边界清楚 | 需输入持久化、图节点、状态回执及收尾竞态控制 | **首期采用** |
| 取消当前模型请求并立即重规划 | 长输出时响应更快 | 需部分输出封口、未执行 tool_call 配对、供应商取消适配 | 后续按模型能力扩展 |
| 运行中直接给工具或子 Agent 发消息 | 可细粒度改变长任务 | 要求工具协议、脚本或子 Agent 配合，无法通用覆盖 | 单独设计扩展能力 |

首期与 Claude SDK、当前 Pi 的边界消费接近；运行标识约束参考 Codex；交互意图区分参考 Cursor。项目额外需要处理 Web 与 Worker 分离、租户隔离、平台会话历史与本地 checkpoint 的一致性。

## 推荐架构

```mermaid
flowchart LR
    UI[输入框 引导当前任务] --> API[Steer API 鉴权与幂等]
    API --> DB[(RunControl 与 RunInput)]
    DB --> G[当前 producer 的图内输入门禁]
    G --> CP[(LangGraph checkpoint)]
    G --> M[模型决策]
    M --> T[本批工具执行]
    T --> G
    M --> F[结束前输入门禁]
    F -->|有输入| G
    F -->|无输入 原子封闭 run| E[现有收尾与 RUN_FINISHED]
    G --> O[现有 Writer 和 SSE 输出回放]
    O --> UI
```

### 控制面与存储

SDK 定义窄接口 `RunInputStore`，由插件注入实现：提交输入、按运行领取输入、确认 checkpoint、查询状态、封闭运行。SDK 不依赖 Django；本地 SDK 可用 InMemory 实现，但仅保证单进程生命周期。

插件首期用共享 Django 数据库作为权威存储，新增两类记录：

| 记录 | 关键字段 | 约束 |
| --- | --- | --- |
| RunControl | scope、session_code、run_id、turn_id、status、input_seq、owner_token、heartbeat_at | 每个 scope/session 只有一个可接收 steer 的 active run |
| RunInput | scope、session_code、run_id、message_id、seq、content、status、checkpoint_id、error_code | scope/session/message_id 唯一；同 ID 同 payload 返回原结果，不同 payload 返回冲突 |

scope 包含 app、tenant、agent；用户身份由服务端鉴权得出。owner_token 用于拒绝失去执行权的进程更新控制记录；它不能单独保证第三方工具恰好执行一次。

API 提交输入与 run 封闭都锁定同一 RunControl 行，令“接收成功还是已结束”有明确先后顺序。producer 锁继续使用现有消息后端，运行控制记录负责指向当前 run 和输入状态，不再引入第二把覆盖整个执行期的数据库锁。数据库事务必须短，不能跨模型或工具调用。

首期在图边界查询收件箱，不增加每 token 数据库查询。可后续增加 Redis 通知以降低等待或查询成本，通知丢失不影响权威输入记录。无需为 steer 再投递一个占用 Celery 执行槽的 Agent 任务。

### 接口契约

建议新增 `POST /sessions/{session_code}/steer/`，示例为设计字段，不代表已有接口：

```json
{
  "expected_run_id": "run_123",
  "message_id": "client_generated_uuid",
  "content": "先定位问题，暂时不要修改代码"
}
```

返回 `202` 和 `{message_id, run_id, seq, status: "accepted"}`。同 ID 重试返回既有状态。提供输入状态查询与仅对 accepted 输入生效的撤回接口。首期限定文本；拒绝通过该接口修改模型、权限、Agent 版本或执行身份。

| 情形 | 行为 |
| --- | --- |
| run 不存在或已封闭 | `409 NO_ACTIVE_RUN`，不创建新 Chat |
| expected_run_id 不匹配 | `409 RUN_MISMATCH`，防止旧页面引导到新任务 |
| 审批或 ask_user 等待 | `409 RUN_WAITING`，走现有 resume 流程 |
| Flow、外部 Agent 或旧 worker 不支持 | `409 STEER_UNSUPPORTED`，前端保留 stop 和后续普通发送 |
| 越权或跨租户 | 按现有访问控制返回 403/404 |
| 收件箱限额或请求过大 | 明确返回容量错误，不假装接收成功 |

ID 映射必须在 worker 获得 producer 执行权后登记：`session_code` 是业务会话，`turn_id` 是现有 user-ai 业务轮次，`run_id` 是本次执行身份，`graph_thread_id` 是 checkpoint 的线程身份。它们不能默认相等。steer 保留当前 run 与业务 turn，另有独立 message_id；后续 queue 才创建新 turn/run。

运行从 worker 启动到实际 run_id 明确之前，前端显示“正在启动”，暂不开放 steer，避免拿 Celery task_id 代替 run_id。

### 图内消费与路由

建议增加 `input_gate`、`after_model_gate` 和 `finish_gate` 三个职责点，均由同一 producer 执行：

1. 首次模型调用前，以及整批工具合流后，`input_gate` 按 seq 领取已接收的文本，将其构造成稳定 ID 的 HumanMessage，通过节点返回更新 messages；同时提交已消费输入标识到 checkpoint。
2. 模型输出之后，`after_model_gate` 先检查新 steer，再决定执行工具还是准备结束。首期不抢占正在运行的模型请求。
3. 如果模型返回 tool_calls 且此时有 steer，整批尚未派发的调用不执行，为每个调用生成明确的“因用户引导未执行”ToolMessage，保留原 tool_call_id，然后追加 HumanMessage 并重新进入 model。
4. 如果当前已经进入 Send 工具批次，等待整批合流，保留所有真实结果，再消费 steer。首期不取消其中任意一个已派发工具。
5. 无 tool_calls 的模型响应也必须经过 `finish_gate`；有输入则追加后回 model，无输入则在 RunControl 行锁下将 run 置为 closing，禁止继续接收 steer，再进入 turn_end、memory_complete 等现有收尾路径。

“不执行尚未派发工具”的判定以 after_model_gate 的调度边界为准。在边界检查后才到达的 steer 可以留到这批工具结束；不声称从 API 接收时刻起绝不会开始任何旧工具。若需要这种更强约束，必须增加工具派发授权和逐项状态管理。

`input_gate` 必须汇聚在主图上，不能放进每个 Send 工具任务，否则同一条 steer 可能被多次领取。工具批次的同步合流、resume 后路由及去重需用当前 LangGraph 版本验证。

纯文本旧回答可能已经部分展示。出现新 steer 后应将后续回复显示为新的 assistant 消息段，保留已展示文字，不删除历史。steer 本身不额外发送 RUN_STARTED 或 RUN_FINISHED，最终仍由当前 run 完整收尾。

### 接收状态与一致性

建议输入状态为 `accepted → claimed → applied`，分支终态为 `withdrawn / cancelled / failed`。其中 applied 仅表示 **已进入持久化图状态**，界面文案使用“已加入上下文”，不使用“已按要求完成”。

处理顺序为：持久化 accepted → producer 领取 → 图节点返回 HumanMessage 与 input ID → checkpoint 成功 → 确认 applied → 发送状态事件。确认依赖 checkpoint 成功点，不能在节点刚返回或 LLM 刚开始时提前确认。具体接入 checkpointer 提交回调或在下一串行节点核验，需要做小型验证。

插件 DB、平台会话 API 与 checkpoint 不保证同一事务。采用稳定 message_id、checkpoint 中的 applied input IDs 与幂等写入进行对账：

- accepted 输入保存在收件箱，未消费前不伪装成模型已经读过的普通历史。
- user 会话记录投影由当前 producer 按执行顺序写入；使用 message_id 幂等 upsert，避免 API 重试产生两条。
- 若平台写入与 checkpoint 发生部分成功，恢复时先查 input ID 是否已存在于 checkpoint，再补写确认或会话投影，禁止直接重新注入。
- 必须核验平台会话写入是否支持稳定 ID upsert；若不支持，这是正式上线前的必要配套接口，不能用“写入大概率只发生一次”替代。
- SSE 作为通知，不作为持久化真相。状态更新后通知失败，重连通过查询与回放恢复；历史快照不能把尚待消费的输入误当作新轮次重放。

首期不自动接管崩溃 worker 的工具执行。运行失联后将其标记 interrupted/failed，对 claimed 输入根据 checkpoint 对账；未进入 checkpoint 的输入显式标记 failed，用户可重新发送到后续 run。输入可追踪不等于工具副作用 exactly-once。

## 前端交互与事件

运行时输入框保持可编辑，主操作为“引导当前任务”，同时保留“停止”。后续增加“任务结束后发送”，不要用自动意图识别替代用户选择。

建议新增 AG-UI `CUSTOM` 事件名 `run_input_status`，payload 包含 run_id、message_id、seq、status、reason；这是项目扩展，不宣称是 AG-UI 标准事件。事件走当前输出流，不重新建立另一条生成 SSE。

输入卡片依次显示“已接收，等待当前步骤完成”“已加入上下文”，异常时显示“本次未生效”及原因。accepted 可以撤回；claimed 后撤回返回冲突，可以再发一条修正指令。steer 的 HTTP 响应不得把全局 isGenerating 改为 false。

同批边界前到达的多个 steer 按 seq 一次性加入上下文，保留每条消息 ID。不丢弃前面的消息，也不要求为每条 steer 单独调用一次模型。例如“改用 A”“还是用 B”都入账，由消息顺序表达后一次修正。

前端支持多标签页：run_id 与状态来自服务端；按 message_id 合并 HTTP 接收回执、SSE 事件和恢复查询，不重复气泡。用户已切换会话时，旧请求回包只能更新旧会话。

## 边界场景

| 场景 | 首期处理 |
| --- | --- |
| 模型正在长时间思考或输出 | 保存输入，等待模型请求结束；UI 明示等待当前步骤 |
| 模型输出了工具调用，尚未分派 | 在 after_model_gate 跳过该批，补齐未执行工具结果后重规划 |
| 多个工具正在并行执行 | 等所有已派发工具完成；不伪造取消结果 |
| PTC execute_python 正在执行脚本 | 视为一个长工具调用；不声称能修改脚本内部控制流或内部工具调用 |
| 子 Agent 正在运行 | 首期只作用于父 Agent 下一次决策，不自动向子会话广播 |
| steer 与自然结束并发 | 行锁决定 accepted 或 409；closing 后拒绝新输入，绝不静默转下一 run |
| steer 与 stop 并发 | stop 将 run 封为 stopping；未 applied 输入置 cancelled；已 applied 保留事实但不保证继续推理 |
| Web SSE 断开 | worker 按既有策略继续；输入状态可查询，输出按既有 attach 回放 |
| 消费后立刻 worker 崩溃 | 依据 checkpoint 对账，不能仅以收件箱状态推断模型是否已读 |
| 正在审批或 ask_user | 禁用 steer，继续现有 interrupt/resume 语义 |
| 同步调用 | 同样登记 run、消费图内输入；发起同步请求的调用方之外，可通过授权接口提交 steer |

steer 改变的是后续 Agent 决策，不撤销已执行的数据库修改、文件修改或部署动作。用户要求立即停止长任务时使用 stop；进一步的工具取消能力需单独验证。

## 改造范围与交付顺序

| 阶段 | 交付内容 | 完成条件 |
| --- | --- | --- |
| P0 机制验证 | active run ID 映射、工具批次合流、checkpoint 确认点、平台 user 消息 upsert | 三种边界都能正确写入 HumanMessage；不会孤立 tool_call 或重复投影 |
| P1 后端最小闭环 | RunInputStore、插件表与迁移、steer/查询接口、图内门禁、stop 协作 | Celery 和 inline 都保持单 producer，结束竞态可确定返回，输入不静默丢失 |
| P1 前端接入 | 独立 steer 请求、输入状态卡片、run ID 校验、多窗口恢复 | 不打断原 SSE，不提前结束生成态，等待工具时显示真实状态 |
| P2 体验与扩展 | 撤回、队列、按能力抢占模型请求、子 Agent 引导 | 每项独立声明能力与失败语义，不改变首期通用契约 |

建议新增 SDK `core/steering/` 存放协议、状态与图节点；插件新增 `services/run_input.py`、相应 view 和 models；现有 ChatDispatcher/worker 在启动、终止与异常出口登记 RunControl；前端在 chat-helper HTTP 层和业务 manager 增加 `steerMessage`，避免复用 `sendMessage` 的新 Chat 行为。

功能以 Agent 能力开关灰度。新 Web 遇到旧 worker 应返回 unsupported，不能接收后无人消费。已有 Agent 未启用时保持原图结构；Flow 与自定义图需显式接入输入门禁后才宣告支持。停用功能时先拒绝新增输入，再让已接收输入进入可查询终态。

## 验收与观测

核心测试应覆盖行为和竞态，而非只覆盖接口返回：

1. 工具阻塞期间发送 steer，不启动第二个 Agent；工具真实完成后，下次模型请求包含 steer，原 run_id 不变。
2. 模型生成工具调用期间发送 steer，after_model_gate 不派发旧工具，tool_call/result 配对完整。
3. 无工具最终回答与 steer 并发，输入要么在当前 run 消费，要么收到 409，不能 accepted 后静默遗失。
4. HTTP 同 ID 重试、重复 SSE、多个标签页，不产生重复输入；不同 payload 复用 ID 返回冲突。
5. checkpoint 写入、平台历史投影、状态确认三个位置分别故障，对账后既不重复注入，也不虚报 applied。
6. 并行工具、ask_user、审批、stop、PTC 长调用与旧 worker 的组合符合边界表。

记录 accepted、checkpoint-applied、首次模型消费的时间点，观测接收到加入上下文的 P50/P95、等待原因、失败率、重复请求数与每个 run 的 steer 数。区分工具剩余执行时间与控制通道延迟，首期不承诺不受长工具影响的固定生效时延。

工程评审应优先确认四件事：run/turn ID 映射；平台消息 upsert 能力；checkpoint 提交确认点；主图工具合流后的门禁位置。这四项确认后，P1 可以拆成 SDK、插件和前端三个清晰改造面。
