"""Automatic secret and token redaction for recorded HTTP traffic."""

from __future__ import annotations

import copy
import re
from typing import Any

REDACTED = "[REDACTED]"

SENSITIVE_HEADER_KEYS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "x-auth-token",
        "x-access-token",
        "x-secret-key",
        "api-key",
        "apikey",
        "cookie",
        "set-cookie",
    }
)

SENSITIVE_FIELD_RE = re.compile(
    r"(^|[_\-.])(password|passwd|secret|token|api[_\-]?key|access[_\-]?key|private[_\-]?key|client[_\-]?secret|auth|bearer|credential)s?($|[_\-.])",
    re.IGNORECASE,
)

BEARER_RE = re.compile(r"\b(Bearer|Basic|Token)\s+[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE)


def redact_headers(
    headers: dict[str, str],
    extra_keys: set[str] | None = None,
) -> dict[str, str]:
    """Return a copy of HTTP headers with sensitive values redacted."""
    blocked = SENSITIVE_HEADER_KEYS | {k.lower() for k in (extra_keys or set())}
    out: dict[str, str] = {}
    for k, v in headers.items():
        if k.lower() in blocked:
            out[k] = REDACTED
        else:
            out[k] = BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", str(v))
    return out


def redact_query(
    query: dict[str, Any],
    extra_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Return a copy of query parameters with sensitive keys redacted."""
    extra = {k.lower() for k in (extra_keys or set())}
    out: dict[str, Any] = {}
    for k, v in query.items():
        if k.lower() in extra or SENSITIVE_FIELD_RE.search(k):
            out[k] = REDACTED
        else:
            out[k] = copy.deepcopy(v)
    return out


def redact_json(
    value: Any,
    extra_keys: set[str] | None = None,
) -> Any:
    """Recursively redact sensitive keys and bearer-like strings in JSON values."""
    extra = {k.lower() for k in (extra_keys or set())}

    def _walk(v: Any) -> Any:
        if isinstance(v, dict):
            result: dict[str, Any] = {}
            for k, item in v.items():
                if isinstance(k, str) and (k.lower() in extra or SENSITIVE_FIELD_RE.search(k)):
                    result[k] = REDACTED
                else:
                    result[k] = _walk(item)
            return result
        if isinstance(v, list):
            return [_walk(x) for x in v]
        if isinstance(v, str):
            return BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", v)
        return v

    return _walk(value)
