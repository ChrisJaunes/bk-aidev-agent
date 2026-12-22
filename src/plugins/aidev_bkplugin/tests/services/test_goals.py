from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aidev_agent.core.goals import snapshot
from aidev_agent.core.nodes.steering import SteeringController
from aidev_agent.core.tools.task import TeamTaskRecord
from aidev_agent.pydantic_models import ExecuteKwargs
from aidev_bkplugin.services import goals
from aidev_bkplugin.services.agent_session import SessionManager
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

pytestmark = pytest.mark.django_db


def platform_session(run):
    value = run.manager.update_goal_info.call_args.args[1]
    return {"session_property": {"goal_info": value}}


@pytest.fixture
def run():
    manager = Mock()
    manager.list_session_contents.return_value = [dict(role="user", content="Word", message_id="u1")]
    kw = ExecuteKwargs(stream=True, goal_mode="enable", session_code="s")
    goals.bind("k" * 64, kw, manager, None, session={})
    writer = Mock(session_code="s")
    writer.client.api.create_chat_session_content.side_effect = lambda json, headers: {"data": json}
    runtime = goals.GoalRun(kw.goal_binding, writer, manager)
    runtime.start()
    return runtime


def edit(run, key, text):
    data = dict(
        message_id=key, input=text, goal_id=run.read().current["goal_id"], execute_kwargs=dict(goal_mode="enable")
    )
    goals.publish(run.key, data, lambda: "published")
    return dict(message_id=key, content=text)


def test_edit_order(run):
    controller = SteeringController()
    controller.goals = run
    inputs = [edit(run, "a", "PDF"), edit(run, "b", "PDF"), edit(run, "c", "Word")]
    controller.run = SimpleNamespace(run_id=run.run_id, drain=lambda close: inputs)
    update, events = controller.update({"messages": [HumanMessage(content="Word")]})
    assert [m.content for m in update["messages"]] == ["PDF", "Word"]
    frames = [data for name, data in events if name == "goal_snapshot"]
    assert [data["goal_version"] for data in frames] == [1, 2, 2, 3]
    assert [data["revision"] for data in frames] == [2, 1, 2, 1]
    assert events[1][1]["message"]["property"]["goal_mode"] is True
    assert run.writer.client.api.create_chat_session_content.call_count == 2
    edit(run, "a", "PDF")
    with pytest.raises(goals.Conflict):
        edit(run, "a", "HTML")
    assert goals.command_receipt(run.key, "a")["goal_version"] == 2
    assert [c.args[1]["goal_version"] for c in run.manager.update_goal_info.call_args_list] == [1, 2, 3]
    assert platform_session(run)["session_property"]["goal_info"] == goals.info(run.read())


def saved(run, pending=()):
    state = dict(
        goal_run_id=run.run_id, goal_boundary=run.read().checkpoint["boundary"], messages=[HumanMessage(content="Word")]
    )
    run.read_checkpoint = Mock(return_value=SimpleNamespace(values=state, next=pending))


def test_pause_resume(run):
    original = run.read().current
    params = dict(
        goal_id=original["goal_id"], expected_goal_version=1, run_id=run.run_id, command_id="pause", action="pause_goal"
    )
    queue = []
    assert (
        goals.stop(run.key, params, queue.append, manager=run.manager, session=platform_session(run))["status"]
        == "accepted"
    )
    assert run.boundary({}, [{"message_id": queue.pop()}])[-1]
    assert goals.command_receipt(run.key, "pause")["status"] == "accepted"
    saved(run)
    assert run.end()[0]["goal_status"] == "paused"
    assert goals.stop(run.key, params, None, manager=run.manager, session=platform_session(run))["status"] == "applied"
    kw = ExecuteKwargs(
        goal_action="continue",
        goal_id=original["goal_id"],
        expected_goal_version=1,
        previous_run_id=run.run_id,
        command_id="continue",
    )
    goals.bind(run.key, kw, run.manager, None, session=platform_session(run))
    resumed = goals.GoalRun(kw.goal_binding, run.writer, run.manager)
    assert resumed.start()[0]["message_id"] == original["message_id"]
    assert resumed.run_id != run.run_id
    with pytest.raises(goals.Conflict):
        goals.stop(
            run.key,
            {**params, "action": "cancel_goal", "command_id": "stale"},
            None,
            manager=run.manager,
            session=platform_session(run),
        )


