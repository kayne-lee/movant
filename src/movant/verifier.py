"""Four-stage hybrid differential verifier for API migrations."""

from __future__ import annotations

import json
from typing import Any

from .http_runner import MUTATING_METHODS, Normalizer
from .models import BudgetExceeded, EvidenceReport, RunResult, Verdict
from .runner import MigrationCase
from .schema_gen import generate_worlds
from .schema_infer import infer_from_recordings


def _validate_converter(case: MigrationCase) -> tuple[bool, str, set[int]]:
    """Verify that the fallback converter faithfully reproduces all recorded old-API runs."""
    recorded_statuses: set[int] = set()
    for rec in case.recordings:
        for call in rec.get("calls", []):
            if "status" in call:
                recorded_statuses.add(int(call["status"]))

    if not case.recordings:
        return False, "no recordings available to validate converter", recorded_statuses

    for idx, rec in enumerate(case.recordings):
        fn_old = case.load("old")
        sb = case.sandbox(rec["records"], rec["now"])
        hit_501 = False

        def conv(method: str, path: str, query: dict[str, Any], body: Any) -> tuple[int, Any]:
            nonlocal hit_501
            st, payload = sb.converted(method, path, query, body)
            if st == 501:
                hit_501 = True
            return st, payload

        res = case.execute(fn_old, rec["req"], conv, rec["now"], sb.effects)
        if hit_501:
            return False, f"converter returned 501 on recording #{idx + 1}", recorded_statuses
        if (res.output, res.error) != (rec.get("output"), rec.get("error")):
            return (
                False,
                f"converter contradicts recording #{idx + 1}: got {(res.output, res.error)} vs {(rec.get('output'), rec.get('error'))}",
                recorded_statuses,
            )

    return True, "converter matched all recordings", recorded_statuses


def _is_suspect_converter_diff(
    old_res: RunResult,
    new_res: RunResult,
    recorded_statuses: set[int],
) -> str | None:
    """Detect when a converter-judged diff may actually be a converter defect."""
    for call in old_res.calls:
        if call.status >= 400 and recorded_statuses and call.status not in recorded_statuses:
            if not new_res.error:
                return f"converter returned unseen HTTP {call.status} while new code succeeded"
    return None


def _normalize_result(res: RunResult, normalizer: Normalizer | None) -> RunResult:
    if normalizer is None:
        return res
    return RunResult(
        output=normalizer.apply(res.output),
        error=res.error,
        calls=res.calls,
        effects=normalizer.apply(res.effects),
    )


def _write_calls(res: RunResult) -> list[dict[str, Any]]:
    return [
        {"method": c.method.upper(), "path": c.path, "status": c.status}
        for c in res.calls
        if c.method.upper() in MUTATING_METHODS
    ]


def _run_world(
    case: MigrationCase,
    world: dict[str, Any],
    converter_ok: bool,
    converter_reason: str,
    recorded_statuses: set[int],
    normalizer: Normalizer | None,
    allow_write_diff: bool,
) -> tuple[Verdict | None, str, int, set[str]]:
    """Run a single world (sequence of requests) on old vs new code."""
    fn_old = case.load("old")
    fn_new = case.load("new")
    sb_old = case.sandbox(world["records"], world["now"])
    sb_new = case.sandbox(world["records"], world["now"])

    compared = 0
    outputs: set[str] = set()

    for step_idx, req in enumerate(world["reqs"]):
        hit_501 = False

        def conv(method: str, path: str, query: dict[str, Any], body: Any) -> tuple[int, Any]:
            nonlocal hit_501
            st, payload = sb_old.converted(method, path, query, body)
            if st == 501:
                hit_501 = True
            return st, payload

        old_handler = sb_old.old if case.old_available else conv
        old_res = case.execute(fn_old, req, old_handler, world["now"], sb_old.effects)
        new_res = case.execute(fn_new, req, sb_new.new, world["now"], sb_new.effects)

        # Retired endpoint check is always an automatic FAIL regardless of judge
        if any(c.status == 410 for c in new_res.calls):
            return (
                Verdict.FAIL,
                f"new code called a retired endpoint (HTTP 410) on request #{step_idx + 1}",
                compared + 1,
                outputs,
            )

        if hit_501:
            break

        compared += 1
        old_norm = _normalize_result(old_res, normalizer)
        new_norm = _normalize_result(new_res, normalizer)
        outputs.add(json.dumps({"o": new_norm.output, "e": new_norm.error}, sort_keys=True))

        # Write-count divergence check (mutating HTTP calls)
        if not allow_write_diff:
            old_writes = _write_calls(old_res)
            new_writes = _write_calls(new_res)
            if len(old_writes) != len(new_writes):
                return (
                    Verdict.FAIL,
                    (
                        f"write-call count diverged on request #{step_idx + 1}: "
                        f"old made {len(old_writes)} write(s) {old_writes!r}, "
                        f"new made {len(new_writes)} write(s) {new_writes!r}"
                    ),
                    compared,
                    outputs,
                )

        same = (
            bool(old_norm.error) == bool(new_norm.error)
            and old_norm.output == new_norm.output
            and (allow_write_diff or old_norm.effects == new_norm.effects)
        )
        if not same:
            if not case.old_available:
                if not converter_ok:
                    return Verdict.CANT, f"difference found, but {converter_reason}", compared, outputs
                suspect = _is_suspect_converter_diff(old_res, new_res, recorded_statuses)
                if suspect:
                    return Verdict.CANT, f"difference may be a converter bug ({suspect})", compared, outputs
            return (
                Verdict.FAIL,
                (
                    f"behaviour differs on request #{step_idx + 1}: "
                    f"old=(output={old_norm.output!r}, error={old_norm.error!r}, effects={old_norm.effects!r}) "
                    f"new=(output={new_norm.output!r}, error={new_norm.error!r}, effects={new_norm.effects!r})"
                ),
                compared,
                outputs,
            )

    return None, "", compared, outputs


