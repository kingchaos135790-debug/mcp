"""Validate a local execution plan before its first side effect."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastmcp.exceptions import ToolError
from jsonschema import Draft202012Validator, validators
from pydantic import BaseModel, ConfigDict, Field

# A JSON Schema integer also matches 3.0, but strict int tools reject it.
StrictValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda checker, value: type(value) is int),
)
MAX_ACTIONS = 8
MAX_DELAY_MS = 60_000
CONTROL_TOOLS = frozenset({
    "call_toolset_tool", "get_toolset", "node_health", "list_devices",
    "device_health", "distributed_code_search",
})


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool_name: str = Field(min_length=1, max_length=128)
    toolset: str = Field(default="", max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)


class TimedAction(Action):
    offset_ms: int = Field(default=0, ge=0, le=MAX_DELAY_MS)
    after: list[int] = Field(default_factory=list, max_length=MAX_ACTIONS - 1)


@dataclass
class BoundAction:
    spec: TimedAction
    server: Any


async def prepare(resolve, actions: list[TimedAction], lead_ms: int):
    if not 1 <= len(actions) <= MAX_ACTIONS:
        raise ToolError(f"Use 1-{MAX_ACTIONS} actions")
    if type(lead_ms) is not int or not 0 <= lead_ms <= MAX_DELAY_MS:
        raise ToolError(f"Use a delay from 0 to {MAX_DELAY_MS} ms")
    bound, delays = [], []
    for i, action in enumerate(actions):
        if any(n < 0 or n >= i for n in action.after):
            raise ToolError(f"Action {i}: after must contain earlier zero-based indices")
        if len(set(action.after)) != len(action.after):
            raise ToolError(f"Action {i}: duplicate dependency")
        delay = max((delays[n] for n in action.after), default=lead_ms) + action.offset_ms
        if delay > MAX_DELAY_MS:
            raise ToolError("Cumulative scheduled delays must not exceed 60 seconds")
        delays.append(delay)
        name, group = action.tool_name, action.toolset
        if (group == "sync" or name in CONTROL_TOOLS or "." in name
                or "." in group or "device_id" in action.arguments):
            raise ToolError(f"Action {i}: nested routing, management or sync calls are unavailable")
        server = resolve(group)
        tool = await server.get_tool(name)
        if tool is None or tool.name != name:
            raise ToolError(f"Action {i}: unknown or unavailable tool {name!r}")
        schema = tool.parameters
        if "properties" in schema and "additionalProperties" not in schema:
            schema = {**schema, "additionalProperties": False}
        problem = next(StrictValidator(schema).iter_errors(action.arguments), None)
        if problem:
            where = ".".join(map(str, problem.absolute_path)) or "arguments"
            raise ToolError(f"Action {i}: {name} {where} failed schema check ({problem.validator})")
        bound.append(BoundAction(action, server))
    return bound
