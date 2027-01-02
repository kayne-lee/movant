"""Command-line interface for Movant."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .http_runner import Normalizer
from .models import Verdict
from .proxy import RecordingProxy
from .runner import MigrationCase
from .schema_infer import infer_from_recordings
from .verifier import verify_case


def _load_probes(path: Path, case_id: str) -> list[dict[str, Any]]:
    data = json.loads(path.read_text())
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and case_id in data:
        return list(data[case_id])
    return []


def _format_text(report: dict[str, Any]) -> str:
    lines = [
        f"Case:      {report['case_id']}",
        f"Verdict:   {report['verdict']}",
        f"Judge:     {report['judge']}",
        f"Tested:    {report['requests_compared']} requests across {report['worlds_tested']} worlds "
        f"({report['distinct_outputs']} distinct outputs)",
        f"Stages:    {', '.join(report['stages_run'])}",
        f"Reason:    {report['reason']}",
    ]
    if report.get("gaps"):
        lines.append("Gaps:")
        for gap in report["gaps"]:
            lines.append(f"  - {gap}")
    if report.get("witness"):
        lines.append("Witness:")
        lines.append(json.dumps(report["witness"], indent=2))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="movant",
        description="Move to the new API. Keep the same behaviour.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # movant verify
    verify_p = sub.add_parser("verify", help="Verify an API migration case directory")
    verify_p.add_argument("case_dir", type=Path, help="Path to the migration case folder")
    verify_p.add_argument("--probes", type=Path, default=None, help="Optional JSON file of adversarial test worlds")
    verify_p.add_argument("--worlds", type=int, default=80, help="Number of fuzzed worlds to generate (default: 80)")
    verify_p.add_argument("--seed", type=int, default=1, help="Random seed for deterministic fuzzing (default: 1)")
    verify_p.add_argument("--budget", type=int, default=2000, help="Max code executions (default: 2000)")
    verify_p.add_argument("--old-url", default=None, help="Live/sandbox base URL for the old API version")
    verify_p.add_argument("--new-url", default=None, help="Live/sandbox base URL for the new API version")
    verify_p.add_argument(
        "--ignore-field",
        action="append",
        default=[],
        help="Volatile JSON field name to ignore when comparing outputs (repeatable)",
    )
    verify_p.add_argument("--normalize-uuids", action="store_true", help="Normalize UUID strings before comparing")
    verify_p.add_argument(
        "--normalize-timestamps",
        action="store_true",
        help="Normalize ISO-8601 timestamps before comparing",
    )
    verify_p.add_argument(
        "--allow-write-diff",
        action="store_true",
        help="Allow differences in mutating HTTP write counts or side effects",
    )
    verify_p.add_argument("--json", dest="as_json", action="store_true", help="Output JSON report")

    # movant record
    record_p = sub.add_parser("record", help="Run an HTTP recording proxy that captures redacted traffic")
    record_p.add_argument("--target", required=True, help="Upstream base URL to forward requests to")
    record_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    record_p.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787)")
    record_p.add_argument("--out", type=Path, default=Path("recordings.json"), help="Output recordings.json path")
    record_p.add_argument(
        "--redact-key",
        action="append",
        default=[],
        help="Additional header/query/JSON key to redact (repeatable)",
    )

    # movant infer-schema
    infer_p = sub.add_parser("infer-schema", help="Infer JSON schemas from a recordings.json file")
    infer_p.add_argument("recordings", type=Path, help="Path to recordings.json")
    infer_p.add_argument("--out", type=Path, default=None, help="Optional file path to write inferred schemas")

    args = parser.parse_args(argv)

    if args.command == "verify":
        use_norm = bool(args.ignore_field or args.normalize_uuids or args.normalize_timestamps or args.new_url)
        normalizer = (
            Normalizer(
                ignore_fields=set(args.ignore_field),
                normalize_uuids=args.normalize_uuids,
                normalize_timestamps=args.normalize_timestamps,
            )
            if use_norm
            else None
        )
        case = MigrationCase(
            args.case_dir,
            budget=args.budget,
            old_url=args.old_url,
            new_url=args.new_url,
            normalizer=normalizer,
        )
        probes = _load_probes(args.probes, case.id) if args.probes else None
        report = verify_case(
            case,
            probes=probes,
            fuzz_worlds=args.worlds,
            seed=args.seed,
            normalizer=normalizer,
            allow_write_diff=args.allow_write_diff,
        )
        payload = report.to_dict()
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(_format_text(payload))
        if report.verdict == Verdict.PASS:
            return 0
        if report.verdict == Verdict.FAIL:
            return 1
        return 2

    if args.command == "record":
        proxy = RecordingProxy(
            args.target,
            host=args.host,
            port=args.port,
            out_path=args.out,
            extra_redact_keys=set(args.redact_key),
        )
        print(f"Recording proxy listening on {proxy.base_url} -> {proxy.target_url} (writing to {args.out})")
        try:
            proxy.serve_forever()
        except KeyboardInterrupt:
            proxy.stop()
            print(f"\nStopped. Saved {len(proxy.entries)} recording(s) to {args.out}.")
        return 0

    if args.command == "infer-schema":
        data = json.loads(args.recordings.read_text())
        inferred = infer_from_recordings(data)
        text = json.dumps(inferred, indent=2)
        if args.out:
            args.out.write_text(text + "\n")
        else:
            print(text)
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
