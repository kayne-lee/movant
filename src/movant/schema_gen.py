"""Schema-driven world and request generator for differential fuzzing."""

from __future__ import annotations

import copy
import random
import string
from typing import Any


def _collect_pool(recordings: list[dict[str, Any]]) -> dict[str, list[Any]]:
    """Harvest real values (IDs, strings, numbers, timestamps) from production recordings."""
    pool: dict[str, list[Any]] = {"record_ids": [], "strings": [], "ints": [], "nows": []}

    def walk(val: Any) -> None:
        if isinstance(val, bool) or val is None:
            return
        if isinstance(val, int):
            pool["ints"].append(val)
        elif isinstance(val, str):
            pool["strings"].append(val)
        elif isinstance(val, list):
            for item in val:
                walk(item)
        elif isinstance(val, dict):
            for v in val.values():
                walk(v)

    for rec in recordings:
        if "now" in rec:
            pool["nows"].append(rec["now"])
        records = rec.get("records", {})
        if isinstance(records, dict):
            pool["record_ids"].extend(records.keys())
            walk(records)
        if "req" in rec:
            walk(rec["req"])

    # Deduplicate preserving order
    for key in pool:
        seen: list[Any] = []
        for item in pool[key]:
            if item not in seen:
                seen.append(item)
        pool[key] = seen
    return pool


def _gen_int(schema: dict[str, Any], rng: random.Random, boundary: bool) -> int:
    lo = schema.get("minimum", -100)
    hi = schema.get("maximum", 10000)
    if lo > hi:
        lo, hi = hi, lo
    edges = [v for v in (lo, hi, 0, 1, -1, 18, 3618, 378, 100, 1000) if lo <= v <= hi]
    if boundary and edges and rng.random() < 0.75:
        return rng.choice(edges)
    if edges and rng.random() < 0.35:
        return rng.choice(edges)
    return rng.randint(lo, hi)


def _gen_number(schema: dict[str, Any], rng: random.Random, boundary: bool) -> float:
    lo = float(schema.get("minimum", -100.0))
    hi = float(schema.get("maximum", 10000.0))
    edges = [v for v in (lo, hi, 0.0, 0.5, 1.005, -0.5, 1.0) if lo <= v <= hi]
    if boundary and edges and rng.random() < 0.7:
        return rng.choice(edges)
    return round(rng.uniform(lo, hi), 4)


def _gen_string(
    schema: dict[str, Any],
    rng: random.Random,
    pool: dict[str, list[Any]],
    boundary: bool,
) -> str:
    if "enum" in schema:
        return rng.choice(schema["enum"])

    # Reuse recorded strings (and case variants) to hit real IDs, emails, and case-sensitivity bugs
    candidates = pool.get("strings", [])
    if candidates and rng.random() < 0.55:
        s = rng.choice(candidates)
        if boundary and rng.random() < 0.45 and s != s.swapcase():
            return s.capitalize() if s.islower() else s.lower()
        return s

    if boundary and rng.random() < 0.3:
        return rng.choice(["", " ", "0", "Alice@Example.com", "alice@example.com", "héllo-🚀"])

    length = rng.randint(1, 12)
    return "".join(rng.choices(string.ascii_lowercase + string.digits + "-_", k=length))


def generate_value(
    schema: dict[str, Any],
    rng: random.Random,
    pool: dict[str, list[Any]],
    boundary: bool = False,
    depth: int = 0,
) -> Any:
    """Generate a single JSON value conforming to a simplified JSON Schema."""
    if not schema:
        return None

    if schema.get("nullable") and rng.random() < (0.35 if boundary else 0.15):
        return None

    if "enum" in schema:
        return rng.choice(schema["enum"])

    t = schema.get("type")
    if isinstance(t, list):
        if "null" in t and rng.random() < (0.35 if boundary else 0.15):
            return None
        non_null = [x for x in t if x != "null"]
        t = rng.choice(non_null) if non_null else "null"

    if t == "null":
        return None
    if t == "boolean":
        return rng.choice([True, False])
    if t == "integer":
        return _gen_int(schema, rng, boundary)
    if t == "number":
        return _gen_number(schema, rng, boundary)
    if t == "string":
        return _gen_string(schema, rng, pool, boundary)

    if t == "array":
        min_items = schema.get("minItems", 0)
        max_items = schema.get("maxItems", 30)
        if depth > 3:
            count = min_items
        elif boundary:
            choices = [c for c in (min_items, 0, 1, 2, 22, 26, max_items) if min_items <= c <= max_items]
            count = rng.choice(choices) if choices else min_items
        else:
            count = rng.randint(min_items, min(max_items, max(min_items, 6)))
        item_schema = schema.get("items", {})
        return [generate_value(item_schema, rng, pool, boundary, depth + 1) for _ in range(count)]

    if t == "object":
        props = schema.get("properties", {})
        required = set(schema.get("required", []))
        out: dict[str, Any] = {}
        for name, prop_schema in props.items():
            if name in required or rng.random() < (0.75 if boundary else 0.85):
                out[name] = generate_value(prop_schema, rng, pool, boundary, depth + 1)
        return out

    return None


def generate_worlds(
    case_info: dict[str, Any],
    recordings: list[dict[str, Any]],
    count: int,
    seed: int,
) -> list[dict[str, Any]]:
    """Generate a mix of mutated-recording worlds and schema-fuzzed worlds."""
    rng = random.Random(seed)
    pool = _collect_pool(recordings)
    record_schema = case_info.get("record_schema", {})
    request_schema = case_info.get("request_schema", {})
    base_now = pool["nows"][0] if pool["nows"] else 1750000000

    worlds: list[dict[str, Any]] = []

    for i in range(count):
        boundary = (i % 2 == 0)
        # Mix fresh schema-generated worlds with mutations of recorded worlds
        if recordings and i % 3 == 0:
            base = copy.deepcopy(rng.choice(recordings))
            records = copy.deepcopy(base.get("records", {}))
            now = base.get("now", base_now) + rng.choice([0, -1, 1, 3600, 86400, -86400])
            # Mutate 1-2 records or add an extra boundary record
            if record_schema:
                extra_id = f"rec-{i}-{rng.randint(10, 99)}"
                records[extra_id] = generate_value(record_schema, rng, pool, boundary=True)
            req1 = copy.deepcopy(base["req"])
            req2 = generate_value(request_schema, rng, pool, boundary=boundary) if request_schema else copy.deepcopy(req1)
            reqs = [req1, req2] if boundary else [req1]
        else:
            # Fresh schema-driven world
            n_records = rng.choice([0, 1, 2, 5, 12, 27]) if boundary else rng.randint(1, 8)
            records = {}
            rec_ids = list(pool["record_ids"])
            for j in range(n_records):
                rid = rec_ids[j] if j < len(rec_ids) and rng.random() < 0.5 else f"id-{i}-{j}"
                records[rid] = generate_value(record_schema, rng, pool, boundary=boundary)
            local_pool = dict(pool)
            local_pool["strings"] = list(records.keys()) + pool["strings"]
            now = base_now + rng.choice([0, -3600, 3600, 86400 * 7, 86400 * 180])
            n_reqs = 2 if (boundary and rng.random() < 0.4) else 1
            reqs = [generate_value(request_schema, rng, local_pool, boundary=boundary) for _ in range(n_reqs)]

        worlds.append({"records": records, "reqs": reqs, "now": now})

    return worlds
