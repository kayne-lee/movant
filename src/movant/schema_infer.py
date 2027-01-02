"""Infer simplified JSON Schemas from recorded API traffic when OpenAPI specs are incomplete."""

from __future__ import annotations

from typing import Any


def _infer_type(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, int):
        return "integer"
    if isinstance(val, float):
        return "number"
    if isinstance(val, str):
        return "string"
    if isinstance(val, list):
        return "array"
    if isinstance(val, dict):
        return "object"
    return "string"


def infer_schema(samples: list[Any], *, enum_threshold: int = 8) -> dict[str, Any]:
    """Infer a simplified JSON Schema from a list of observed JSON values."""
    if not samples:
        return {}

    nullable = any(s is None for s in samples)
    non_null = [s for s in samples if s is not None]
    if not non_null:
        return {"type": "null"}

    types = {_infer_type(s) for s in non_null}
    if types == {"integer", "number"}:
        types = {"number"}

    if len(types) > 1:
        type_list = sorted(types)
        if nullable:
            type_list.append("null")
        return {"type": type_list}

    t = next(iter(types))
    schema: dict[str, Any] = {"type": t}
    if nullable:
        schema["nullable"] = True

    if t == "integer":
        schema["minimum"] = min(non_null)
        schema["maximum"] = max(non_null)
    elif t == "number":
        schema["minimum"] = min(non_null)
        schema["maximum"] = max(non_null)
    elif t == "string":
        unique = sorted(set(non_null))
        if 1 < len(unique) <= enum_threshold and len(non_null) >= len(unique) * 2:
            schema["enum"] = unique
    elif t == "array":
        lengths = [len(x) for x in non_null]
        schema["minItems"] = min(lengths)
        schema["maxItems"] = max(lengths)
        flat_items = [item for arr in non_null for item in arr]
        if flat_items:
            schema["items"] = infer_schema(flat_items, enum_threshold=enum_threshold)
    elif t == "object":
        all_keys: set[str] = set()
        for obj in non_null:
            all_keys.update(obj.keys())
        props: dict[str, Any] = {}
        required: list[str] = []
        for k in sorted(all_keys):
            present = [obj[k] for obj in non_null if k in obj]
            if len(present) == len(non_null):
                required.append(k)
            props[k] = infer_schema(present, enum_threshold=enum_threshold)
        schema["properties"] = props
        if required:
            schema["required"] = required

    return schema


def infer_from_recordings(recordings: list[dict[str, Any]]) -> dict[str, Any]:
    """Infer request, record, and per-endpoint response schemas from recordings.json."""
    record_samples: list[Any] = []
    req_samples: list[Any] = []
    endpoint_samples: dict[str, list[Any]] = {}

    for rec in recordings:
        if isinstance(rec.get("records"), dict):
            record_samples.extend(rec["records"].values())
        if "req" in rec and rec["req"] is not None:
            req_samples.append(rec["req"])
        for call in rec.get("calls", []):
            key = f"{call.get('method', 'GET')} {call.get('path', '/')}"
            if call.get("json") is not None:
                endpoint_samples.setdefault(key, []).append(call["json"])

    result: dict[str, Any] = {}
    if record_samples:
        result["record_schema"] = infer_schema(record_samples)
    if req_samples:
        result["request_schema"] = infer_schema(req_samples)
    if endpoint_samples:
        result["response_schemas"] = {
            ep: infer_schema(vals) for ep, vals in sorted(endpoint_samples.items())
        }
    return result
