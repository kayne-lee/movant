"""Tests for Movant's 4-stage differential verifier and CLI."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from movant.cli import main as cli_main
from movant.models import Verdict
from movant.runner import MigrationCase
from movant.verifier import verify_case

EXAMPLE_DIR = Path(__file__).resolve().parents[1] / "examples" / "rounding_drift"


def _write_case(
    root: Path,
    *,
    case_json: dict,
    code_old: str,
    code_new: str,
    provider_py: str,
    recordings: list,
    converter_py: str | None = None,
) -> Path:
    (root / "case.json").write_text(json.dumps(case_json))
    (root / "code_old.py").write_text(code_old)
    (root / "code_new.py").write_text(code_new)
    (root / "provider.py").write_text(provider_py)
    (root / "recordings.json").write_text(json.dumps(recordings))
    if converter_py is not None:
        (root / "converter.py").write_text(converter_py)
    return root


class VerifierTests(unittest.TestCase):
    def test_example_catches_undocumented_rounding_drift(self) -> None:
        case = MigrationCase(EXAMPLE_DIR)
        report = verify_case(case, fuzz_worlds=60, seed=1)
        self.assertEqual(report.verdict, Verdict.FAIL)
        self.assertEqual(report.judge, "old_api")
        self.assertIn("schema_fuzzer", report.stages_run)
        self.assertIsNotNone(report.witness)

    def test_clean_migration_passes(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _write_case(
                Path(tmp),
                case_json={
                    "id": "clean_case",
                    "old_available": True,
                    "record_schema": {
                        "type": "object",
                        "required": ["n"],
                        "properties": {"n": {"type": "integer", "minimum": 0, "maximum": 50}},
                    },
                    "request_schema": {
                        "type": "object",
                        "required": ["scale"],
                        "properties": {"scale": {"type": "integer", "minimum": 1, "maximum": 5}},
                    },
                },
                code_old="def run(req, http):\n    r = http.request('GET', '/v1/items')\n    return {'sum': sum(x['n'] for x in r.body['items']) * req['scale']}\n",
                code_new="def run(req, http):\n    r = http.request('GET', '/v2/items')\n    return {'sum': sum(x['value'] for x in r.body['data']) * req['scale']}\n",
                provider_py=(
                    "class Provider:\n"
                    "    def __init__(self, records, now): self.r, self.effects = records, []\n"
                    "    def old(self, m, p, q, b): return (200, {'items': [{'n': v['n']} for v in self.r.values()]}) if p == '/v1/items' else (410, {})\n"
                    "    def new(self, m, p, q, b): return (200, {'data': [{'value': v['n']} for v in self.r.values()]}) if p == '/v2/items' else (410, {})\n"
                ),
                recordings=[
                    {
                        "records": {"a": {"n": 3}},
                        "req": {"scale": 2},
                        "now": 1750000000,
                        "calls": [{"method": "GET", "path": "/v1/items", "status": 200}],
                        "output": {"sum": 6},
                        "error": None,
                    }
                ],
            )
            report = verify_case(MigrationCase(root), fuzz_worlds=30, seed=1)
            self.assertEqual(report.verdict, Verdict.PASS)
            self.assertGreater(report.requests_compared, 20)

    def test_retired_endpoint_410_is_automatic_fail(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _write_case(
                Path(tmp),
                case_json={"id": "still_calls_old", "old_available": True},
                code_old="def run(req, http):\n    r = http.request('GET', '/v1/ping')\n    return {'ok': r.status == 200}\n",
                code_new="def run(req, http):\n    r = http.request('GET', '/v1/ping')\n    return {'ok': True}\n",
                provider_py=(
                    "class Provider:\n"
                    "    def __init__(self, records, now): self.effects = []\n"
                    "    def old(self, m, p, q, b): return (200, {})\n"
                    "    def new(self, m, p, q, b): return (410, {'error': 'retired'})\n"
                ),
                recordings=[
                    {
                        "records": {},
                        "req": {},
                        "now": 1750000000,
                        "calls": [{"method": "GET", "path": "/v1/ping", "status": 200}],
                        "output": {"ok": True},
                        "error": None,
                    }
                ],
            )
            report = verify_case(MigrationCase(root), fuzz_worlds=0)
            self.assertEqual(report.verdict, Verdict.FAIL)
            self.assertIn("410", report.reason)

    def test_broken_converter_returns_honest_cant(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _write_case(
                Path(tmp),
                case_json={"id": "broken_conv", "old_available": False},
                code_old="def run(req, http):\n    r = http.request('GET', '/v1/items')\n    return {'count': len(r.body['items'])}\n",
                code_new="def run(req, http):\n    r = http.request('GET', '/v2/items')\n    return {'count': len(r.body['items'])}\n",
                provider_py=(
                    "class Provider:\n"
                    "    def __init__(self, records, now): self.r, self.effects = records, []\n"
                    "    def old(self, m, p, q, b): return (410, {})\n"
                    "    def new(self, m, p, q, b): return (200, {'items': [k for k, v in self.r.items() if not v.get('archived')]})\n"
                ),
                converter_py=(
                    "def down(m, p, q, b, new):\n"
                    "    # Buggy converter returns an extra bogus item\n"
                    "    st, body = new('GET', '/v2/items', q, b)\n"
                    "    return st, {'items': body['items'] + ['ghost']}\n"
                ),
                recordings=[
                    {
                        "records": {"a": {"archived": False}},
                        "req": {},
                        "now": 1750000000,
                        "calls": [{"method": "GET", "path": "/v1/items", "status": 200}],
                        "output": {"count": 1},
                        "error": None,
                    }
                ],
            )
            report = verify_case(MigrationCase(root), fuzz_worlds=10)
            self.assertEqual(report.verdict, Verdict.CANT)
            self.assertEqual(report.judge, "converter_untrusted")

    def test_adversarial_probes_catch_semantic_bug(self) -> None:
        with TemporaryDirectory() as tmp:
            root = _write_case(
                Path(tmp),
                case_json={"id": "semantic_case", "old_available": True},
                code_old="def run(req, http):\n    r = http.request('POST', '/v1/run', body={'model': req['profile']})\n    return r.body\n",
                code_new="def run(req, http):\n    m = 'new-model' if req['profile'] != 'compliance' else 'retired-model'\n    r = http.request('POST', '/v2/run', body={'model': m})\n    return r.body\n",
                provider_py=(
                    "class Provider:\n"
                    "    def __init__(self, records, now): self.effects = []\n"
                    "    def old(self, m, p, q, b): return (200, {'ok': True})\n"
                    "    def new(self, m, p, q, b): return (200, {'ok': False}) if b['model'] == 'retired-model' else (200, {'ok': True})\n"
                ),
                recordings=[
                    {
                        "records": {},
                        "req": {"profile": "default"},
                        "now": 1750000000,
                        "calls": [{"method": "POST", "path": "/v1/run", "status": 200}],
                        "output": {"ok": True},
                        "error": None,
                    }
                ],
            )
            probes = [{"records": {}, "reqs": [{"profile": "compliance"}], "now": 1750000000}]
            report = verify_case(MigrationCase(root), probes=probes, fuzz_worlds=0)
            self.assertEqual(report.verdict, Verdict.FAIL)
            self.assertIn("adversarial_probes", report.reason)

    def test_cli_exit_code_on_example(self) -> None:
        exit_code = cli_main(["verify", str(EXAMPLE_DIR), "--worlds", "40", "--seed", "1", "--json"])
        self.assertEqual(exit_code, 1)


if __name__ == "__main__":
    unittest.main()