def verify_case(
    case: MigrationCase,
    *,
    probes: list[dict[str, Any]] | None = None,
    fuzz_worlds: int = 80,
    seed: int = 1,
    normalizer: Normalizer | None = None,
    allow_write_diff: bool = False,
) -> EvidenceReport:
    """Run Movant's 4-stage hybrid verification pipeline on a MigrationCase."""
    gaps: list[str] = []
    stages_run: list[str] = []
    eff_normalizer = normalizer or case.normalizer

    # Stage 1: Judge Integrity Gate
    stages_run.append("judge_gate")
    converter_ok = True
    converter_reason = ""
    recorded_statuses: set[int] = set()

    if case.old_available:
        judge = "old_api_http" if case.http_mode else "old_api"
    else:
        converter_ok, converter_reason, recorded_statuses = _validate_converter(case)
        judge = "converter_verified" if converter_ok else "converter_untrusted"
        gaps.append(
            "Old API was unavailable; judged via compatibility converter"
            + ("" if converter_ok else f" ({converter_reason})")
        )

    if allow_write_diff:
        gaps.append("Write-call count and effect diffs were explicitly allowed (--allow-write-diff)")

    worlds_tested = 0
    requests_compared = 0
    distinct_outputs: set[str] = set()

    def run_stage(stage_name: str, worlds: list[dict[str, Any]]) -> EvidenceReport | None:
        nonlocal worlds_tested, requests_compared
        stages_run.append(stage_name)
        for world in worlds:
            try:
                verdict, reason, compared, outs = _run_world(
                    case,
                    world,
                    converter_ok,
                    converter_reason,
                    recorded_statuses,
                    eff_normalizer,
                    allow_write_diff,
                )
            except BudgetExceeded:
                gaps.append(f"Execution budget ({case.budget} runs) reached during {stage_name}")
                return None
            worlds_tested += 1
            requests_compared += compared
            distinct_outputs.update(outs)
            if verdict is not None:
                return EvidenceReport(
                    case_id=case.id,
                    verdict=verdict,
                    reason=f"[{stage_name}] {reason}",
                    judge=judge,
                    stages_run=stages_run,
                    worlds_tested=worlds_tested,
                    requests_compared=requests_compared,
                    distinct_outputs=len(distinct_outputs),
                    witness=world if verdict == Verdict.FAIL else None,
                    gaps=gaps,
                )
        return None

    # Stage 2: Recording Replay
    rec_worlds = [
        {"records": r.get("records", {}), "reqs": [r["req"]], "now": r.get("now", 1750000000)}
        for r in case.recordings
    ]
    if rec_worlds:
        early = run_stage("recording_replay", rec_worlds)
        if early:
            return early
    else:
        gaps.append("No production recordings provided")

    # Stage 3: Adversarial Probes (AI-generated or user-supplied)
    if probes:
        early = run_stage("adversarial_probes", probes)
        if early:
            return early
    else:
        gaps.append("No adversarial probes supplied (--probes)")

    # Stage 4: Schema-Driven Differential Fuzzing (auto-infer schemas from recordings if absent)
    effective_info = dict(case.info)
    if not effective_info.get("record_schema") and not effective_info.get("request_schema") and case.recordings:
        inferred = infer_from_recordings(case.recordings)
        if inferred.get("record_schema") or inferred.get("request_schema"):
            effective_info.update({k: v for k, v in inferred.items() if k in ("record_schema", "request_schema")})
            gaps.append("Schemas were inferred from recordings (provider specs were absent)")

    if fuzz_worlds > 0 and (effective_info.get("record_schema") or effective_info.get("request_schema")):
        generated = generate_worlds(effective_info, case.recordings, count=fuzz_worlds, seed=seed)
        early = run_stage("schema_fuzzer", generated)
        if early:
            return early
    else:
        gaps.append("Schema fuzzing skipped (no schemas or fuzz_worlds=0)")

    if requests_compared == 0:
        return EvidenceReport(
            case_id=case.id,
            verdict=Verdict.CANT,
            reason="No requests could be compared between old and new code",
            judge=judge,
            stages_run=stages_run,
            worlds_tested=worlds_tested,
            requests_compared=0,
            distinct_outputs=0,
            gaps=gaps,
        )

    if not case.old_available and not converter_ok:
        return EvidenceReport(
            case_id=case.id,
            verdict=Verdict.CANT,
            reason=f"Could not trust converter judge: {converter_reason}",
            judge=judge,
            stages_run=stages_run,
            worlds_tested=worlds_tested,
            requests_compared=requests_compared,
            distinct_outputs=len(distinct_outputs),
            gaps=gaps,
        )

    return EvidenceReport(
        case_id=case.id,
        verdict=Verdict.PASS,
        reason=(
            f"Matched across {requests_compared} requests in {worlds_tested} worlds "
            f"({len(distinct_outputs)} distinct outputs)"
        ),
        judge=judge,
        stages_run=stages_run,
        worlds_tested=worlds_tested,
        requests_compared=requests_compared,
        distinct_outputs=len(distinct_outputs),
        gaps=gaps,
    )
