"""Live/sandbox HTTP target adapter, output normalizer, and write-effect tracker."""

from __future__ import annotations

import copy
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
ISO_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)

DEFAULT_VOLATILE_KEYS = frozenset(
    {
        "request_id",
        "requestId",
        "trace_id",
        "traceId",
        "correlation_id",
        "correlationId",
    }
)


@dataclass
class Normalizer:
    """Normalizes non-deterministic values (UUIDs, ISO timestamps, volatile fields) before diffing."""

    ignore_fields: set[str] = field(default_factory=set)
    normalize_uuids: bool = False
    normalize_timestamps: bool = False
    normalize_default_ids: bool = True

    def apply(self, value: Any) -> Any:
        blocked = set(self.ignore_fields)
        if self.normalize_default_ids:
            blocked |= DEFAULT_VOLATILE_KEYS

        def _walk(v: Any) -> Any:
            if isinstance(v, dict):
                return {
                    k: "<IGNORED>" if k in blocked else _walk(item)
                    for k, item in v.items()
                }
            if isinstance(v, list):
                return [_walk(x) for x in v]
            if isinstance(v, str):
                if self.normalize_uuids and UUID_RE.match(v):
                    return "<UUID>"
                if self.normalize_timestamps and ISO_TS_RE.match(v):
                    return "<TIMESTAMP>"
            return v

        return _walk(copy.deepcopy(value))


class HttpTargetAdapter:
    """Forwards customer code's http.request() calls to a real HTTP base URL and tracks write effects."""

    def __init__(
        self,
        base_url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 15.0,
        normalizer: Normalizer | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.normalizer = normalizer
        self.write_effects: list[dict[str, Any]] = []

    def __call__(
        self,
        method: str,
        path: str,
        query: dict[str, Any],
        body: Any,
    ) -> tuple[int, Any]:
        url = f"{self.base_url}{path}"
        if query:
            qs = urllib.parse.urlencode(query, doseq=True)
            url = f"{url}?{qs}"

        req_headers = {"Accept": "application/json", **self.headers}
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")

        req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                raw = resp.read()
        except urllib.error.HTTPError as err:
            status = err.code
            raw = err.read()

        payload: Any = None
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                payload = raw.decode("utf-8", errors="replace")

        if method.upper() in MUTATING_METHODS:
            effect = {
                "method": method.upper(),
                "status": status,
                "body": self.normalizer.apply(body) if self.normalizer else copy.deepcopy(body),
            }
            self.write_effects.append(effect)

        return status, payload

    def effects(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self.write_effects)


class HttpSandbox:
    """Sandbox backed by live/staging HTTP endpoints instead of an in-process Python Provider."""

    def __init__(
        self,
        old_url: str | None,
        new_url: str,
        now: int,
        *,
        old_headers: dict[str, str] | None = None,
        new_headers: dict[str, str] | None = None,
        timeout: float = 15.0,
        normalizer: Normalizer | None = None,
    ) -> None:
        self.now = now
        self._old_adapter = (
            HttpTargetAdapter(old_url, headers=old_headers, timeout=timeout, normalizer=normalizer)
            if old_url
            else None
        )
        self._new_adapter = HttpTargetAdapter(
            new_url, headers=new_headers, timeout=timeout, normalizer=normalizer
        )

    def old(self, method: str, path: str, query: dict[str, Any], body: Any) -> tuple[int, Any]:
        if self._old_adapter is None:
            from .models import OldUnavailable

            raise OldUnavailable("Old HTTP URL is not configured.")
        return self._old_adapter(method, path, query, body)

    def new(self, method: str, path: str, query: dict[str, Any], body: Any) -> tuple[int, Any]:
        return self._new_adapter(method, path, query, body)

    def converted(self, method: str, path: str, query: dict[str, Any], body: Any) -> tuple[int, Any]:
        return 501, {"error": "no converter configured for live HTTP sandbox"}

    def old_effects(self) -> list[dict[str, Any]]:
        return self._old_adapter.effects() if self._old_adapter else []

    def new_effects(self) -> list[dict[str, Any]]:
        return self._new_adapter.effects()

    def effects(self) -> list[dict[str, Any]]:
        # Returns whichever adapter was used on this sandbox instance
        if self._old_adapter and self._old_adapter.write_effects:
            return self._old_adapter.effects()
        return self._new_adapter.effects()
