"""Command-line interface for Movant."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .models import Verdict
from .runner import MigrationCase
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

    verify_p = sub.add_parser("verify", help="Verify an API migration case directory")
    verify_p.add_argument("case_dir", type=Path, help="Path to the migration case folder")
    verify_p.add_argument("--probes", type=Path, default=None, help="Optional JSON file of adversarial test worlds")
    verify_p.add_argument("--worlds", type=int, default=80, help="Number of fuzzed worlds to generate (default: 80)")
    verify_p.add_argument("--seed", type=int, default=1, help="Random seed for deterministic fuzzing (default: 1)")
    verify_p.add_argument("--budget", type=int, default=2000, help="Max code executions (default: 2000)")
    verify_p.add_argument("--json", dest="as_json", action="store_true", help="Output JSON report")

    args = parser.parse_args(argv)

    if args.command == "verify":
        case = MigrationCase(args.case_dir, budget=args.budget)
        probes = _load_probes(args.probes, case.id) if args.probes else None
        report = verify_case(case, probes=probes, fuzz_worlds=args.worlds, seed=args.seed)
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

    return 0


if __name__ == "__main__":
    sys.exit(main())
