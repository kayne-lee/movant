"""Execution harness for running old and new integration code side-by-side."""

from __future__ import annotations

import copy
import importlib.util
import itertools
import json
from pathlib import Path
from typing import Any, Callable

from .http_runner import HttpSandbox, Normalizer
from .models import BudgetExceeded, HttpCall, OldUnavailable, Response, RunResult

_mod_counter = itertools.count()


def _load_module(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(f"movant_target_{next(_mod_counter)}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load module from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HttpClient:
    """HTTP shim passed to target code's run(req, http) entrypoint."""

    def __init__(self, handler: Callable[[str, str, dict[str, Any], Any], tuple[int, Any]], now: int) -> None:
        self._handler = handler
        self._now = now
        self.calls: list[HttpCall] = []

    def now(self) -> int:
        return self._now

    def request(
        self,
        method: str,
        path: str,
        query: dict[str, Any] | None = None,
        body: Any = None,
    ) -> Response:
        q = copy.deepcopy(query or {})
        b = copy.deepcopy(body)
        status, payload = self._handler(method, path, q, b)
        self.calls.append(
            HttpCall(
                method=method,
                path=path,
                query=q,
                body=b,
                status=status,
                json=copy.deepcopy(payload),
            )
        )
        return Response(status, payload)


class Sandbox:
    """Isolated in-process provider instance holding records at a fixed timestamp."""

    def __init__(self, case: MigrationCase, records: dict[str, Any], now: int) -> None:
        self._case = case
        self.now = now
        self._provider = case._provider_mod.Provider(copy.deepcopy(records), now)

    def old(self, method: str, path: str, query: dict[str, Any], body: Any) -> tuple[int, Any]:
        if not self._case.old_available:
            raise OldUnavailable("Old API version is unavailable for this case.")
        return self._provider.old(method, path, query, body)

    def new(self, method: str, path: str, query: dict[str, Any], body: Any) -> tuple[int, Any]:
        return self._provider.new(method, path, query, body)

    def converted(self, method: str, path: str, query: dict[str, Any], body: Any) -> tuple[int, Any]:
        if self._case._converter_mod is None:
            return 501, {"error": "no converter provided"}
        return self._case._converter_mod.down(method, path, query, body, self._provider.new)

    def effects(self) -> list[Any]:
        return copy.deepcopy(self._provider.effects)


class MigrationCase:
    """Represents a self-contained API migration case directory (in-process or live HTTP)."""

    def __init__(
        self,
        folder: str | Path,
        *,
        budget: int = 2000,
        old_url: str | None = None,
        new_url: str | None = None,
        old_headers: dict[str, str] | None = None,
        new_headers: dict[str, str] | None = None,
        normalizer: Normalizer | None = None,
    ) -> None:
        self.dir = Path(folder)
        self.info: dict[str, Any] = json.loads((self.dir / "case.json").read_text())
        self.id: str = self.info["id"]
        self.old_url: str | None = old_url or self.info.get("old_url")
        self.new_url: str | None = new_url or self.info.get("new_url")
        self.http_mode: bool = bool(self.new_url)
        self.old_headers: dict[str, str] = old_headers or dict(self.info.get("old_headers", {}))
        self.new_headers: dict[str, str] = new_headers or dict(self.info.get("new_headers", {}))
        self.normalizer: Normalizer | None = normalizer

        if self.http_mode:
            self.old_available: bool = bool(self.old_url)
        else:
            self.old_available = bool(self.info.get("old_available", True))

        rec_path = self.dir / "recordings.json"
        self.recordings: list[dict[str, Any]] = json.loads(rec_path.read_text()) if rec_path.exists() else []
        self.source: dict[str, str] = {
            "old": (self.dir / "code_old.py").read_text(),
            "new": (self.dir / "code_new.py").read_text(),
        }
        provider_path = self.dir / "provider.py"
        if not self.http_mode:
            self._provider_mod = _load_module(provider_path)
        else:
            self._provider_mod = _load_module(provider_path) if provider_path.exists() else None
        conv_path = self.dir / "converter.py"
        self._converter_mod = _load_module(conv_path) if conv_path.exists() else None
        self.runs = 0
        self.budget = budget

    def load(self, which: str) -> Callable[[dict[str, Any], HttpClient], Any]:
        """Load a fresh copy of code_old.py or code_new.py (resets module-level state)."""
        return _load_module(self.dir / f"code_{which}.py").run

    def sandbox(self, records: dict[str, Any], now: int) -> Sandbox | HttpSandbox:
        if self.http_mode:
            assert self.new_url is not None
            return HttpSandbox(
                self.old_url,
                self.new_url,
                now,
                old_headers=self.old_headers,
                new_headers=self.new_headers,
                normalizer=self.normalizer,
            )
        return Sandbox(self, records, now)

    def execute(
        self,
        fn: Callable[[dict[str, Any], HttpClient], Any],
        req: dict[str, Any],
        handler: Callable[[str, str, dict[str, Any], Any], tuple[int, Any]],
        now: int,
        effects: Callable[[], list[Any]] | None = None,
    ) -> RunResult:
        self.runs += 1
        if self.runs > self.budget:
            raise BudgetExceeded(f"Exceeded execution budget of {self.budget} runs")
        http = HttpClient(handler, now)
        err: str | None = None
        out: Any = None
        try:
            raw = fn(copy.deepcopy(req), http)
            out = json.loads(json.dumps(raw))
        except OldUnavailable:
            raise
        except Exception as exc:
            err = type(exc).__name__
        return RunResult(out, err, http.calls, effects() if effects else [])
