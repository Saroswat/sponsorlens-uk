"""JSON-schema helpers for Claude structured outputs and strict tools."""

from typing import Any

from pydantic import BaseModel

_UNSUPPORTED_KEYS = {
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "pattern",
    "default",
    "title",
}


def _strictify(node: Any) -> Any:
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k in ("properties", "$defs"):  # keys here are names, not schema keywords
                out[k] = {name: _strictify(sub) for name, sub in v.items()}
            elif k not in _UNSUPPORTED_KEYS:
                out[k] = _strictify(v)
        if out.get("type") == "object" and "properties" in out:
            out["additionalProperties"] = False
            out["required"] = list(out["properties"])
        return out
    if isinstance(node, list):
        return [_strictify(v) for v in node]
    return node


def strict_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema accepted by structured outputs / strict tools: every object closed, every
    property required (optional ones are nullable), numeric/string constraints stripped
    (Pydantic re-checks them after the call)."""
    return _strictify(model.model_json_schema())
