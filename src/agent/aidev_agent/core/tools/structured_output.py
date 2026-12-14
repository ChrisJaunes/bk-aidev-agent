"""仅供模型绑定的最终提交声明，不注册到 ToolNode。"""

from langchain_core.tools import StructuredTool

SUBMIT = "submit_final_result"


def build_structured_output_tool(schema: dict) -> StructuredTool:
    return StructuredTool(
        name=SUBMIT,
        description="完成全部业务工具调用并取得结果后，单独调用此工具提交最终答案。禁止与其他工具同时调用。",
        args_schema=schema,
    )
