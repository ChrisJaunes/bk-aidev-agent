"""Validate chat-x exportAgentContract output before publishing assistant UI fences.

Adapted from chat-x/playground/generative-ui/agent.py (5707b134).
"""

import json
import logging
import math
import re

from ag_ui.core import EventType, TextMessageContentEvent
from jsonschema import Draft202012Validator, SchemaError, ValidationError, validators
from langchain_core.messages import AIMessage, SystemMessage
from markdown_it import MarkdownIt
from referencing import Registry
from referencing.exceptions import Unresolvable

from .types import SessionPersistenceEventNames

logger = logging.getLogger(__name__)
MARKDOWN = MarkdownIt()
MAX_BLOCK_SIZE = 524288


def utf16_length(text):
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


# Zod 与浏览器按 UTF-16 码元检查字符串长度，Python 的 len 按 Unicode 码点计数。
def check_max_length(validator, limit, value, schema):
    if isinstance(value, str) and utf16_length(value) > limit:
        yield ValidationError(f"字符串超过 {limit} 个 UTF-16 码元")


def check_min_length(validator, limit, value, schema):
    if isinstance(value, str) and utf16_length(value) < limit:
        yield ValidationError(f"字符串少于 {limit} 个 UTF-16 码元")


_SchemaValidator = validators.extend(
    Draft202012Validator, {"maxLength": check_max_length, "minLength": check_min_length}
)


def spec_validator(schema):
    # Contracts are deployment artifacts. Only resolve references within the artifact.
    return _SchemaValidator(schema, registry=Registry())


def check_budget(value):
    count = size = 0
    stack = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        count += 1
        if isinstance(node, dict):
            size += sum(utf16_length(key) for key in node)
            stack.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            stack.extend((child, depth + 1) for child in node)
        elif isinstance(node, str):
            size += utf16_length(node)
        elif isinstance(node, (float, int)) and not math.isfinite(node):
            raise ValueError("JSON 数值必须有限")
        if count + len(stack) > 16384 or size > 131072 or depth > 32:
            raise ValueError("spec 超出数据量或嵌套深度上限")


def resolved_fields(fields, state):
    values = {}
    for key, value in fields.items():
        path = value.get("$state", value.get("$bindState")) if isinstance(value, dict) else None
        if path is not None:
            value = state
            # Schema 已检查指针语法、表达式位置与保留键。
            for token in path[1:].split("/"):
                token = token.replace("~1", "/").replace("~0", "~")
                if isinstance(value, dict) and token in value:
                    value = value[token]
                elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", token) and int(token) < len(value):
                    value = value[int(token)]
                else:
                    raise ValueError(f"状态引用未指向已初始化字段：{path}")
        values[key] = value
    return values


def validate_output(spec, validator, catalog):
    check_budget(spec)
    validator.validate(spec)
    state = spec.get("state", {})
    elements = spec["elements"]
    if len(elements) > 128:
        raise ValueError("界面超过 128 个元素")
    seen = set()
    todo = [(spec["root"], 1)]
    while todo:
        node_id, depth = todo.pop()
        if node_id in seen or node_id not in elements or depth > 24:
            raise ValueError(f"无效的子节点引用或树深度：{node_id}")
        seen.add(node_id)
        node = elements[node_id]
        props = resolved_fields(node["props"], state)
        check_budget(props)
        spec_validator(catalog["components"][node["type"]]["props"]).validate(props)
        for binding in node.get("on", {}).values():
            params = binding["params"]
            action = catalog["actions"][binding["action"]]
            resolved_fields(params, state)  # 动态参数可以是尚未完成的输入，只在用户执行动作时验证其值。
            if not any(isinstance(v, dict) and "$state" in v for v in params.values()):
                spec_validator(action["params"]).validate(params)
        children = list(node["children"])
        for slot in node.get("slots", {}).values():
            children.extend(slot)
        todo.extend((child, depth + 1) for child in children)
    if len(seen) != len(elements):
        raise ValueError("界面包含游离元素")


def progress_contract():
    """Small read-only subset shared with the chat-x progress example."""
    props = {
        "type": "object",
        "required": ["percent"],
        "properties": {"percent": {"type": "number", "minimum": 0, "maximum": 100}},
        "additionalProperties": False,
    }
    node = {
        "type": "object",
        "required": ["type", "props", "children"],
        "properties": {"type": {"const": "bk.Progress"}, "props": props, "children": {"const": []}},
        "additionalProperties": False,
    }
    return {
        "prompt": (
            "在正文中说明业务结论。仅有明确的进度百分比时，才可附加一个顶层 generative_ui 代码块，"
            "用实际百分比（0 到 100）替换示例值。\n```generative_ui\n"
            '{"root":"p","elements":{"p":{"type":"bk.Progress","props":{"percent":72},"children":[]}}}\n```'
        ),
        "catalog": {"components": {"bk.Progress": {"props": props}}, "actions": {}},
        "schema": {
            "type": "object",
            "required": ["root", "elements"],
            "additionalProperties": False,
            "properties": {
                "root": {"type": "string"},
                "elements": {"type": "object", "maxProperties": 1, "additionalProperties": node},
            },
        },
    }


