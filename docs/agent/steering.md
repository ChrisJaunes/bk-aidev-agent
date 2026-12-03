# 会话引导使用与实现

普通 ReAct 流式 Chat 支持在当前运行中追加纯文本指令。运行在模型调用前、模型返回后和工具批次合流后读取输入；已派发的工具会继续执行，不会因 steer 被取消。前端输入框在运行就绪后显示“引导”，同时保留停止操作。

## 接口

监听当前 SSE 中的 `CUSTOM` 事件 `run_input_status`：

```json
{
  "type": "CUSTOM",
  "name": "run_input_status",
  "value": {
    "status": "ready",
    "run_id": "current-run-id",
    "generation": "current-producer-generation"
  }
}
```

收到 ready 后向现有插件 API 前缀下的 `session/{session_code}/steer/` 发送 POST：

```json
{
  "expected_run_id": "current-run-id",
  "generation": "current-producer-generation",
  "message_id": "client-generated-uuid",
  "content": "先定位问题，暂时不要修改代码"
}
```

generation 每次 producer 执行重新生成，避免同一逻辑 run 重试时接收迟到消息。客户端不自行构造队列名。API 先检查当前用户的会话访问权限，不调用 ChatDispatcher 或创建新任务。

返回 202 时，InMemory 的 status 为 received；RabbitMQ 和 Redis 为 published。它们都不表示已经加入图状态。图应用后，原 SSE 返回同名 CUSTOM 事件，status 为 applied，包含原 input_id、服务端消息 message_id、run_id 和 content。前端按 input_id 合并乐观消息，并显示“引导已加入上下文”。

原 SSE 保持首帧 MESSAGES_SNAPSHOT、第二帧 RUN_STARTED 的顺序，ready 在 RUN_STARTED 及已有 MCP 拉取失败通知之后发送。steer 不增加 RUN_STARTED。

消息 ID、run ID、generation 各不超过 128 字符，文本不为空且不超过 16000 字符，每个运行最多接收 128 个不同输入。重复 input ID 和相同内容去重；InMemory、Redis 可在提交时返回内容冲突，RabbitMQ 在读取时去重并丢弃不匹配或冲突输入，因此发布成功不保证运行侧接收成功。

参数错误返回 400，已关闭或运行不匹配返回 409；传输结果无法确认返回 503。RabbitMQ 的 broker 发布与 Agent 关闭无法构成业务原子事务，迟到发布可能仅得到 published 而没有 applied。运行结束后，前端将未收到 applied 的输入显示为“未确认生效”。网络错误后重发相同文本时，前端在同一运行内复用输入 ID；已经 applied 的消息不会因迟到的 HTTP 错误再次显示失败。

## 后端适配

可选能力协议 `RunControlChannel` 位于 `services/messages_handler/control.py`，包含 open_control、publish_control、drain_control、release_control。未实现该能力的自定义 handler 不启用运行中输入。

| 后端 | 输入实现 | 生命周期 |
| --- | --- | --- |
| InMemory | 独立 deque、运行注册表与本地 producer 互斥 | 仅同进程；在同一锁内入队和关闭 |
| RabbitMQ | 复用 producer exclusive queue；持有连接的读取 channel 执行 basic_get | 与 producer 心跳、释放共用 I/O 锁；使用后关闭 channel |
| Redis | 独立 run 输入 Stream、去重 hash、控制运行 key；Lua 校验租约与运行并操作 | 沿用 session hash tag；控制键随 producer 租约续期，关闭时停止接受输入 |

Redis 在领取时删除 Stream 项，将后续应用交给当前 producer，不实现宕机重投。RabbitMQ 同样在读取时 ACK。两者是实时运行控制通道，不承诺收到输入后跨 worker 崩溃恢复。当前实现不增加数据库收件箱表。

输出继续使用原 handler；RabbitMQ 和 Redis 支持按游标多端回放，InMemory 仍是单消费者抢占。输入与输出不共用数据容器。stop 保持既有独立取消路径。

## 图与会话持久化

启用 steer 的 ReAct 图增加 input_gate、after_model_gate、steer_notify。输入由主图单点应用，不由并行工具任务或传输回调修改状态。

模型生成工具调用后，如果 after_model_gate 读取到新 steer，会为尚未派发的调用补齐“因用户引导未执行”的 ToolMessage，再追加 HumanMessage 并重新调用模型。已派发的工具批次则完整合流后再注入。稳定的 HumanMessage ID 由 run_id 和输入 message_id 派生，避免直接采用用户可指定的历史消息 ID。

启用输入通道的 AG-UI 运行使用 sync checkpoint durability；steer_notify 在输入门禁的 checkpoint 完成后发送 applied。平台 session writer 随该事件投影一条当前业务 turn 内的 user 消息；工具跳过结果复用既有工具结果事件路径。未启用 steer 的图保留原拓扑，AG-UI 保留 exit durability。

SDK 普通流式 Chat 默认启用，可用 `ExecuteKwargs(enable_steering=False)` 关闭。单独构造 ReActAgentBuilder 时，使用 `AgentExecutorKwargs(enable_steering=True)` 并由宿主注入运行控制上下文；仅启用图节点不自动启动输入接收。

首期不支持同步 Chat、legacy streaming、Flow、自定义未适配图、审批和 ask_user 恢复中的 steer；不会向子 Agent 广播，也不能修改正在执行的 PTC 脚本。没有 ready 事件时，客户端不应发送 steer。附件、资源标签和快捷指令继续在任务结束后作为普通新消息发送。

## 验证边界

单元和图集成测试覆盖：并行工具合流、模型返回后跳过旧调用、长工具期间输入、当前 run 不重启、真实模型输入装配、user 消息投影、重试去重、结束竞争和租约失效。Redis 脚本测试使用支持 Lua 的 fakeredis；RabbitMQ 输入读取用连接 mock 验证，真实 broker 的连接与跨进程验证仍需部署环境完成。
