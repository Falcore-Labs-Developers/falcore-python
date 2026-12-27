"""Describe the tools your editor or plugin can run, in plain Python, without writing JSON Schema by hand.

    from falcore import Param, Tool

    place_clip = Tool(
        name="place_clip",
        description="Place a clip on the timeline",
        params=[
            Param("file_id", "string", "The file to place", required=True),
            Param("start", "number", "Start time in seconds", required=True),
            Param("track", "integer", "Track number"),
        ],
    )
    catalyst.tools.register([place_clip])

A `Tool` is turned into the JSON the API expects (`{name, description, input_schema}`) only when it is sent. Plain dicts in that shape
are accepted everywhere a `Tool` is, so nothing written before this module existed needs to change.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .. import _validate as V

DEFAULT_CLIENT_ID = "sdk"
"""The tool-set name used when you do not give one. A tool set is `client_id` plus the session it belongs to."""

JSON_TYPES = ("string", "number", "integer", "boolean", "array", "object", "null")
_PY_TYPES: dict[Any, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}
MAX_ID = 160


def scope_id(client_id: str, session_id: str) -> str:
    """The `client_id` that goes on the wire for tools that belong to one session: `<client_id>:<session_id>`.

    The API keeps tools per account and `client_id`. Putting the session into that identifier is how one session's tools stay apart from
    another's without the server having to know about sessions. The SDK does this for every call, so you normally never see it; it is shown
    in `tools.list()` results and is what you would send yourself when calling the HTTP API directly.
    """
    V.identifier("client_id", client_id)
    V.identifier("session_id", session_id)
    wire = f"{client_id}:{session_id}"
    if len(wire) > MAX_ID:
        raise V.bad(
            "client_id",
            f"plus the session id must fit in {MAX_ID} characters, got {len(wire)} ({client_id!r} + ':' + session id).",
        )
    return wire


def _json_type(value: Any, field_name: str) -> str:
    kind = _PY_TYPES.get(value, value)
    if not isinstance(kind, str) or kind not in JSON_TYPES:
        raise V.bad(
            field_name,
            f"unknown type {value!r}. Use one of: {', '.join(JSON_TYPES)} (or str, int, float, bool, list, dict).",
        )
    return kind


@dataclass(frozen=True)
class Param:
    """One argument of a tool.

    `type` is a JSON type name (`string`, `number`, `integer`, `boolean`, `array`, `object`) or the matching Python type (`str`, `float`,
    ...). `required` arguments must always be given by the agent. `enum` restricts a value to a list. `items` is the type of the elements
    of an `array`. `default` is documentation for the agent; the API does not fill it in.
    """

    name: str
    type: Any = "string"
    description: str = ""
    required: bool = False
    enum: Sequence[Any] | None = None
    items: Any = None
    default: Any = None

    def schema(self) -> dict[str, Any]:
        if not isinstance(self.name, str) or not self.name.strip():
            raise V.bad("params", "every parameter needs a non-empty name.")
        out: dict[str, Any] = {"type": _json_type(self.type, f"params.{self.name}.type")}
        if self.description:
            out["description"] = self.description
        if self.enum is not None:
            out["enum"] = list(self.enum)
        if self.items is not None:
            if out["type"] != "array":
                raise V.bad(f"params.{self.name}.items", "is only meaningful for type 'array'.")
            out["items"] = {"type": _json_type(self.items, f"params.{self.name}.items")}
        if self.default is not None:
            out["default"] = self.default
        return out


@dataclass
class Tool:
    """A tool the agent can ask your editor or plugin to run.

    `name` is what the agent calls it, `description` tells the agent when to use it (write it for the agent). Give its arguments as
    `params` (a list of `Param`, or a dict `{"start": "number"}` / `{"start": {"type": "number", "description": "..."}}`), or hand over a
    ready-made JSON Schema as `input_schema`. Not both.
    """

    name: str
    description: str = ""
    params: Sequence[Param] | Mapping[str, Any] | None = None
    input_schema: Mapping[str, Any] | None = field(default=None, repr=False)

    def to_definition(self) -> dict[str, Any]:
        """The JSON the API takes: `{"name", "description", "input_schema"}`."""
        if not isinstance(self.name, str) or not self.name.strip():
            raise V.bad("name", "a tool needs a non-empty name.")
        if not isinstance(self.description, str):
            raise V.bad("description", "must be text.")
        if self.params is not None and self.input_schema is not None:
            raise V.bad("params", "give either params or input_schema, not both.")
        if self.input_schema is not None:
            schema: dict[str, Any] = dict(self.input_schema)
        else:
            schema = _object_schema(self.params)
        return {"name": self.name, "description": self.description, "input_schema": schema}


def _object_schema(params: Sequence[Param] | Mapping[str, Any] | None) -> dict[str, Any]:
    items: list[Param] = []
    if isinstance(params, Mapping):
        for name, spec in params.items():
            if isinstance(spec, Param):
                items.append(spec)
            elif isinstance(spec, Mapping):
                known = {"type", "description", "required", "enum", "items", "default"}
                extra = set(spec) - known
                if extra:
                    raise V.bad(f"params.{name}", f"unknown setting(s) {sorted(extra)}. Known: {sorted(known)}.")
                items.append(Param(name, **dict(spec)))
            else:
                items.append(Param(name, spec))
    elif params is not None:
        for p in params:
            if not isinstance(p, Param):
                raise V.bad("params", "must be a list of Param(...) or a dict of name to type.")
            items.append(p)
    names = [p.name for p in items]
    if len(set(names)) != len(names):
        raise V.bad("params", f"parameter names must be unique, got {names}.")
    schema: dict[str, Any] = {"type": "object", "properties": {p.name: p.schema() for p in items}}
    required = [p.name for p in items if p.required]
    if required:
        schema["required"] = required
    return schema


ToolLike = Tool | Mapping[str, Any]


def as_definitions(tools: ToolLike | Sequence[ToolLike]) -> list[dict[str, Any]]:
    """One tool or a list of them (`Tool` objects and/or ready-made dicts) as the list of dicts the API takes."""
    if isinstance(tools, (Tool, Mapping)):
        tools = [tools]
    out: list[dict[str, Any]] = []
    for tool in tools:
        if isinstance(tool, Tool):
            out.append(tool.to_definition())
        elif isinstance(tool, Mapping):
            if not isinstance(tool.get("name"), str) or not tool["name"].strip():
                raise V.bad("tools", "every tool needs a non-empty 'name'.")
            out.append(dict(tool))
        else:
            raise V.bad("tools", f"expected Tool or dict, got {type(tool).__name__}.")
    names = [d["name"] for d in out]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise V.bad("tools", f"tool names must be unique in one call, repeated: {dupes}.")
    return out
