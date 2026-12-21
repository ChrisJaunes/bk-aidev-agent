# ReAct 智能体的结构化输出

SDK 在建图时读取 `BKAI_STRUCTURED_OUTPUT`。环境变量仅作用于当前进程的根智能体。变更后需要重建图，复用已构建实例的服务需要重启。

```bash
export BKAI_STRUCTURED_OUTPUT='{
  "enabled": true,
  "json_schema": {
    "type": "object",
    "properties": {
      "summary": {"type": "string", "description": "检查结论"},
      "items": {
        "type": "array",
        "items": {
          "type": "object",
          "properties": {
            "sku": {"type": "string"},
            "count": {"type": "integer", "minimum": 0},
            "status": {"type": "string", "enum": ["available", "empty"]}
          },
          "required": ["sku", "count", "status"],
          "additionalProperties": false
        }
      }
    },
    "required": ["items"],
    "additionalProperties": false
  }
}'
```

`json_schema` 使用 JSON Schema Draft 2020-12，根类型须为 `object`。请内联声明嵌套字段，当前不接受 `$ref`、`$dynamicRef` 和 `$recursiveRef`。具体模型可能只接受其中一部分关键字。

使用 `unset BKAI_STRUCTURED_OUTPUT` 或 `{"enabled":false}` 关闭。SDK 调用方也可通过 `ModelContextSettings(structured_output={"enabled": True, "json_schema": schema})` 为单个智能体启用。显式配置优先，包括显式关闭。

## 执行与消费

- 支持函数调用的模型需要支持强制工具选择。SDK 绑定业务工具和保留工具 `submit_final_result`，只将业务调用分派给工具节点。两类调用出现在同一批次时，丢弃提前提交的结果，等待业务调用完成。已有文本 ReAct 协议通过提示词约束最终回答。
- 成功后，最终助手消息的 `content` 为序列化 JSON。AG-UI 沿用原生工具流，可能展示 `submit_final_result` 和尚未校验的参数，包括纠错前的提交。请勿把工具参数用作最终结果。助手正文与会话快照使用质量门禁处理后的消息，最终 JSON 整体发送。调用方应区分业务工具事件、审批中断和最终回答。
- 校验失败且模型还有重试预算时，SDK 携带校验错误再请求一次，纠正请求不提供业务工具。再次失败或没有重试预算时抛出 `StructuredOutputError`，AG-UI 发出 `RUN_ERROR`，错误码为 `STRUCTURED_OUTPUT_INVALID`。调用方收到错误后不应消费历史结果。
- 本地校验覆盖结构约束，不保证字段值的事实准确性。需要处理无数据的场景时，请在 Schema 中为其建模。

普通非流式调用从最后一条助手消息读取 JSON 字符串。流式调用请使用 AG-UI。旧版 StreamingProtocol 仅用于兼容已有功能，不支持结构化输出。

## 模型节点内的处理顺序

1. 原生工具模式由 ReAct Graph 在构建模型节点时追加 `submit_final_result`，不注册到 ToolNode。文本协议沿用原来的系统提示槽位，以模板变量传入 Schema。
2. `QualityGate` 分离业务调用和最终提交。最终提交由 `StructuredOutputValidator` 校验并转为 JSON 消息，`model_post` 可以读取该消息。SDK 不对 Hook 改写后的消息再次校验。若自定义 Hook 修改最终消息，应自行保证其符合 Schema。
3. Schema 纠错复用模型链的重试机制，由 `QualityGate` 限制为最多一次，计入 `MODEL_MAX_RETRIES`。纠错不会重跑上下文装配和 `model_pre`，也不会把业务调用分发给 ToolNode。`ValidatedMessage` 发送的是 `model_post` 处理后的消息。

## 测试

在 `src/agent` 目录执行以下命令。真实网关测试默认跳过，启用后使用已有 SDK 网关配置，请确保相应模型可访问。库存工具返回固定测试数据。

```bash
make test path=tests/core/graphs/react/test_structured_output.py
STRUCTURED_OUTPUT_E2E=1 make test path=tests/core/graphs/react/test_structured_output.py markers=e2e
```
