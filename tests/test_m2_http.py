"""End-to-end tests for M2: HTTP recording proxy, secret redaction, live HTTP runner, write diffing, and schema inference."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable

from movant.cli import main as cli_main
from movant.http_runner import Normalizer
from movant.models import Verdict
from movant.proxy import RecordingProxy
from movant.redact import REDACTED
from movant.runner import MigrationCase
from movant.schema_infer import infer_from_recordings
from movant.verifier import verify_case


def _start_test_server(handler_fn: Callable[[str, str, dict[str, str], Any], tuple[int, Any]]) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            body = json.loads(raw.decode("utf-8")) if raw else None
            status, resp_body = handler_fn(self.command, self.path, dict(self.headers.items()), body)
            out = json.dumps(resp_body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle
        do_PATCH = _handle
        do_DELETE = _handle

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}"


class M2HttpTests(unittest.TestCase):
    def test_recording_proxy_captures_and_redacts_secrets(self) -> None:
        def upstream(method: str, path: str, headers: dict[str, str], body: Any) -> tuple[int, Any]:
            return 200, {
                "ok": True,
                "echo_method": method,
                "access_token": "tok_live_supersecret_999",
                "user": {"name": "Alice", "api_key": "sk_live_12345"},
            }

        srv, upstream_url = _start_test_server(upstream)
        try:
            with TemporaryDirectory() as tmp:
                out_file = Path(tmp) / "recordings.json"
                proxy = RecordingProxy(upstream_url, out_path=out_file)
                proxy_url = proxy.start_background()
                try:
                    req = urllib.request.Request(
                        f"{proxy_url}/v1/orders?api_key=secret_q_val&limit=10",
                        data=json.dumps({"customer": "acme", "password": "hunter2"}).encode("utf-8"),
                        headers={
                            "Authorization": "Bearer live_bearer_token_123456",
                            "Content-Type": "application/json",
                            "X-API-Key": "top-secret-header",
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        live_body = json.loads(resp.read().decode("utf-8"))
                        # Live caller still receives real unredacted upstream body
                        self.assertEqual(live_body["access_token"], "tok_live_supersecret_999")
                finally:
                    proxy.stop()

                saved = json.loads(out_file.read_text())
                self.assertEqual(len(saved), 1)
                call = saved[0]["calls"][0]
                self.assertEqual(call["method"], "POST")
                self.assertEqual(call["path"], "/v1/orders")
                self.assertEqual(call["query"]["api_key"], REDACTED)
                self.assertEqual(call["query"]["limit"], "10")
                lower_headers = {k.lower(): v for k, v in call["req_headers"].items()}
                self.assertEqual(lower_headers["authorization"], REDACTED)
                self.assertEqual(lower_headers["x-api-key"], REDACTED)
                self.assertEqual(call["body"]["password"], REDACTED)
                self.assertEqual(call["body"]["customer"], "acme")
                self.assertEqual(call["json"]["access_token"], REDACTED)
                self.assertEqual(call["json"]["user"]["api_key"], REDACTED)
                self.assertEqual(call["json"]["user"]["name"], "Alice")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_live_http_verify_with_normalization_passes(self) -> None:
        def old_api(method: str, path: str, headers: dict[str, str], body: Any) -> tuple[int, Any]:
            if path.startswith("/v1/widgets"):
                return 200, {
                    "request_id": "req-old-111",
                    "generated_at": "2027-01-01T10:00:00Z",
                    "trace": "11111111-2222-3333-4444-555555555555",
                    "items": [{"name": "bolt", "cents": 250}],
                }
            return 410, {"error": "gone"}

        def new_api(method: str, path: str, headers: dict[str, str], body: Any) -> tuple[int, Any]:
            if path.startswith("/v2/widgets"):
                return 200, {
                    "request_id": "req-new-999",
                    "generated_at": "2027-01-02T23:59:59Z",
                    "trace": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                    "data": [{"title": "bolt", "amount_cents": 250}],
                }
            return 410, {"error": "retired"}

        srv_old, old_url = _start_test_server(old_api)
        srv_new, new_url = _start_test_server(new_api)
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "case.json").write_text(json.dumps({"id": "live_widgets"}))
                (root / "code_old.py").write_text(
                    "def run(req, http):\n"
                    "    r = http.request('GET', '/v1/widgets')\n"
                    "    return {'request_id': r.body['request_id'], 'at': r.body['generated_at'], 'trace': r.body['trace'], 'total': sum(x['cents'] for x in r.body['items'])}\n"
                )
                (root / "code_new.py").write_text(
                    "def run(req, http):\n"
                    "    r = http.request('GET', '/v2/widgets')\n"
                    "    return {'request_id': r.body['request_id'], 'at': r.body['generated_at'], 'trace': r.body['trace'], 'total': sum(x['amount_cents'] for x in r.body['data'])}\n"
                )
                (root / "recordings.json").write_text(
                    json.dumps([{"records": {}, "req": {"org": "acme"}, "now": 1750000000, "calls": []}])
                )

                # Without normalization, UUID + timestamp differ -> FAIL
                case_raw = MigrationCase(root, old_url=old_url, new_url=new_url)
                res_raw = verify_case(case_raw, fuzz_worlds=0)
                self.assertEqual(res_raw.verdict, Verdict.FAIL)

                # With normalization, volatile fields match -> PASS
                norm = Normalizer(normalize_uuids=True, normalize_timestamps=True)
                case_norm = MigrationCase(root, old_url=old_url, new_url=new_url, normalizer=norm)
                res_norm = verify_case(case_norm, fuzz_worlds=0, normalizer=norm)
                self.assertEqual(res_norm.verdict, Verdict.PASS)
                self.assertEqual(res_norm.judge, "old_api_http")
        finally:
            srv_old.shutdown()
            srv_old.server_close()
            srv_new.shutdown()
            srv_new.server_close()

    def test_write_call_count_divergence_auto_fails_unless_allowed(self) -> None:
        def old_api(method: str, path: str, headers: dict[str, str], body: Any) -> tuple[int, Any]:
            if method == "POST" and path == "/v1/notify":
                return 200, {"sent": True}
            return 404, {}

        def new_api(method: str, path: str, headers: dict[str, str], body: Any) -> tuple[int, Any]:
            if method == "POST" and path == "/v2/notify":
                return 200, {"sent": True}
            return 404, {}

        srv_old, old_url = _start_test_server(old_api)
        srv_new, new_url = _start_test_server(new_api)
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "case.json").write_text(json.dumps({"id": "write_count_case"}))
                (root / "code_old.py").write_text(
                    "def run(req, http):\n"
                    "    http.request('POST', '/v1/notify', body={'msg': req['msg']})\n"
                    "    return {'ok': True}\n"
                )
                # Buggy migration accidentally posts twice
                (root / "code_new.py").write_text(
                    "def run(req, http):\n"
                    "    http.request('POST', '/v2/notify', body={'msg': req['msg']})\n"
                    "    http.request('POST', '/v2/notify', body={'msg': req['msg']})\n"
                    "    return {'ok': True}\n"
                )
                (root / "recordings.json").write_text(
                    json.dumps([{"records": {}, "req": {"msg": "hello"}, "now": 1750000000, "calls": []}])
                )

                case = MigrationCase(root, old_url=old_url, new_url=new_url)
                res_fail = verify_case(case, fuzz_worlds=0)
                self.assertEqual(res_fail.verdict, Verdict.FAIL)
                self.assertIn("write-call count diverged", res_fail.reason)

                res_allowed = verify_case(MigrationCase(root, old_url=old_url, new_url=new_url), fuzz_worlds=0, allow_write_diff=True)
                self.assertEqual(res_allowed.verdict, Verdict.PASS)
        finally:
            srv_old.shutdown()
            srv_old.server_close()
            srv_new.shutdown()
            srv_new.server_close()

    def test_schema_inference_from_recordings(self) -> None:
        recordings = [
            {
                "records": {
                    "r1": {"status": "open", "amount": 100, "note": "hi"},
                    "r2": {"status": "closed", "amount": 500, "note": None},
                },
                "req": {"limit": 10, "filter": "open"},
                "calls": [
                    {"method": "GET", "path": "/v1/items", "status": 200, "json": {"items": [{"id": "1", "qty": 2}]}},
                ],
            },
            {
                "records": {
                    "r3": {"status": "open", "amount": 0, "note": "ok"},
                    "r4": {"status": "closed", "amount": 250},
                },
                "req": {"limit": 25, "filter": "closed"},
                "calls": [
                    {"method": "GET", "path": "/v1/items", "status": 200, "json": {"items": [{"id": "2", "qty": 5}]}},
                ],
            },
        ]
        inferred = infer_from_recordings(recordings)
        rec_s = inferred["record_schema"]
        self.assertEqual(rec_s["type"], "object")
        self.assertEqual(rec_s["properties"]["status"]["enum"], ["closed", "open"])
        self.assertEqual(rec_s["properties"]["amount"]["minimum"], 0)
        self.assertEqual(rec_s["properties"]["amount"]["maximum"], 500)
        self.assertTrue(rec_s["properties"]["note"]["nullable"])
        self.assertNotIn("note", rec_s["required"])
        self.assertIn("amount", rec_s["required"])
        self.assertIn("GET /v1/items", inferred["response_schemas"])

        # CLI smoke check for infer-schema
        with TemporaryDirectory() as tmp:
            rec_path = Path(tmp) / "recordings.json"
            out_path = Path(tmp) / "schemas.json"
            rec_path.write_text(json.dumps(recordings))
            code = cli_main(["infer-schema", str(rec_path), "--out", str(out_path)])
            self.assertEqual(code, 0)
            self.assertIn("response_schemas", json.loads(out_path.read_text()))


if __name__ == "__main__":
    unittest.main()