class UIContract:
    """Read agent_info["generative_ui"] for top-level AG-UI requests.

    Omit or set false to disable. True selects the progress-only example.
    For a business assistant pass the trusted exportAgentContract result:
    prompt (prompt.md text), catalog (catalog.json), schema (spec.schema.json).
    """

    def __init__(self, contract):
        self.prompt = contract["prompt"]
        self.catalog = contract["catalog"]
        self.validator = spec_validator(contract["schema"])

    @classmethod
    def for_request(cls, agent_info, options):
        settings = (agent_info or {}).get("generative_ui")
        if not settings or not options.stream or options.legacy_streaming or options.spawned_by is not None:
            return None
        if settings is True:
            return cls(progress_contract())
        try:
            if not isinstance(settings["prompt"], str) or not settings["prompt"].strip():
                raise ValueError("Missing UI prompt")
            if not isinstance(settings["catalog"]["components"], dict) or not isinstance(settings["schema"], dict):
                raise ValueError("Invalid UI contract")
            Draft202012Validator.check_schema(settings["schema"])
            for component in settings["catalog"]["components"].values():
                Draft202012Validator.check_schema(component["props"])
            for action in settings["catalog"].get("actions", {}).values():
                Draft202012Validator.check_schema(action["params"])
            return cls(settings)
        except (KeyError, TypeError, ValueError, AttributeError, SchemaError):
            logger.warning("Invalid generative_ui contract, skipping UI generation")
            return None

    def prepare_messages(self, messages):
        result = [SystemMessage(content=self.prompt)]
        for message in messages:
            if isinstance(message, AIMessage) and isinstance(message.content, str):
                message = message.model_copy(update={"content": strip_ui(message.content)})
            result.append(message)
        return result

    def accepts(self, content):
        try:
            validate_output(json.loads(content), self.validator, self.catalog)
        except (
            ValidationError,
            Unresolvable,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OverflowError,
            RecursionError,
        ) as exc:
            logger.warning("Rejected generative_ui block: %s", type(exc).__name__)
            return False
        return True


def strip_ui(text):
    """Remove only top-level assistant UI blocks from a model history copy."""
    if "generative_ui" not in text:
        return text
    lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines(keepends=True)
    for token in MARKDOWN.parse(text):
        if token.type == "fence" and token.level == 0 and token.info.strip() == "generative_ui":
            start, end = token.map
            lines[start:end] = [""] * (end - start)
    return "".join(lines)


class UIStream:
    """Hold only possible fence prefixes and UI blocks. Never publish an unvalidated spec."""

    def __init__(self, contract):
        self.contract = contract
        self.output = ""
        self.line = ""
        self.opening = ""
        self.marker = ""
        self.block = ""
        self.oversized = False
        self.passthrough = False
        self.has_ui = False

    def _block_line(self, complete: bool) -> str:
        if len(self.block) + len(self.line) > MAX_BLOCK_SIZE:
            self.oversized = True
            self.block = ""
        if not complete:
            if len(self.line) > MAX_BLOCK_SIZE:
                # Keep a non-marker prefix while discarding the rest of this oversized line.
                self.line = "x"
            return ""
        line, self.line = self.line, ""
        closing = re.fullmatch(r" {0,3}(~+|\x60+)[ \t]*\r?\n?", line)
        if not closing or not closing[1].startswith(self.marker):
            if not self.oversized:
                self.block += line
            return ""
        accepted = not self.oversized and self.contract.accepts(self.block)
        result = self.opening + self.block + line if accepted else ""
        self.marker = self.block = self.opening = ""
        self.oversized = False
        return result

    def _open_block(self, preceding: str) -> bool:
        # Parse only candidate openings. A nested Markdown example remains ordinary text.
        tokens = MARKDOWN.parse(preceding + self.line)
        if not tokens:
            return False
        last = tokens[-1]
        if last.type != "fence" or last.level or last.info.strip() != "generative_ui" or last.content:
            return False
        self.has_ui = True
        self.marker = last.markup
        self.opening, self.line = self.line, ""
        return True

    def feed(self, delta: str, *, final: bool = False) -> str:
        emitted = []
        for part in re.findall(r"[^\n]*\n|[^\n]+$", delta) or [""]:
            self.line += part
            complete = self.line.endswith("\n") or final
            if self.marker:
                emitted.append(self._block_line(complete))
                continue
            if not self.passthrough and re.match(r"^ {0,3}([~\x60]|$)", self.line):
                if not complete:
                    continue
                if self.line.strip().endswith("generative_ui") and self._open_block(self.output + "".join(emitted)):
                    continue
            emitted.append(self.line)
            self.line = ""
            self.passthrough = not complete
        result = "".join(emitted)
        self.output += result
        return result


class UIEventFilter:
    """Keep the internal ChatModelEnd payload in sync with published text."""

    def __init__(self, contract):
        self.contract = contract
        self.streams = {}

    def process(self, event):
        if event.type == EventType.TEXT_MESSAGE_CONTENT:
            stream = self.streams.get(event.message_id)
            if stream is None:
                stream = self.streams[event.message_id] = UIStream(self.contract)
            delta = stream.feed(event.delta)
            if delta:
                yield event.model_copy(update={"delta": delta})
            return

        model_end = event.type == EventType.CUSTOM and event.name == SessionPersistenceEventNames.ChatModelEnd.value
        if model_end or event.type == EventType.TEXT_MESSAGE_END:
            message_id = event.value["message_id"] if model_end else event.message_id
            stream = self.streams.get(message_id)
            if stream:
                tail = stream.feed("", final=True)
                if tail:
                    yield TextMessageContentEvent(
                        type=EventType.TEXT_MESSAGE_CONTENT, message_id=message_id, delta=tail
                    )
            if model_end:
                self.streams.pop(message_id, None)
                content = event.value["content"]
                if stream and stream.has_ui:
                    content = stream.output
                elif "generative_ui" in content:
                    stream = UIStream(self.contract)
                    stream.feed(content)
                    stream.feed("", final=True)
                    content = stream.output
                event = event.model_copy(update={"value": {**event.value, "content": content}})
        yield event
