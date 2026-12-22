"""Run the real graph boundary and AG-UI encoder without an external model."""

import asyncio
import json
from types import SimpleNamespace
from typing import Annotated
from unittest.mock import Mock

import pytest
from aidev_agent.core.ag_ui.aidev_agent import AidevAGUIAgent
from aidev_agent.core.ag_ui.types import AgentInput
from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.nodes.steering import SteeringController, build_input_gate
from aidev_agent.core.tools.task import TeamTaskRecord, merge_task_list
from aidev_agent.pydantic_models import ExecuteKwargs
from aidev_bkplugin.models import Checkpoint, Write
from aidev_bkplugin.packages.checkpoint.bk_django_saver import BKDjangoSaver
from aidev_bkplugin.services import goals
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph


class State(MessagesState):
    task_list: Annotated[list[TeamTaskRecord], merge_task_list]
    goal_run_id: str
    goal_boundary: str
    goal_accepted_run: str


def build_graph(run):
    controller = SteeringController()
    controller.goals = run
    graph = StateGraph(State)
    graph.add_node("steer", build_input_gate(controller))
    graph.add_node(
        "work",
        lambda state: {
            "task_list": [TeamTaskRecord(task_id="1~a", subject="Check", status="completed")],
            "goal_accepted_run": run.run_id,
            "messages": [AIMessage(content="done")],
        },
    )
    graph.add_edge(START, "steer")
    graph.add_conditional_edges("steer", lambda state: END if isinstance(state["messages"][-1], AIMessage) else "work")
    graph.add_edge("work", "steer")
    return graph.compile(checkpointer=MemorySaver())


async def collect(agent, params):
    return [json.loads(chunk.removeprefix("data: ")) async for chunk in agent.run(params)]


@pytest.mark.django_db(transaction=True)
def test_goal_stream():
    manager = Mock()
    manager.list_session_contents.return_value = [dict(role="user", content="Word", message_id="u1")]
    kw = ExecuteKwargs(stream=True, goal_mode="enable", session_code="s")
    goals.bind("x" * 64, kw, manager, None, session={})
    run = goals.GoalRun(kw.goal_binding, Mock(session_code="s"), manager)
    agent = AidevAGUIAgent(name="test", graph=build_graph(run))
    agent.goals = run
    params = AgentInput(
        thread_id="s",
        run_id=run.run_id,
        state={},
        messages=[],
        stream_input={"messages": [HumanMessage(content="Word")]},
    )
    frames = asyncio.run(collect(agent, params))
    assert [f["type"] for f in frames[:3]] == ["MESSAGES_SNAPSHOT", "RUN_STARTED", "ACTIVITY_SNAPSHOT"]
    cards = [f for f in frames if f["type"] == "ACTIVITY_SNAPSHOT"]
    assert [c["content"]["goal_status"] for c in cards] == ["running", "completed"]
    assert frames[-1]["type"] == "RUN_FINISHED"


def interrupted_model(run, saver, config):
    controller = SteeringController()
    controller.goals = run
    graph = StateGraph(State)
    graph.add_node("steer", build_input_gate(controller))

    def model(state):
        if state.get("task_list"):
            raise RuntimeError("model unavailable")
        return {"task_list": [TeamTaskRecord(task_id="1", subject="Check", status="in_progress")]}

    graph.add_node("model", model)
    graph.add_edge(START, "steer")
    graph.add_edge("steer", "model")
    graph.add_edge("model", "steer")
    compiled = graph.compile(checkpointer=saver)
    run.start()
    with pytest.raises(RuntimeError, match="model unavailable"):
        compiled.invoke({"messages": [HumanMessage(content="Word")]}, config, durability="exit")
    run.read_checkpoint = lambda: compiled.get_state(config)
    paused = run.end(error=True)[0]
    assert paused["goal_status"] == paused["tasks"][0]["status"] == "paused"
    return compiled.get_state(config)


def make_run():
    manager = Mock()
    manager.list_session_contents.return_value = [dict(role="user", content="Word", message_id="u1")]
    kw = ExecuteKwargs(stream=True, goal_mode="enable", session_code="s")
    goals.bind("y" * 64, kw, manager, None, session={})
    return goals.GoalRun(kw.goal_binding, Mock(session_code="s"), manager)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("followup", [True, False])