def test_task_projection(run):
    run.boundary({}, [])
    state = {
        "task_list": [TeamTaskRecord(task_id="2~a", subject="Render", metadata={"internal": 1}, status="in_progress")]
    }
    _, events, _, _ = run.boundary(state, [])
    frame = snapshot(events[0][1]).model_dump(by_alias=True)
    assert frame["activityType"] == "GOAL"
    assert frame["content"]["tasks"] == [dict(subject="Render", description="Render", status="running", task_id="2~a")]
    assert not run.boundary(state, [])[1]
    state["task_list"][0] = TeamTaskRecord(task_id="2~a", subject="Render", status="completed")
    run.boundary(state, [])
    assert run.read().current["goal_status"] == "running"
    run.boundary({**state, "messages": [AIMessage(content="done")], "goal_accepted_run": run.run_id}, [])
    assert run.read().current["goal_status"] == "completed"
    assert not run.end()
    assert [c.args[1]["goal_status"] for c in run.manager.update_goal_info.call_args_list] == ["running", "completed"]
    assert not run.read().current


@pytest.mark.parametrize("pending,stale", [(("tools",), False), (("model",), True)])
def test_rejected_restore_preserves_original_run(run, pending, stale):
    run.boundary({}, [])
    run.boundary({}, [])
    saved(run, ("model",))
    goal = run.end(error=True)[0]
    kw = ExecuteKwargs(
        goal_action="continue",
        previous_run_id=run.run_id,
        expected_goal_version=1,
        command_id="continue",
        goal_id=goal["goal_id"],
    )
    goals.bind(run.key, kw, run.manager, None, session=platform_session(run))
    resumed = goals.GoalRun(kw.goal_binding, run.writer, run.manager)
    checkpoint = SimpleNamespace(
        next=pending, values={"messages": [HumanMessage(content="Word")], "goal_run_id": "old" if stale else run.run_id}
    )
    with pytest.raises(goals.Conflict, match="GOAL_NOT_RESUMABLE"):
        resumed.restore(checkpoint, [])
    goals.failed(kw.goal_binding)
    assert not run.read().current
    assert platform_session(run)["session_property"]["goal_info"]["run_id"] == run.run_id
    assert goals.command_receipt(run.key, "continue")["status"] == "rejected"


@pytest.mark.parametrize("all_returned", [True, False])
def test_retry_legacy_failed_snapshot_after_tools(run, all_returned):
    task = TeamTaskRecord(task_id="1", subject="Check", status="in_progress")
    run.boundary({}, [])
    run.boundary({"task_list": [task]}, [])
    prior = run.end()[0]
    assert prior["tasks"][0]["status"] == "failed"
    kw = ExecuteKwargs(
        goal_action="retry",
        previous_run_id=run.run_id,
        expected_goal_version=1,
        command_id="retry",
        goal_id=prior["goal_id"],
    )
    goals.bind(run.key, kw, run.manager, None, session=platform_session(run))
    resumed = goals.GoalRun(kw.goal_binding, run.writer, run.manager)
    messages = [
        AIMessage(content="", tool_calls=[dict(id=k, name="read", args={}) for k in ("a", "b")]),
        ToolMessage(content="ok", tool_call_id="a"),
    ]
    if all_returned:
        messages.append(ToolMessage(content="ok", tool_call_id="b"))
    checkpoint = SimpleNamespace(
        next=("steer",),
        values={
            "messages": messages,
            "goal_run_id": run.run_id,
            "goal_boundary": resumed.read().checkpoint["previous"]["checkpoint"]["boundary"],
            "task_list": [task],
        },
    )
    if not all_returned:
        with pytest.raises(goals.Conflict):
            resumed.restore(checkpoint, [])
        return
    resumed.restore(checkpoint, [])
    frame = resumed.start()[0]
    assert frame["goal_status"] == frame["tasks"][0]["status"] == "running"


