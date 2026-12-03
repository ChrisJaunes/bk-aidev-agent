# 会话引导的三种消息后端方案

日期：2026-12-03。代码基线：develop `bf56218e07ffda2368a2513f6af3c5ea2db320e2`。

实现说明与实际接口见[会话引导使用与实现](steering.md)。下文保留评审时的方案比较；当前 Redis 在领取时删除输入，不实现消费与应用双游标恢复。

本补充方案将首期选择调整为后端输入通道，替代原方案中默认新增 Django 收件箱表的建议。原方案的图内消费、工具配对和执行边界设计继续适用；其中数据库事务、持久接收和宕机恢复保证只属于可选增强方案，不是本方案的默认承诺。

## 当前实现

`services/messages_handler/factory.py` 支持 InMemory、RabbitMQ、Redis 三种类型。RabbitMQ 还根据配置选择普通 AMQP 队列实现或 RabbitMQ Stream 实现；两条路径都需覆盖。

| 后端 | 当前执行所有权 | 当前输出 | 输入通道现状 |
| --- | --- | --- | --- |
| InMemory | 没有 RabbitMQ 式独占队列；BaseMessageQueueHandler 的 producer 默认接口不提供互斥 | 内存主队列和已读缓存；SingleProcessMixin 管理单消费者抢占 | 无 steer inbox |
| RabbitMQ | dedicated connection 持有 exclusive queue，队列仅作 producer 锁 | 普通队列非破坏性回放，或原生 RabbitMQ Stream offset 回放 | 独占队列没有消息读取逻辑 |
| Redis | SET NX PX token 租约锁，守护线程续租，按 token 释放 | Redis Stream 按 cursor 独立回放 | 锁是字符串 key，不能直接向锁追加输入 |

因此不能将三个实现都描述为“一个输入独占队列加一个输出队列”。这是新增功能的逻辑模型，并非现有物理资源布局。尤其 InMemory 当前也不具备与另外两者相同的多端输出回放保证。

普通 Chat 默认经 Celery 提交，仍保留 `BKAI_CHAT_USE_CELERY=False` 的 inline 分支。Celery 路径拒绝 InMemory；单进程 Web/Agent 同进程的用法才适合内存输入通道。attach 只读取已有输出，不提交 Agent 任务。

## 统一接口

建议定义可选 `RunControlChannel` 能力，默认实现明确返回 unsupported，不能给未适配后端提供看似成功的空实现。统一语义，允许后端物理资源不同。

```text
open_run(scope, session, run_id, owner_token) -> route
publish_control(route, message_id, content) -> published
drain_control(route, owner_token, limit) -> messages
close_run(route, owner_token) -> pending_or_closed
```

这里是设计职责，不是最终 Python 签名。route 必须包含 run_id 和唯一 generation；整个 scope 包括应用、租户、Agent、会话，路由由服务端创建，不能让浏览器自行指定 broker queue/key。

通用处理顺序：Web 鉴权 → 发布 steer → 当前 producer 收入 inbox → 图在边界写入 HumanMessage → checkpoint 提交后输出 applied 事件。steer 不再提交一个 Celery Agent 任务，现有输出接口继续负责通知。

状态至少区分 published、received、applied。published 仅说明传输已提交；received 说明当前运行已接收；applied 说明已加入持久化图状态，不保证任务按要求完成。对于没有持久 checkpoint 的 SDK 用法，applied 只能表示已加入本次图状态，不能对外声称已持久化。

## InMemory 实现

使用独立的 `(scope, session, run_id, generation) → deque`，由 threading.Lock 保护。入队、目标 run 检查、message_id 去重、关闭运行都在同一临界区完成；模型或工具执行期间不持锁。

输入门禁非阻塞批量读取。若需要提前唤醒等待，可增加 Event/Condition，首期无需为每个 run 新建读取线程。输入不复用输出主队列或已读缓存，否则 Web 与 Agent 会竞争消费同一条消息。

首期还要补齐本地 run 注册互斥，防止两个执行入口同时注册同一个 session 的 active run。不能把 SingleProcessMixin 的“输出消费者抢占”当作 producer 执行互斥。

实现难度低，主要测试是并发发布/关闭、重复 message_id、会话切换与资源清理。进程退出后消息消失；多进程 HTTP 请求即使 session_code 相同也不共享内存。后者必须明确拒绝或使用外部后端，不靠负载均衡碰运气。

## RabbitMQ 实现

### 复用现有独占队列

可以把 producer 独占队列扩展为控制输入队列。当前连接持有它，但声明后关闭 channel；需新增由该 dedicated connection 创建的读取 channel，并在其 I/O 调度路径读取消息。

Web 通过 exchange 发布，不尝试声明或被动探测该 exclusive queue。发布侧使用 mandatory 和 publisher confirms，识别无路由及发布失败；消费侧校验 generation/run_id，错误目标不能应用到当前图。

当前 `aidev_agent.producer_lock.<session>` 同时承担固定会话锁名称。若复用它，下一 run 会再次使用同名队列，所以即使 broker 确认路由成功，也必须以消息里的 run_id/generation 拒绝旧消息。不能只凭队列名认定消息属于当前运行。

建议先做执行边界非阻塞读取，不在每个 run 增加一个永久消费线程；或者让现有 I/O 调度读取并转存本地 inbox。两者择一，避免 Pika connection 被图线程与心跳线程并发调用。若使用 basic_consume，回调只能入本地 inbox，不直接运行 LangGraph。

