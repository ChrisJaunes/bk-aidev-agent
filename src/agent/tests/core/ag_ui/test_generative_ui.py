import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ag_ui.core import EventType
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from aidev_agent.core.ag_ui.aidev_agent import AidevAGUIAgent
from aidev_agent.core.ag_ui.generative_ui import UIContract, UIStream, progress_contract
from aidev_agent.pydantic_models import ExecuteKwargs
from aidev_agent.services.event_handlers.agui_writer import AGUISessionWriter

SPEC = '{"root":"p","elements":{"p":{"type":"bk.Progress","props":{"percent":72},"children":[]}}}'
BLOCK = "```generative_ui\n" + SPEC + "\n```"


@pytest.mark.parametrize("size", [1, 7, 4096])
@pytest.mark.asyncio
async def test_stream_and_persistence(size):
    agent = AidevAGUIAgent(name="test", graph=None, ui_contract=UIContract(progress_contract()))
    agent.active_run = {"id": "run"}
    raw = "说明\n\n" + BLOCK.replace("72", "172") + "\n后续\n" + BLOCK
    events = []
    for i in range(0, len(raw), size):
        chunk = AIMessageChunk(id="reply", content=raw[i : i + size])
        event = {"event": "on_chat_model_stream", "data": {"chunk": chunk}, "metadata": {}}
        events.extend([ev async for ev in agent._handle_single_event(event, {})])
    end = {"event": "on_chat_model_end", "data": {"output": AIMessage(id="reply", content=raw)}}
    events.extend([ev async for ev in agent._handle_single_event(end, {})])
    published = "".join(ev.delta for ev in events if ev.type == EventType.TEXT_MESSAGE_CONTENT)
    assert published == "说明\n\n后续\n" + BLOCK
    writer = AGUISessionWriter(session_code="s", client=Mock())
    writer._create_session_content = Mock()
    for ev in events:
        writer(ev)
    writer._create_session_content.assert_called_once()
    assert writer._create_session_content.call_args.kwargs["content"] == published


@pytest.mark.parametrize("prefix", ["", "  "])
def test_pending_and_nested_fences(prefix):
    stream = UIStream(UIContract(progress_contract()))
    example = "````markdown\n" + BLOCK + "\n````\n"
    assert stream.feed(example + prefix + BLOCK[:-1]) == example
    assert stream.feed("", final=True) == ""


def test_request_and_history():
    options = ExecuteKwargs(stream=True, legacy_streaming=False)
    assert UIContract.for_request({}, options) is None
    assert UIContract.for_request({"generative_ui": {"enabled": False}}, options) is None
    contract = UIContract.for_request({"generative_ui": True}, options)
    original = AIMessage(content="进度\n" + BLOCK)
    prompt, assistant, user = contract.prepare_messages([original, HumanMessage(content=BLOCK)])
    assert "bk.Progress" in prompt.content
    assert assistant.content == "进度\n"
    assert original.content.endswith(BLOCK) and user.content == BLOCK


@pytest.mark.parametrize("value, valid", [(42, True), (101, False), ("42", False)])
def test_business_contract_checks_resolved_state(value, valid):
    settings = progress_contract()
    settings["schema"] = {"type": "object"}
    options = ExecuteKwargs(stream=True, legacy_streaming=False)
    contract = UIContract.for_request({"generative_ui": settings}, options)
    spec = json.loads(SPEC)
    spec["state"] = {"percent": value}
    spec["elements"]["p"]["props"]["percent"] = {"$state": "/percent"}
    assert contract.accepts(json.dumps(spec)) is valid
    spec["elements"]["p"]["children"] = ["p"]
    assert not contract.accepts(json.dumps(spec))


def test_multiple_blocks_preserve_text_and_reject_invalid_nodes():
    stream = UIStream(UIContract(progress_contract()))
    invalid = BLOCK.replace("bk.Progress", "bk.Unknown")
    assert stream.feed(f"{BLOCK}\n{invalid}\n正文\n{BLOCK}\n") == f"{BLOCK}\n正文\n{BLOCK}\n"


def test_terminal_replay_filters_checkpoint_without_mutating_it():
    agent = AidevAGUIAgent(name="test", graph=None, ui_contract=UIContract(progress_contract()))
    message = AIMessage(id="reply", content="进度\n" + BLOCK.replace("72", "200") + "\n" + BLOCK)
    request = SimpleNamespace(run_id="run", thread_id="thread")
    frames = [
        json.loads(frame.removeprefix("data: ")) for frame in agent.build_terminal_replay_stream(request, [message])
    ]
    assert "".join(frame.get("delta", "") for frame in frames) == "进度\n" + BLOCK
    assert "200" in message.content


@pytest.mark.asyncio
async def test_cancel_only_writes_published_text():
    writer = AGUISessionWriter(session_code="s", client=Mock())
    writer._create_session_content = Mock()
    agent = AidevAGUIAgent(name="test", graph=None, ui_contract=UIContract(progress_contract()))
    agent.active_run = {"id": "run"}
    chunk = AIMessageChunk(id="reply", content="进度\n" + BLOCK[:-3])
    event = {"event": "on_chat_model_stream", "data": {"chunk": chunk}, "metadata": {}}
    async for item in agent._handle_single_event(event, {}):
        writer(item)
    writer._write_cancelled_messages("")
    assert writer._create_session_content.call_args_list[0].kwargs["content"] == "进度\n"