def test_steering_invalidates_verdict(run):
    run.boundary({}, [])
    state = {"messages": [AIMessage(content="done")], "goal_accepted_run": run.run_id}
    updates, _, _, _ = run.boundary(state, [{"content": "one more"}])
    assert updates["goal_accepted_run"] == ""
    assert run.read().current["goal_status"] == "running"


def test_pause_closes_unexecuted_calls_without_claiming_new_input(run):
    queue = []
    current = run.read().current
    goals.stop(
        run.key,
        dict(
            goal_id=current["goal_id"], expected_goal_version=1, run_id=run.run_id, command_id="p", action="pause_goal"
        ),
        queue.append,
        manager=run.manager,
        session=platform_session(run),
    )
    controller = SteeringController()
    controller.run = SimpleNamespace(run_id=run.run_id, drain=lambda close: [{"message_id": queue.pop()}])
    controller.goals = run
    last = AIMessage(content="", tool_calls=[dict(id="u", name="TaskUpdate", args={})])
    update, _ = controller.update({"messages": [last]})
    assert controller.halted
    skipped = update["messages"][0]
    assert skipped.tool_call_id == "u" and "goal paused" in skipped.content


@pytest.mark.parametrize("value", [None, {"goal_id": "g", "goal_status": "running"}])
def test_platform_patch_contains_only_goal_info(value):
    resources = Mock()
    manager = SessionManager("alice", agent_code="a", resource_manager=resources)
    manager.update_goal_info("s", value)
    resources.get_client.return_value.api.update_chat_session.assert_called_once_with(
        path_params={"session_code": "s"},
        headers={"X-BKAIDEV-USER": "alice"},
        json={"session_property": {"goal_info": value}},
    )


def test_pause_delete_uses_platform_goal_and_clears_once(run):
    run.boundary({}, [])
    saved(run, ("model",))
    paused = run.end(error=True)[0]
    session = platform_session(run)
    assert session["session_property"]["goal_info"]["goal_status"] == "paused"
    params = dict(
        session_code="s",
        goal_id=paused["goal_id"],
        expected_goal_version=1,
        run_id=run.run_id,
        command_id="cancel",
        action="cancel_goal",
    )
    for _ in range(2):
        assert goals.stop(run.key, params, None, manager=run.manager, session=session)["status"] == "applied"
    run.manager.update_goal_info.assert_called_with("s", None)
    assert run.manager.update_goal_info.call_count == 3


def test_missing_platform_goal_does_not_use_local_checkpoint(run):
    run.boundary({}, [])
    saved(run, ("model",))
    goal = run.end(error=True)[0]
    kw = ExecuteKwargs(
        goal_action="continue",
        previous_run_id=run.run_id,
        expected_goal_version=1,
        command_id="resume",
        goal_id=goal["goal_id"],
    )
    with pytest.raises(goals.Conflict, match="GOAL_STALE"):
        goals.bind(run.key, kw, run.manager, None, session={})


def test_goal_update_failure_releases_producer(run):
    run.manager.update_goal_info.side_effect = RuntimeError("platform unavailable")
    with pytest.raises(RuntimeError, match="platform unavailable"):
        run.end(error=True)
    assert not run.read().checkpoint["active"]


def test_ordinary_task_does_not_patch_session():
    manager = Mock()
    manager.list_session_contents.return_value = [dict(role="user", content="Hello", message_id="u1")]
    kw = ExecuteKwargs(stream=True, session_code="s")
    goals.bind("n" * 64, kw, manager, None, session={})
    ordinary = goals.GoalRun(kw.goal_binding, Mock(session_code="s"), manager)
    ordinary.start()
    ordinary.boundary({}, [])
    ordinary.boundary({"task_list": [TeamTaskRecord(task_id="1", subject="Check")]}, [])
    ordinary.end(error=True)
    manager.update_goal_info.assert_not_called()


def test_delete_platform_goal_without_local_checkpoint():
    manager = Mock()
    goal = dict(
        goal_id="g", goal_version=1, run_id="last", goal_status="completed", source_message_id="m", goal_content="Word"
    )
    data = dict(
        action="cancel_goal", session_code="s", command_id="delete", goal_id="g", expected_goal_version=1, run_id="last"
    )
    result = goals.stop("z" * 64, data, None, manager=manager, session={"session_property": {"goal_info": goal}})
    assert result["status"] == "applied"
    manager.update_goal_info.assert_called_once_with("s", None)


