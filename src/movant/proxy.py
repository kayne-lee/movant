"""Lightweight HTTP recording proxy that captures upstream traffic into recordings.json."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .redact import redact_headers, redact_json, redact_query

HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)


def _decode_json_or_text(raw: bytes) -> tuple[Any, str | None]:
    if not raw:
        return None, None
    try:
        return json.loads(raw.decode("utf-8")), None
    except Exception:
        return None, raw.decode("utf-8", errors="replace")


class RecordingProxy:
    """Threaded HTTP reverse proxy that forwards to target_url and records redacted exchanges."""

    def __init__(
        self,
        target_url: str,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        out_path: Path | None = None,
        extra_redact_keys: set[str] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.target_url = target_url.rstrip("/")
        self.out_path = out_path
        self.extra_redact_keys = extra_redact_keys or set()
        self.timeout = timeout
        self._lock = threading.Lock()
        self.entries: list[dict[str, Any]] = []

        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _forward(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                target = f"{proxy.target_url}{parsed.path}"
                if parsed.query:
                    target = f"{target}?{parsed.query}"

                content_len = int(self.headers.get("Content-Length", "0") or "0")
                req_raw = self.rfile.read(content_len) if content_len > 0 else b""

                fwd_headers = {
                    k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP_HEADERS
                }

                req = urllib.request.Request(
                    target,
                    data=req_raw if req_raw else None,
                    headers=fwd_headers,
                    method=self.command,
                )

                now = int(time.time())
                try:
                    with urllib.request.urlopen(req, timeout=proxy.timeout) as resp:
                        status = resp.status
                        resp_raw = resp.read()
                        resp_headers = dict(resp.headers.items())
                except urllib.error.HTTPError as err:
                    status = err.code
                    resp_raw = err.read()
                    resp_headers = dict(err.headers.items()) if err.headers else {}
                except Exception as exc:
                    status = 502
                    resp_raw = json.dumps({"error": f"proxy upstream error: {exc}"}).encode("utf-8")
                    resp_headers = {"Content-Type": "application/json"}

                # Parse query dict
                qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                flat_query = {k: (v[0] if len(v) == 1 else v) for k, v in qs.items()}

                req_json, req_text = _decode_json_or_text(req_raw)
                resp_json, resp_text = _decode_json_or_text(resp_raw)

                call_record: dict[str, Any] = {
                    "method": self.command,
                    "path": parsed.path,
                    "query": redact_query(flat_query, proxy.extra_redact_keys),
                    "req_headers": redact_headers(dict(self.headers.items()), proxy.extra_redact_keys),
                    "body": redact_json(req_json, proxy.extra_redact_keys) if req_json is not None else req_text,
                    "status": status,
                    "resp_headers": redact_headers(resp_headers, proxy.extra_redact_keys),
                    "json": redact_json(resp_json, proxy.extra_redact_keys) if resp_json is not None else None,
                }
                if resp_text is not None:
                    call_record["raw_body"] = resp_text

                recording_entry = {
                    "records": {},
                    "req": {
                        "method": self.command,
                        "path": parsed.path,
                        "query": call_record["query"],
                        "body": call_record["body"],
                    },
                    "now": now,
                    "calls": [call_record],
                    "output": call_record["json"] if call_record["json"] is not None else resp_text,
                    "error": None if status < 500 else f"HTTP{status}",
                }

                proxy._record(recording_entry)

                # Relay response to client
                self.send_response(status)
                for k, v in resp_headers.items():
                    if k.lower() not in HOP_BY_HOP_HEADERS:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(resp_raw)))
                self.end_headers()
                if resp_raw:
                    self.wfile.write(resp_raw)

            do_GET = _forward
            do_POST = _forward
            do_PUT = _forward
            do_PATCH = _forward
            do_DELETE = _forward
            do_HEAD = _forward
            do_OPTIONS = _forward

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    @property
    def base_url(self) -> str:
        host, port = self.address
        return f"http://{host}:{port}"

    def _record(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.entries.append(entry)
            if self.out_path is not None:
                self.save(self.out_path)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.entries, indent=2) + "\n")

    def start_background(self) -> str:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def serve_forever(self) -> None:
        try:
            self._server.serve_forever()
        finally:
            if self.out_path is not None:
                with self._lock:
                    self.save(self.out_path)

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        if self.out_path is not None:
            with self._lock:
                self.save(self.out_path)
