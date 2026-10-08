"""A JSON-Schema subset validator for tool arguments (ADR 0005 item 4).

Supported, and nothing more: `type` (object, array, string, integer, number,
boolean, null, or a list of those), `properties` with `required`, `enum`,
`minimum`/`maximum` on numbers, and `items` on arrays. Every problem is
reported as a path and a reason; the registry turns the list into the text
the model sees.
"""

from __future__ import annotations

from typing import Any

_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def _describe(value: Any) -> str:
    return {dict: "object", list: "array", str: "string", bool: "boolean", int: "integer", float: "number",
            type(None): "null"}.get(type(value), type(value).__name__)


def validate(schema: dict, value: Any, path: str = "$") -> list[str]:
    """Every way `value` violates `schema`, as 'path: reason' strings; an empty
    list means valid. Unknown schema keywords are ignored."""
    errors: list[str] = []
    expected = schema.get("type")
    if expected is not None:
        allowed = [expected] if isinstance(expected, str) else list(expected)
        if not any(_TYPES.get(t, lambda v: False)(value) for t in allowed):
            errors.append(f"{path}: expected {' or '.join(allowed)}, got {_describe(value)}")
            return errors
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: must be one of {', '.join(repr(v) for v in schema['enum'])}, got {value!r}")
    if _TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: must be >= {schema['minimum']}, got {value}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: must be <= {schema['maximum']}, got {value}")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for name in schema.get("required", ()):
            if name not in value:
                errors.append(f"{path}.{name}: required")
        for name, sub in properties.items():
            if name in value:
                errors.extend(validate(sub, value[name], f"{path}.{name}"))
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            errors.extend(validate(schema["items"], item, f"{path}[{index}]"))
    return errors