def test_hard_stop_without_safe_checkpoint_retains_failed_goal(run):
    goals.hard_stop(run.key, run.run_id, run.manager, "s")
    assert run.end()[0]["goal_status"] == "failed"
    assert platform_session(run)["session_property"]["goal_info"]["goal_status"] == "failed"
    assert not run.read().current


@pytest.mark.parametrize("target", [None, "old"])
def test_cancel_requires_matching_target(run, target):
    send = Mock()
    data = dict(message_id="exit", goal_id=target, execute_kwargs={"goal_mode": "cancel"})
    with pytest.raises(goals.Conflict, match="GOAL_NOT_EDITABLE"):
        goals.publish(run.key, data, send)
    send.assert_not_called()


@pytest.mark.parametrize("content", ["继续", "为什么失败了"])
@pytest.mark.parametrize("safe", [True, False])
def test_failed_followup_resumes_goal(run, content, safe):
    run.boundary({}, [])
    if safe:
        saved(run)
    prior = run.end(error=not safe)[0]
    assert prior["goal_status"] == "failed"
    run.manager.list_session_contents.return_value.append(dict(role="user", content=content, message_id="u2"))
    kw = ExecuteKwargs(stream=True, session_code="s")
    goals.bind(run.key, kw, run.manager, None, session=platform_session(run))
    resumed = goals.GoalRun(kw.goal_binding, run.writer, run.manager)
    assert resumed.manual == safe
    if safe:
        assert resumed.restore(run.read_checkpoint(), [HumanMessage(content=content)])[-1].content == content
    frame = resumed.start()[0]
    assert frame["goal_status"] == "running"
    assert frame["goal_id"] == prior["goal_id"] and frame["message_id"] == prior["message_id"]
    assert resumed.supplements == [content]


def test_pause_rejects_unconfirmed_checkpoint(run):
    data = dict(
        goal_id=run.read().current["goal_id"],
        expected_goal_version=1,
        run_id=run.run_id,
        command_id="p",
        action="pause_goal",
    )
    queue = []
    goals.stop(run.key, data, queue.append, manager=run.manager, session=platform_session(run))
    run.boundary({}, [{"message_id": queue.pop()}])
    saved(run)
    run.boundary({}, [])
    assert run.end()[0]["goal_status"] == "failed"
    assert goals.command_receipt(run.key, "p")["status"] == "rejected"


def test_hard_stop_keeps_safe_checkpoint(run):
    run.boundary({}, [])
    saved(run, ("model",))
    goals.hard_stop(run.key, run.run_id, run.manager, "s")
    assert run.end(error=True)[0]["goal_status"] == "paused"


@pytest.mark.parametrize("committed", [True, False])
def test_resolve_lost_edit_response(run, committed):
    item = edit(run, "edit", "PDF")
    api = run.writer.client.api
    api.create_chat_session_content.side_effect = lambda json, headers: {"data": {**json, "id": 9}}
    previous = platform_session(run)
    run.manager.update_goal_info.side_effect = TimeoutError("lost reply")
    run.manager.retrieve_session.side_effect = lambda code: platform_session(run) if committed else previous
    if committed:
        assert run.apply(item, "m2", [], {})
        assert goals.command_receipt(run.key, "edit")["status"] == "applied"
        assert run.text == "PDF"
        api.destroy_chat_session_content.assert_not_called()
    else:
        with pytest.raises(TimeoutError):
            run.apply(item, "m2", [], {})
        assert run.read().current["goal_version"] == 1 and run.text == "Word"
        api.destroy_chat_session_content.assert_called_once_with(
            path_params={"id": 9}, headers=run.writer._get_headers()
        )


def test_history_recovers_nested_message_id():
    records = [{"role": "user", "property": {"builtin_property": {"message_id": "u1"}}}]
    goals.restore_markers(records, {"u1"})
    assert records[0]["message_id"] == "u1"
    assert records[0]["property"]["goal_mode"] is True


