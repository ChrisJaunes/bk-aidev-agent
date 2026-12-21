from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from aidev_agent.core.nodes.model.node import _build_node_result
from aidev_agent.core.nodes.model.pydantic_models import ModelChainState, ProcessorContext, RecoveryRetryError
from aidev_agent.core.nodes.model.quality_gate import QualityGate
from aidev_agent.core.tools.task import TeamTaskRecord


@pytest.mark.parametrize(
    "status,verdict,accepted",
    [
        ("completed", "已完成", True),
        ("pending", "已完成", False),
        ("completed", "不确定", False),
        ("completed", None, False),
    ],
)
def test_goal_gate(status, verdict, accepted):
    goals = SimpleNamespace(text="最新目标", supplements=["补充条件"], run_id="r2")
    ctx = ProcessorContext(
        config={"configurable": {"execute_kwargs": SimpleNamespace(_goals=goals)}},
        state={
            "messages": [ToolMessage(content="工具凭据", tool_call_id="t")],
            "task_list": [TeamTaskRecord(task_id="1", subject="检查", status=status)],
        },
        model_chain_state=ModelChainState(),
        metadata={"enable_custom_event": False},
        response=AIMessage(content="实际交付"),
    )
    judge = Mock()
    if verdict is None:
        judge.invoke.side_effect = RuntimeError("unavailable")
    else:
        judge.invoke.return_value = AIMessage(content=verdict)
    gate = QualityGate(judge_llm=judge, enable_judge_response=False)
    if accepted:
        gate(ctx)
        prompt = judge.invoke.call_args.args[0][-1].content
        assert all(part in prompt for part in ["最新目标", "补充条件", "工具凭据", "实际交付"])
    else:
        with pytest.raises(RecoveryRetryError):
            gate(ctx)
    assert _build_node_result(ctx)["goal_accepted_run"] == ("r2" if accepted else "")
    assert judge.invoke.called == (status == "completed")
