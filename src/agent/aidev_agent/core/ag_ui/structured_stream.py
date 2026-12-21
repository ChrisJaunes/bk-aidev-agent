"""从结构化候选响应中提取业务工具分片。两个流协议共享相同的过滤边界。"""

from collections.abc import Iterator

from langchain_core.messages import AIMessageChunk

from aidev_agent.core.tools.structured_output import SUBMIT


class BusinessToolStream:
    def __init__(self):
        # 后续参数分片通常只有 index，没有 name 和 id。
        self.calls: dict[str, dict[int | None, str]] = {}

    def chunks(self, event: dict) -> Iterator[AIMessageChunk]:
        run_id = event.get("run_id")
        if event["event"] == "on_chat_model_end":
            self.calls.pop(run_id, None)
            return
        if event["event"] != "on_chat_model_stream" or event.get("metadata", {}).get("structured_output_repair"):
            return
        chunk = event["data"]["chunk"]
        for delta in getattr(chunk, "tool_call_chunks", ()):
            calls = self.calls.setdefault(run_id, {})
            index = delta.get("index")
            name, call_id = delta.get("name"), delta.get("id")
            if name:
                calls.pop(index, None)
                if not call_id or name == SUBMIT:
                    continue
                calls[index] = call_id
            if index not in calls or (call_id and call_id != calls[index]):
                continue
            # 创建独立分片，避免 raw_event 携带同帧的提交参数、正文或 provider 原始字段。
            yield AIMessageChunk(id=chunk.id, content="", tool_call_chunks=[{**delta, "id": calls[index]}])
