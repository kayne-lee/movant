# Movant

> Move to the new API. Keep the same behaviour.

When an API changes, Movant moves the affected software to the new version and produces evidence that it still behaves the same—plus an explicit list of what wasn't covered.

**Status:** `v0.1.0` — the core 4-stage differential verification engine and CLI (`movant verify`) are implemented. See [ROADMAP.md](ROADMAP.md) for upcoming milestones.

## Quickstart

Requires Python 3.11+ (zero external runtime dependencies).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .

# Run Movant against the included undocumented rounding-drift example
movant verify examples/rounding_drift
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