@pytest.mark.parametrize("database", [True, False])
def test_recover_real_model_checkpoint(followup, database):
    run = make_run()
    saver = BKDjangoSaver(Checkpoint, Write) if database else MemorySaver()
    snapshot = interrupted_model(run, saver, {"configurable": {"thread_id": "test"}})
    assert snapshot.next == ("model",)
    prior = run.manager.update_goal_info.call_args.args[1]
    cursor = run.read().checkpoint["cursor"]
    kw = ExecuteKwargs(stream=True, session_code="s")
    manager = Mock()
    manager.list_session_contents.return_value = [dict(role="user", content="继续", message_id="u2")]
    if not followup:
        kw.goal_action = "continue"
        kw.goal_id = prior["goal_id"]
        kw.previous_run_id = run.run_id
        kw.expected_goal_version = 1
        kw.command_id = "resume"
    goals.bind(run.key, kw, manager, None, session={"session_property": {"goal_info": prior}})
    user = Mock(role="user", content="继续")
    user.model_dump.return_value = {"message_id": "u2"}
    goals.prepare(SimpleNamespace(event_handler=Mock(), chat_history=[user]), kw, manager)
    resumed = kw._goals
    messages = resumed.restore(snapshot, [HumanMessage(content="继续")])
    assert [m.content for m in messages] == (["Word", "继续"] if followup else ["Word"])
    frame = resumed.start()[0]
    assert frame["goal_status"] == frame["tasks"][0]["status"] == "running"
    assert frame["message_id"] == cursor["message_id"] and frame["revision"] > cursor["revision"]
    assert_restored_tools(resumed, snapshot)


def assert_restored_tools(resumed, snapshot):
    builder = ReActAgentBuilder()
    builder._steering_controller = SteeringController()
    builder._steering_controller.goals = resumed
    tools, _, _ = builder._prepare_agent_tools(langchain_middleware=[])
    assert {"TaskUpdate", "TaskCreate"} <= {tool.name for tool in tools}
    assert resumed.boundary(snapshot.values, [])[0]["goal_run_id"] == resumed.run_id
    task_update = next(tool for tool in tools if tool.name == "TaskUpdate")
    runtime = SimpleNamespace(state=snapshot.values, tool_call_id="u")
    updated = task_update.func(tasks=[dict(task_id="1", status="completed")], runtime=runtime)
    assert updated.update["task_list"][0].status == "completed"
    final = {
        "task_list": updated.update["task_list"],
        "messages": [AIMessage(content="verified")],
        "goal_accepted_run": resumed.run_id,
    }
    resumed.boundary(final, [])
    assert resumed.read().current["goal_status"] == "completed"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("database", [True, False])
def test_pause_ack_after_durable_graph_exit(database):
    run = make_run()
    run.start()
    current = run.read().current
    data = dict(
        goal_id=current["goal_id"], run_id=run.run_id, expected_goal_version=1, command_id="pause", action="pause_goal"
    )
    queue = []
    goals.stop(run.key, data, queue.append, manager=run.manager, session={})
    controller_run = SimpleNamespace(run_id=run.run_id, drain=lambda close: [{"message_id": queue.pop()}])
    controller = SteeringController()
    controller.goals = run
    controller.run = controller_run
    graph = StateGraph(State)
    graph.add_node("steer", build_input_gate(controller))
    graph.add_edge(START, "steer")
    graph.add_edge("steer", END)
    saver = BKDjangoSaver(Checkpoint, Write) if database else MemorySaver()
    compiled = graph.compile(checkpointer=saver)
    config = {"configurable": {"thread_id": "pause"}}
    run.read_checkpoint = lambda: compiled.get_state(config)
    compiled.invoke({"messages": [HumanMessage(content="Word")]}, config, durability="exit")
    assert controller.halted and goals.command_receipt(run.key, "pause")["status"] == "accepted"
    assert run.end()[0]["goal_status"] == "paused"
    assert goals.command_receipt(run.key, "pause")["status"] == "applied"