若领取时立即 ACK，消息可靠性只到本地 inbox，worker 崩溃后会丢失。若延迟到 applied 再 ACK，连接死亡仍会删除 exclusive queue，无法因此获得崩溃恢复保证；还需评估工具长时间运行造成的未确认消息超时。首期更适合先读取到本地 inbox 并明确其实时语义，而非宣传持久投递。

实现难度中高，主要在 dedicated connection/channel 生命周期、心跳互斥、发布回执、关闭竞态，以及普通 RabbitMQ 与 RabbitMQ Stream 两个实现的回归。Stream 输出可以继续用原生协议；控制输入依然用已有 AMQP 连接。

### 独立输入队列备选

如果复用锁连接使线程管理过于复杂，可以保留锁队列，另外建立 run 级输入队列。这样消费异常与锁连接解耦，但新增资源和清理逻辑。使用持久队列只能提高传输保留能力；是否恢复原 run、是否重做工具仍需单独设计。

exclusive 的“仅所属连接读取”允许其他连接发布，官方 RPC 示例采用相同方式。exclusive queue 随所属连接消失，不等同于持久收件箱。[RabbitMQ RPC 示例](https://www.rabbitmq.com/tutorials/tutorial-six-python)、[队列生命周期](https://www.rabbitmq.com/docs/queues#exclusive-client-connection-specific-queues)

## Redis 实现

保留现有 producer_lock 字符串 key，不改变其数据类型、续租和释放脚本。新增同一 session hash tag 下的 run 控制元数据、输入数据与去重记录。

首期建议用 run 级 Stream 保存文本控制输入，由唯一 producer 按游标读取，不用 consumer group。因为默认不做运行接管，consumer group 的 pending/claim 管理不会带来必要收益；后续恢复能力再独立设计。

发布使用短 Lua 脚本完成：检查 producer token、active run、accepting 状态 → message_id 去重 → XADD 输入。关闭也用脚本检查未读输入；无未读输入才从 accepting 切到 closing。run 元数据、输入 Stream、游标与去重键必须位于同一 Redis Cluster slot。

输入游标需区分“已取到本地 inbox”和“已应用于图状态”，不能读取后立即把 applied 游标推进。租约丢失后旧 producer 禁止继续领取和确认；图执行边界同时检查执行权，但不声称可以撤回已经开始的外部工具操作。

Stream 与去重键设置有界保留期。运行期间应续期，不能在长工具调用期间误过期；关闭后按约定保留状态以供查询。Redis 服务端持久化和复制配置决定 broker 故障后的数据保留，使用 Stream 本身不等于绝对不丢消息。

实现难度中等。相较 RabbitMQ，原子发布/关闭更容易表达，也不需要独占连接；主要成本是 Lua、TTL、游标、租约失效和故障处理。复用现有输出 Stream 客户端即可，但输入输出使用不同 key，不能把用户指令混入 SSE 输出事件。

## 三种后端比较

| 维度 | InMemory | RabbitMQ 复用独占队列 | Redis run 输入 Stream |
| --- | --- | --- | --- |
| 新增物理存储 | 内存 deque 与注册表 | 复用锁队列，新增读取 channel | 新增 Stream 和控制键 |
| 实现难度 | 低 | 中高 | 中 |
| 跨进程 | 不支持 | 支持 | 支持 |
| 接收与关闭的原子性 | 同一 threading.Lock 容易实现 | 发布确认不能直接提供业务原子接收 | Lua 可原子检查并写入 |
| worker 崩溃后的输入 | 消失 | 独占队列消失 | 可保留至 TTL；默认不自动应用到下一 run |
| 投递结果 | 同进程可立即确认 received | 需分 published 与运行侧 received | 可原子确认入队；applied 仍需运行侧确认 |
| 最主要风险 | 错误用于多进程 | I/O 所有权和结束时未确认输入 | 租约、TTL、游标与去重一致性 |

三种后端统一的最低保证是：输入只针对指定 run；生效才发 applied；没有运行侧确认则不显示已生效；不自动转给后续 run。跨进程的严格持久接收作为另一个能力声明，不能从 InMemory 或 exclusive queue 推导出来。

RabbitMQ 发布与结束并发时，publisher confirm 无法保证 Agent 一定接收。运行进入 closing 前停止业务接收并处理已接收 inbox；晚到消息返回 rejected，连接断开等无法确认情况返回 unknown。客户端查询状态或用相同 message_id 重试。若要求所有 accepted 都可跨宕机对账，应升级为持久收件箱方案，而非只增加一个 ACK。

## 推荐落地顺序

先实现统一消息、run 注册与图门禁，用 InMemory 验证会话引导，不改变现有输出协议。然后实现 Redis 的原子入队和关闭，以及 RabbitMQ 的 exclusive queue 输入读取，两种外部后端都必须经过跨进程验证后才宣告支持。

首期保留 stop 的现有快速取消路径，不立即把 stop 改成与 steer 共用的普通 FIFO 消息，否则可能被待处理 steer 或长步骤阻挡。控制通道可预留消息类型，但统一停机机制另行评审。

验收重点：一个 run 始终只有一个输入应用者；运行中多次 steer 顺序确定且去重；无工具回答结束前不漏查；并行工具批次后才注入；长 PTC 不被描述成可实时改脚本；关闭、断线、租约过期时有明确 received/applied/unknown 结果。

代码依据位于 `src/agent/aidev_agent/services/messages_handler/` 下的 `factory.py`、`base.py`、`in_memory.py`、`single_process_mixin.py`、`rabbitmq.py`、`rabbitmq_stream.py`、`redis.py`；任务入口位于 `src/plugins/aidev_bkplugin/aidev_bkplugin/views/chat.py`。本次为设计比较，未实现 steer 或运行集成测试。
