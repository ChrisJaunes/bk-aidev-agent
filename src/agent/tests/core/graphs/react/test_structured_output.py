import json
import os

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from aidev_agent.core.ag_ui.aidev_agent import AidevAGUIAgent
from aidev_agent.core.ag_ui.types import AgentInput, SessionPersistenceEventNames
from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.hook import HookPoint, HookSet
from aidev_agent.core.tools.structured_output import SUBMIT
from aidev_agent.exceptions import StructuredOutputError
from aidev_agent.packages.langchain_core.models.llm_gateway import ChatModel
from aidev_agent.pydantic_models import AgentExecutorKwargs, ModelContextSettings, SecuritySettings

SCHEMA = {
    "type": "object",
    "required": ["items"],
    "additionalProperties": False,
    "properties": {
        "items": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["sku", "count", "status"],
                "additionalProperties": False,
                "properties": {
                    "sku": {"type": "string"},
                    "count": {"type": "integer"},
                    "status": {"type": "string", "enum": ["available", "empty"]},
                },
            },
        }
    },
}
EXPECTED = {"items": [{"sku": "AX7", "count": 37, "status": "available"}]}
QUESTION = "请调用 lookup_stock 查询 AX7 库存，正数为 available，否则 empty。"


class FakeModel(FakeMessagesListChatModel):
    model_name: str = "test"

    def bind_tools(self, tools, **kwargs):
        return self


def call(name, args):
    return {"name": name, "id": f"call_{name}", "args": args}


def build(model, seen, enabled=None, *, hooks=None, agent_type=None):
    @tool
    def lookup_stock(sku: str) -> str:
        """Look up inventory by SKU."""
        seen.append(sku)
        return '{"count":37}'

    options = ModelContextSettings(
        llm_code_agent_type=agent_type,
        structured_output={"enabled": enabled, "json_schema": SCHEMA} if enabled is not None else None,
    )
    builder = ReActAgentBuilder().set_bkai_options(
        AgentExecutorKwargs(security_settings=SecuritySettings(), model_context_options=options)
    )
    builder.set_hook_handlers(hooks)
    graph, cfg = builder.set_llm(model).set_tools([lookup_stock]).set_checkpointer(InMemorySaver()).build()
    cfg["recursion_limit"] = 10
    cfg["configurable"]["thread_id"] = "stock"
    return graph, cfg


async def collect(model, seen):
    graph, cfg = build(model, seen)
    persisted = []
    agent = AidevAGUIAgent(name="stock", graph=graph, config=cfg, event_handler=persisted.append)
    request = AgentInput(
        thread_id="stock",
        run_id="stock",
        state={},
        messages=[],
        stream_input={"messages": [HumanMessage(content=QUESTION)]},
    )
    events = [json.loads(chunk.removeprefix("data:").strip()) async for chunk in agent.run(request)]
    writes = [e.value for e in persisted if getattr(e, "name", "") == SessionPersistenceEventNames.ChatModelEnd.value]
    return events, graph, cfg, writes


