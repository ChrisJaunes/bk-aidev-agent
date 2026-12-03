"""Steering is applied by the main graph, never by a transport callback."""

import asyncio
import uuid

from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph._internal._runnable import RunnableCallable


class SteeringRun:
    def __init__(self, handler, thread_id: str, run_id: str, cancel_checker, generation: str = ""):
        from aidev_agent.services.messages_handler.control import control_run_id

        self.generation = generation
        self.control_id = control_run_id(run_id, generation) if generation else run_id
        self.handler = handler
        self.thread_id = thread_id
        self.run_id = run_id
        self.cancel_checker = cancel_checker

    def drain(self, *, close=False):
        if self.cancel_checker():
            return []
        return self.handler.drain_control(self.thread_id, self.control_id, close=close)


def build_input_gate(*, after_model=False):
    def gate(state, config: RunnableConfig):
        runtime = config.get("configurable", {}).get("_steering_run")
        if runtime is None:
            return {}
        last = state["messages"][-1]
        calls = last.tool_calls if after_model and isinstance(last, AIMessage) else []
        inputs = runtime.drain(close=after_model and not calls)
        if not inputs:
            return {}
        results = [
            ToolMessage(
                id=f"steer-skip-{call['id']}",
                tool_call_id=call["id"],
                name=call["name"],
                content="Not executed: the user redirected this run before tool dispatch.",
                additional_kwargs={"steering_skipped": True},
            )
            for call in calls
        ]
        messages = [
            HumanMessage(
                id=uuid.uuid5(uuid.NAMESPACE_URL, f"steer:{runtime.run_id}:{item['message_id']}").hex,
                content=item["content"],
                additional_kwargs={"steering_input": item["message_id"]},
            )
            for item in inputs
        ]
        return {"messages": [*results, *messages]}

    async def agate(state, config: RunnableConfig):
        return await asyncio.to_thread(gate, state, config)

    return RunnableCallable(gate, agate)


def has_steering_input(state):
    last = state["messages"][-1]
    return isinstance(last, HumanMessage) and bool(last.additional_kwargs.get("steering_input"))


async def notify_input_applied(state, config: RunnableConfig):
    """Runs after the gate checkpoint (steering runs use synchronous durability)."""
    runtime = config.get("configurable", {}).get("_steering_run")
    if runtime is None:
        return {}
    batch = []
    for message in reversed(state["messages"]):
        if not message.additional_kwargs.get("steering_input") and not message.additional_kwargs.get(
            "steering_skipped"
        ):
            break
        batch.append(message)
    for message in reversed(batch):
        if isinstance(message, ToolMessage):
            await adispatch_custom_event("on_tool_node_finish", message, config=config)
        else:
            await adispatch_custom_event(
                "run_input_status",
                {
                    "status": "applied",
                    "run_id": runtime.run_id,
                    "message_id": message.id,
                    "input_id": message.additional_kwargs["steering_input"],
                    "content": message.content,
                },
                config=config,
            )
    return {}