@pytest.mark.parametrize("action, status", [("pause_goal", "paused"), ("cancel_goal", "cancelled")])
def test_edit_precedes_queued_stop_and_preserves_tasks(run, action, status):
    run.boundary({}, [])
    task = TeamTaskRecord(task_id="t", subject="data", status="completed")
    queue = [edit(run, "edit", "PDF")]
    data = dict(
        action=action,
        command_id="stop",
        goal_id=run.read().current["goal_id"],
        expected_goal_version=1,
        run_id=run.run_id,
        session_code="s",
    )

    def enqueue(mid):
        queue.append({"message_id": mid, "content": "goal-control"})

    goals.stop(run.key, data, enqueue, manager=run.manager, session=platform_session(run))
    controller = SteeringController()
    controller.goals = run
    controller.run = SimpleNamespace(run_id=run.run_id, drain=lambda close: queue)
    update, events = controller.update({"messages": [HumanMessage(content="Word")], "task_list": [task]})
    assert controller.halted and [m.content for m in update["messages"]] == ["PDF"]
    assert "task_list" not in update
    new = [v for event, v in events if event == "goal_snapshot"][-1]
    assert new["goal_version"] == 2 and new["tasks"][0]["task_id"] == "t"
    saved(run)
    assert run.end()[0]["goal_status"] == status
    assert goals.command_receipt(run.key, "stop")["goal_version"] == 2
    assert goals.command_receipt(run.key, "edit")["status"] == "applied"


def test_paused_edit_uses_existing_goal(run):
    run.boundary({}, [])
    saved(run, ("model",))
    paused = run.end(error=True)[0]
    run.manager.list_session_contents.return_value = [
        dict(role="user", content="PDF", message_id="u2", property={"goal_mode": True})
    ]
    kw = ExecuteKwargs(
        stream=True,
        session_code="s",
        goal_mode="enable",
        goal_id=paused["goal_id"],
        expected_goal_version=1,
        previous_run_id=run.run_id,
    )
    goals.bind(run.key, kw, run.manager, None, session=platform_session(run))
    resumed = goals.GoalRun(kw.goal_binding, run.writer, run.manager)
    resumed.restore(run.read_checkpoint(), [HumanMessage(content="PDF")])
    old, new = resumed.start()
    assert old["reason"] == "revised"
    assert new["goal_version"] == 2 and new["goal_id"] == paused["goal_id"]
    assert new["source_message_id"] == "u2" and resumed.text == "PDF"
    assert new["message_id"] != old["message_id"] and resumed.run_id != run.run_id


def test_repeat_edit_returns_result_without_republishing(run):
    item = edit(run, "edit", "PDF")
    assert run.apply(item, "m2", [], {})
    data = dict(
        message_id="edit", input="PDF", goal_id=run.read().current["goal_id"], execute_kwargs=dict(goal_mode="enable")
    )
    send = Mock()
    receipt = goals.publish(run.key, data, send)
    assert receipt["status"] == "applied" and receipt["goal_version"] == 2
    send.assert_not_called()


def test_pending_approval_cannot_be_bypassed_by_edit(run):
    paused = run.end(interrupt=True)[0]
    kw = ExecuteKwargs(
        stream=True,
        session_code="s",
        goal_mode="enable",
        goal_id=paused["goal_id"],
        expected_goal_version=1,
        previous_run_id=run.run_id,
    )
    with pytest.raises(goals.Conflict, match="GOAL_INTERRUPT_PENDING"):
        goals.bind(run.key, kw, run.manager, None, session=platform_session(run))


def test_inline_failed_followup_does_not_require_pre_saved_message(run):
    failed = run.end(error=True)[0]
    kw = ExecuteKwargs(stream=True, session_code="s", input="为什么失败了", persist_input=True)
    goals.bind(run.key, kw, run.manager, None, session=platform_session(run))
    goals.prepare(SimpleNamespace(event_handler=run.writer, chat_history=[]), kw, run.manager)
    assert kw._goals.supplements == ["为什么失败了"]
    frame = kw._goals.start()[0]
    assert frame["goal_id"] == failed["goal_id"] and frame["goal_status"] == "running"
