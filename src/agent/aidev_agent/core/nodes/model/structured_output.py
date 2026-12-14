"""JSON Schema 校验和模型消息转换，不调用模型或修改图状态。"""

from __future__ import annotations

import json
from uuid import uuid4

from jsonschema import Draft202012Validator, SchemaError
from langchain_core.messages import AIMessage

from aidev_agent.core.tools.structured_output import SUBMIT
from aidev_agent.exceptions import StructuredOutputError


def _reject_references(value):
    if isinstance(value, dict):
        if {"$ref", "$dynamicRef", "$recursiveRef"} & value.keys():
            raise ValueError("结构化输出不支持引用，请内联声明字段")
        for child in value.values():
            _reject_references(child)
    elif isinstance(value, list):
        for child in value:
            _reject_references(child)


class StructuredOutputValidator:
    def __init__(self, schema: dict):
        if schema.get("type") != "object":
            raise ValueError("结构化输出根类型必须为 object")
        _reject_references(schema)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError(f"结构化输出 Schema 无效，{exc.json_path}: {exc.message}") from exc
        self.validator = Draft202012Validator(schema)

    def _parse(self, response: AIMessage) -> dict:
        if response.invalid_tool_calls or response.response_metadata.get("finish_reason") in (
            "length",
            "content_filter",
        ):
            raise StructuredOutputError("工具参数不完整或回答被截断")
        if response.tool_calls:
            if len(response.tool_calls) != 1 or response.tool_calls[0]["name"] != SUBMIT:
                raise StructuredOutputError("请单独提交一次最终结果")
            data = response.tool_calls[0]["args"]
        else:
            if not isinstance(response.content, str):
                raise StructuredOutputError("需要 JSON 文本")
            data = json.loads(response.content)
        error = next(self.validator.iter_errors(data), None)
        if error:
            raise StructuredOutputError(f"{error.json_path}: {error.message[:256]}")
        return data

    def validate(self, response: AIMessage) -> tuple[dict, AIMessage]:
        try:
            data = self._parse(response)
            content = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (ValueError, TypeError) as exc:
            raise StructuredOutputError(f"结构化输出校验失败：{exc}") from exc
        return data, AIMessage(
            content=content,
            id=response.id or str(uuid4()),
            usage_metadata=response.usage_metadata,
            response_metadata={**response.response_metadata, "finish_reason": "stop"},
        )
