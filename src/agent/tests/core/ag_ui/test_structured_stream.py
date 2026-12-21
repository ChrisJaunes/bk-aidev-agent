from ag_ui.core import EventType
from langchain_core.messages import AIMessage, AIMessageChunk

from aidev_agent.core.ag_ui.agent import LangGraphAgent
from aidev_agent.core.ag_ui.types import STRUCTURED_CANDIDATE_TAG, CustomEventNames
from aidev_agent.core.tools.structured_output import SUBMIT
from aidev_agent.packages.langgraph.streaming.streaming_protocol import BkAiStreamingProtocol


def frame(*parts, repair=False):
    chunk = AIMessageChunk(
        id="msg",
        content="unvalidated",
        tool_call_chunks=[dict(index=index, name=name, id=ident, args=args) for index, name, ident, args in parts],
    )
    return dict(
        event="on_chat_model_stream",
        run_id="llm",
        tags=[STRUCTURED_CANDIDATE_TAG],
        metadata={"structured_output_repair": repair},
        data={"chunk": chunk},
    )


async def feed(agent, event):
    return [ev async for ev in agent._handle_single_event(event, {})]


class TestBusinessToolStream:
    async def test_live_deltas_before_model_end(self):
        agent = LangGraphAgent(name="test", graph=None)
        agent.active_run = {"id": "run"}
        start = frame((0, "lookup", "id1", ""), (1, SUBMIT, "id2", '{"secret":'))
        events = await feed(agent, start)
        assert [e.type for e in events] == [EventType.TOOL_CALL_START]
        assert await feed(agent, frame((1, None, None, "42}"))) == []
        for arg in ('{"sku":', '"AX7"}'):
            (part,) = await feed(agent, frame((0, None, None, arg)))
            assert (part.type, part.tool_call_id, part.delta) == (EventType.TOOL_CALL_ARGS, "id1", arg)
        assert "secret" not in str(events[0].raw_event)
        end = dict(start, event="on_chat_model_end", data={"output": AIMessage(content="unvalidated")})
        assert [e.type for e in await feed(agent, end)] == [EventType.TOOL_CALL_END]
        output = AIMessage(content="", id="msg", tool_calls=[dict(id="id1", name="lookup", args={"sku": "AX7"})])
        final = dict(event="on_custom_event", metadata={}, name=CustomEventNames.ValidatedMessage, data=output)
        assert [e.type for e in await feed(agent, final)] == [EventType.CUSTOM]

    async def test_interleaved_business_calls(self):
        agent = LangGraphAgent(name="test", graph=None)
        agent.active_run = {"id": "run"}
        start = frame((0, "one", "a", ""), (1, "two", "b", ""), (2, SUBMIT, "hidden", ""))
        assert [ev.tool_call_id for ev in await feed(agent, start)] == ["a", "b"]
        args = frame((1, None, None, "B"), (2, None, None, "secret"), (0, None, None, "A"))
        assert [(ev.tool_call_id, ev.delta) for ev in await feed(agent, args)] == [("b", "B"), ("a", "A")]
        end = dict(start, event="on_chat_model_end", data={})
        assert [ev.tool_call_id for ev in await feed(agent, end)] == ["a", "b"]
        assert not agent.messages_in_process

    async def test_no_draft_or_repair_tools(self):
        agent = LangGraphAgent(name="test", graph=None)
        agent.active_run = {"id": "run"}
        assert not await feed(agent, frame())
        assert not await feed(agent, frame((0, "lookup", "id1", "{}"), repair=True))
        assert not await feed(agent, frame((0, SUBMIT, "id2", "")))
        assert not await feed(agent, frame((0, None, None, '{"secret":42}')))

    def test_legacy_stream(self):
        protocol = BkAiStreamingProtocol()
        start = frame((0, "lookup", "id1", ""), (1, SUBMIT, "id2", "secret"))
        assert "lookup" in str(list(protocol.process_event(start)))
        assert not list(protocol.process_event(frame((1, None, None, "42}"))))
        parts = list(protocol.process_event(frame((0, None, None, '{"sku":'))))
        assert parts[-1]["content"] == '{"sku":'
        assert "secret" not in protocol.final_result and "unvalidated" not in protocol.final_result
