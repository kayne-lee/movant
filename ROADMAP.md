# Movant Roadmap

> Move to the new API. Keep the same behaviour.

Movant starts with the hardest and most important piece first: **proving whether a migrated integration still behaves like the old one**—and saying "can't tell" honestly when the evidence isn't enough.

---

## Why this architecture

Before writing product code, we ran a blind benchmark of five verification methods across **52 API migration scenarios** (40 documented changes + 12 harder scenarios with longer code and undocumented provider behaviour):

| Method | Missed bugs (of 28) | False alarms (of 24) | Honest `CANT` (of 52) | Key limitation |
|---|---:|---:|---:|---|
| Recording replay | 6.67 | 1.00 | 2 | Misses untested branches, boundary values, and write/cache bugs |
| Code-guided fuzzer | 2.67 | 0.00 | 3 | Misses domain/config strings and multi-condition bugs |
| Schema-driven fuzzer | 2.00 | 0.00 | 3 | Misses semantic/domain strings; caught **6/6** undocumented changes |
| Static AI code review | 2.00 | 0.00 | 0 | Missed **2/6** undocumented provider changes (cannot observe live behaviour) |
| **Hybrid (Judge Gate + AI Probes + Schema Fuzzer)** | **0.00** | **0.00** | **3** | Requires a runnable harness and judge-integrity checks when the old API is off |

Every `CANT` in the hybrid result was a case where the old API was already switched off and the provider's compatibility converter was itself broken.

Movant's core verifier therefore uses a **4-stage pipeline**:
1. **Judge Integrity Gate** — use the old API when available; otherwise validate the converter against recordings and downgrade unexpected converter errors to `CANT`.
2. **Recording Replay** — fail fast on regressions against real production traffic or calls to retired (`410`) endpoints.
3. **Adversarial Probes** — run targeted edge-case worlds (domain strings, config values, multi-request sequences, idempotency, case-sensitivity).
4. **Schema-Driven Differential Fuzzing** — systematically test zeros, nulls, empty/large lists, enum variants, pagination boundaries, and rounding/date edges to catch undocumented API changes.

---

## Milestones

### M1 — Core Differential Verification Engine & CLI (`v0.1`) ✅
Build the standalone Python verifier and CLI (`movant verify`).
- [x] Core execution harness, side-effect comparison, and retired-endpoint (`410`) detection
- [x] Judge Integrity Gate (old API primary; recording-validated converter fallback with honest `CANT`)
- [x] Schema-driven differential fuzzer (boundary values, enums, pagination, multi-request sequences)
- [x] Adversarial probe loader (`--probes`) and structured evidence + coverage-gaps report (`PASS` / `FAIL` / `CANT`)
- [x] Runnable examples and automated test suite

### M2 — Real HTTP Record/Replay & Sandbox Adapters (`v0.2`) ✅
Move from in-process Python providers to real HTTP APIs.
- [x] HTTP recording proxy (`movant record`) to capture real production/staging traffic into Movant recordings with automatic secret redaction
- [x] Live/sandbox HTTP runner (`--old-url` / `--new-url`) comparing old vs. new endpoints with volatile field/UUID/timestamp normalization
- [x] Automatic write-call count and mutating payload diffing (`POST`/`PUT`/`PATCH`/`DELETE`), gated by `--allow-write-diff`
- [x] Automatic response/request schema inference (`movant infer-schema`) from recorded traffic when OpenAPI specs are incomplete

### M3 — AI Adversarial Probe Generator & Coverage Diagnostics (`v0.3`)
Automate Stage 3 and tighten the "what wasn't covered" report.
- [ ] Built-in probe generator that reads `code_old`, `code_new`, changelog, and schemas to emit targeted adversarial worlds
- [ ] Branch and endpoint coverage tracking to highlight untested code paths in the evidence report
- [ ] Counterexample shrinking (reduce a failing fuzzed world to the smallest readable witness)

### M4 — Multi-Language Runners & CI / PR Evidence (`v0.4`)
Meet teams where their integrations live.
- [ ] Node.js / TypeScript target runner alongside Python
- [ ] GitHub Action running `movant verify` on migration PRs
- [ ] Markdown PR evidence summary (verdict, minimal witness, inputs tested, explicit gaps)

### M5 — Discovery & End-to-End Migration Workflow (`v0.5`)
Connect verification to the full 5-step Movant loop.
- [ ] Affected call-site and config-value finder (with explicit "can't tell" when data crosses repo/library boundaries)
- [ ] End-to-end CLI workflow: describe change → find code → apply fix → verify → open PR with evidence