async def stream(model, seen):
    events, graph, cfg, writes = await collect(model, seen)
    assert not [e.get("message") for e in events if e["type"] == "RUN_ERROR"]
    assert events[-1]["type"] == "RUN_FINISHED"
    names = [e["toolCallName"] for e in events if e["type"] == "TOOL_CALL_START"]
    assert [name for name in names if name != SUBMIT] == ["lookup_stock"]
    assert seen == ["AX7"]
    assert len(writes) == 2
    assert json.loads(writes[-1]["content"]) == EXPECTED
    assert SUBMIT not in str(writes)
    assert [json.loads(e["delta"]) for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"] == [EXPECTED]
    state = await graph.aget_state(cfg)
    assert "structured_response" not in state.values
    assert json.loads(state.values["messages"][-1].content) == EXPECTED


class TestStructuredOutput:
    @pytest.fixture(autouse=True)
    def config(self, monkeypatch):
        monkeypatch.setenv("BKAI_STRUCTURED_OUTPUT", json.dumps({"enabled": True, "json_schema": SCHEMA}))

    async def test_native_tool_stream(self):
        class StreamingModel(FakeModel):
            async def _astream(self, messages, **kwargs):
                final = isinstance(messages[-1], ToolMessage)
                name = SUBMIT if final else "lookup_stock"
                args = json.dumps(EXPECTED if final else {"sku": "AX7"})
                for i, part in enumerate((args[:4], args[4:])):
                    delta = dict(name=None if i else name, id=None if i else f"call_{name}", index=0, args=part)
                    yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[delta]))

        events, _, _, writes = await collect(StreamingModel(responses=[]), [])
        assert events[-1]["type"] == "RUN_FINISHED"
        assert [e["toolCallName"] for e in events if e["type"] == "TOOL_CALL_START"] == ["lookup_stock", SUBMIT]
        args = [e["delta"] for e in events if e["type"] == "TOOL_CALL_ARGS" and e["toolCallId"] == "call_lookup_stock"]
        assert len(args) == 2 and json.loads("".join(args)) == {"sku": "AX7"}
        assert [json.loads(e["delta"]) for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"] == [EXPECTED]
        assert len(writes) == 2 and SUBMIT not in str(writes)
        assert json.loads(writes[-1]["content"]) == EXPECTED

    async def test_mixed_and_correction(self):
        mixed = AIMessage(
            content="draft", tool_calls=[call("lookup_stock", {"sku": "AX7"}), call(SUBMIT, {"items": []})]
        )
        invalid = AIMessage(
            content="", tool_calls=[call(SUBMIT, {"items": [{"sku": "AX7", "count": "37", "status": "bad"}]})]
        )
        valid = AIMessage(content="", tool_calls=[call(SUBMIT, EXPECTED)])
        await stream(FakeModel(responses=[mixed, invalid, valid]), [])

    @pytest.mark.parametrize(("budget", "attempts"), [(0, 1), (1, 2), (5, 2)])
    def test_correction_respects_retry_budget(self, monkeypatch, budget, attempts):
        monkeypatch.setenv("MODEL_MAX_RETRIES", str(budget))
        calls = []

        class RecordingModel(FakeModel):
            def bind_tools(self, tools, **kwargs):
                calls.append([t.name for t in tools])
                return self

        graph, cfg = build(RecordingModel(responses=[AIMessage(content="{}")]), [])
        with pytest.raises(StructuredOutputError, match="items"):
            graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)
        assert len(calls) == attempts

    def test_fail_closed(self):
        graph, cfg = build(FakeModel(responses=[AIMessage(content='{"items":[{}]}')]), [])
        with pytest.raises(StructuredOutputError, match="sku"):
            graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)

    async def test_stream_validation_error(self):
        events, _, _, writes = await collect(FakeModel(responses=[AIMessage(content='{"items":[{}]}')]), [])
        assert not writes
        assert events[-1]["type"] == "RUN_ERROR"
        assert events[-1]["code"] == StructuredOutputError.code
        assert "sku" in events[-1]["message"]
        assert not any(e["type"] in ("TEXT_MESSAGE_CONTENT", "RUN_FINISHED") for e in events)

    async def test_gateway_failure_does_not_report_success(self):
        class OfflineModel(FakeModel):
            def bind_tools(self, tools, **kwargs):
                raise RuntimeError("service unavailable")

        events, _, _, writes = await collect(OfflineModel(responses=[]), [])
        assert events[-1]["type"] == "RUN_ERROR"
        assert not writes

    def test_repair_cannot_execute_tools(self):
        bindings, seen = [], []

        class RecordingModel(FakeModel):
            def bind_tools(self, tools, **kwargs):
                bindings.append([t.name for t in tools])
                return self

        business = AIMessage(content="", tool_calls=[call("lookup_stock", {"sku": "AX7"})])
        graph, cfg = build(RecordingModel(responses=[business, AIMessage(content="{}"), business]), seen)
        with pytest.raises(StructuredOutputError, match="单独提交"):
            graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)
        assert seen == ["AX7"]
        assert bindings[-1] == [SUBMIT]
        assert all(names.count(SUBMIT) == 1 for names in bindings)

    def test_submission_is_model_only(self, mocker):
        tool_node = mocker.spy(ReActAgentBuilder, "_prepare_agent_tool_node")
        model_node = mocker.spy(ReActAgentBuilder, "_prepare_agent_model_node")
        build(FakeModel(responses=[]), [])
        assert SUBMIT in [t.name for t in model_node.call_args.kwargs["tools"]]
        assert SUBMIT not in [t.name for t in tool_node.call_args.args[1]]

    def test_post_hook_only_receives_validated_response(self):
        calls = []
        hooks = HookSet({HookPoint.MODEL_POST: [lambda ctx: calls.append(ctx.payload.response)]})
        valid = AIMessage(content="", tool_calls=[call(SUBMIT, EXPECTED)])
        graph, cfg = build(FakeModel(responses=[AIMessage(content="{}"), valid]), [], hooks=hooks)
        graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)
        assert [json.loads(message.content) for message in calls] == [EXPECTED]
        assert not calls[0].tool_calls

    def test_text_protocol(self, monkeypatch):
        schema = {**SCHEMA, "description": "literal {{ 2 + 2 }}"}
        monkeypatch.setenv("BKAI_STRUCTURED_OUTPUT", json.dumps({"enabled": True, "json_schema": schema}))
        prompts, seen = [], []
        hooks = HookSet({HookPoint.MODEL_PRE: [lambda c: prompts.append(list(c.payload.messages))]})
        lookup = AIMessage(content=json.dumps({"action": "lookup_stock", "action_input": {"sku": "AX7"}}))
        model = FakeModel(responses=[lookup, AIMessage(content="{}"), AIMessage(content=json.dumps(EXPECTED))])
        graph, cfg = build(model, seen, hooks=hooks, agent_type="deepseek")
        state = graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)
        assert seen == ["AX7"]
        assert json.loads(state["messages"][-1].content) == EXPECTED
        assert len(prompts) == 2
        assert all("literal {{ 2 + 2 }}" in msgs[0].content for msgs in prompts)
        assert all("literal" not in msgs[-1].content for msgs in prompts)

    def test_post_hook_can_replace_message(self):
        changed = {"items": [{**EXPECTED["items"][0], "count": 12}]}
        hooks = HookSet({HookPoint.MODEL_POST: [lambda ctx: AIMessage(content=json.dumps(changed))]})
        model = FakeModel(responses=[AIMessage(content=json.dumps(EXPECTED))])
        graph, cfg = build(model, [], hooks=hooks)
        result = graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)
        assert "structured_response" not in result
        assert json.loads(result["messages"][-1].content) == changed

    def test_disabled(self):
        graph, cfg = build(FakeModel(responses=[AIMessage(content="free text")]), [], False)
        assert graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)["messages"][-1].content == "free text"

    @pytest.mark.parametrize("bad_field", [{"status": "x"}, {"count": "37"}, {"extra": True}])
    def test_nested_constraints(self, bad_field):
        item = {**EXPECTED["items"][0], **bad_field}
        response = AIMessage(content="", tool_calls=[call(SUBMIT, {"items": [item]})])
        graph, cfg = build(FakeModel(responses=[response]), [])
        with pytest.raises(StructuredOutputError, match=r"items\[0\]"):
            graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)

    def test_invalid_field_schema(self, monkeypatch):
        schema = {"type": "object", "properties": {"count": {"type": "int"}}}
        monkeypatch.setenv("BKAI_STRUCTURED_OUTPUT", json.dumps({"enabled": True, "json_schema": schema}))
        with pytest.raises(ValueError, match="count"):
            build(FakeModel(responses=[]), [])

    def test_schema_checked_before_invocation(self, monkeypatch):
        monkeypatch.setenv("BKAI_STRUCTURED_OUTPUT", '{"enabled":true,"json_schema":{"type":"string"}}')
        with pytest.raises(ValueError, match="object"):
            build(FakeModel(responses=[]), [])

    def test_valid_text(self):
        graph, cfg = build(FakeModel(responses=[AIMessage(content=json.dumps(EXPECTED))]), [])
        state = graph.invoke({"messages": [HumanMessage(content=QUESTION)]}, cfg)
        assert "structured_response" not in state
        assert json.loads(state["messages"][-1].content) == EXPECTED

    @pytest.mark.e2e
    @pytest.mark.timeout(180)  # 多轮网关调用，允许单次 40 秒读超时后的 SDK 重试。
    @pytest.mark.skipif(not os.getenv("STRUCTURED_OUTPUT_E2E"), reason="needs gateway")
    @pytest.mark.parametrize("model", ["hy4", "aidev-chat-auto", "deepseek-v4.1-flash"])
    async def test_gateway(self, model):
        await stream(ChatModel.get_setup_instance(model=model, streaming=True, max_retries=2, timeout=40), [])
