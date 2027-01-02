# Movant

> Move to the new API. Keep the same behaviour.

When an API changes, Movant moves the affected software to the new version and produces evidence that it still behaves the same—plus an explicit list of what wasn't covered.

**Status:** `v0.2.0` — the core 4-stage differential verifier (`movant verify`), HTTP recording proxy (`movant record`), live/sandbox HTTP runner with write-effect diffing, and schema inference (`movant infer-schema`) are implemented. See [ROADMAP.md](ROADMAP.md) for upcoming milestones.

## Quickstart

Requires Python 3.11+ (zero external runtime dependencies).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .

# 1. Run Movant against the included undocumented rounding-drift example
movant verify examples/rounding_drift

# 2. Record real HTTP traffic with automatic secret/token redaction
movant record --target https://api.example.com --port 8787 --out recordings.json

# 3. Verify old vs. new code against live/sandbox HTTP endpoints
movant verify ./my-migration \
  --old-url http://127.0.0.1:8901 \
  --new-url http://127.0.0.1:8902 \
  --normalize-uuids --normalize-timestamps

# 4. Infer schemas from recordings when OpenAPI specs are incomplete
movant infer-schema recordings.json --out schemas.json
```

Exit codes:
- `0` — `PASS` (no differences found across tested worlds)
- `1` — `FAIL` (behavioural difference or retired-endpoint `410` call found, with counterexample witness)
- `2` — `CANT` (cannot verify honestly, e.g., old API unavailable and fallback converter is untrusted)

## How verification works

Movant runs a 4-stage hybrid pipeline selected from a 52-case blind benchmark (see [ROADMAP.md](ROADMAP.md)):

1. **Judge Integrity Gate:** Uses the old API when available. When the old API is off, validates the compatibility converter against production recordings and downgrades suspect converter errors to `CANT` instead of raising false alarms.
2. **Recording Replay:** Replays real production traffic first to fail fast on regressions or retired-endpoint (`410`) calls.
3. **Adversarial Probes (`--probes`):** Runs targeted edge-case worlds (config strings, domain logic, idempotency, case-sensitivity).
4. **Schema-Driven Differential Fuzzing:** Generates boundary values (zeros, nulls, empty/large lists, enums, rounding/date edges, multi-request sequences) to catch undocumented provider behaviour changes that static review misses.

## The bigger picture

1. **Describe the change:** old and new fields, changed behaviour, anything removed.
2. **Find the affected code**, and say "can't tell" when the answer isn't clear.
3. **Fix it** with an ordinary coding agent.
4. **Test it (`movant verify`):** run the old and fixed code on the same varied inputs and compare the results. *(Built first)*
5. **Hand over** a pull request with the evidence and a list of what wasn't covered. A person merges it.

## Why the name

In court, a movant is the party that makes a motion. Here, it makes the move: from the old API version to the new one, with evidence.
