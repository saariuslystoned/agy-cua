# Proof: Reflex Tier-0 drop-in (opt-in) — 2026-11-30

Branch `feat/reflex-tier0-dropin`, base `origin/main` @ `a013209`. Offline only:
no app was driven, no Jev call was made, no device or remote host was touched.

## What changed

- `scripts/reflex_fastpath.py`
  - Opt-in: `AGY_CUA_REFLEX=1` enables; unset means zero Reflex traffic and
    unchanged outputs. `AGY_CUA_REFLEX_DISABLED=1` still wins.
  - Default conformal threshold `tau` 0.80 → **0.95**.
  - `ReflexCircuitBreaker`: severe → immediate trip; 2 consecutive misses or
    rolling verified rate < 0.90 (window 20, min 10) → trip; tripped =
    shadow-only (still scores and logs DPO, never executes) until restart.
  - Wire contract: explicit `input_format` (`nodes_text` default, legacy
    `fnv32_tokens` opt-in) plus `candidates[]` in `reflex.candidates.v1` shape;
    `unsupported_input_format` falls back cleanly.
  - `toc_hash` computed over sanitized labels as sent, so servers can recompute.
  - Explicit `surface` (`browser_dom` for `jev_browser_step`; previously every
    step was classified `macos_ax` because browser requests use `window_id=1`).
  - `reflex.tier0.v1` telemetry block and optional `0600` telemetry log.
- `bin/agy-cua-jev-mcp`: wrapper attaches telemetry; `_record_trace` feeds step
  outcomes to the breaker; `jev_step` results carry the `reflex` block when
  present; browser decisions tagged `browser_dom`. Still stdlib-only.
- `scripts/reflex_reference_server.py`: loopback `/decide` contract exerciser
  (lexical baseline, every answer labeled `reference_not_model`), verifies
  `toc_hash`, rejects non-`nodes_text`.
- `scripts/reflex_splitscreen.py`: split-screen HUD harness (`scenario` with a
  modeled cloud arm; `hud` from two measured trace files).
- `docs/reflex-tier0.md`, README section.

## Commands and results

```text
python3 -m unittest discover tests
Ran 149 tests ... OK (skipped=2)        # baseline on main: 136 tests OK (skipped=2)

python3 scripts/reflex_splitscreen.py scenario --out runs/splitscreen-smoke
```

Scenario result: [`reflex-splitscreen-20261130-reference-summary.json`](reflex-splitscreen-20261130-reference-summary.json).

> This scenario run proves the wiring only. Arm A latency/cost is **modeled**
> (5,000 ms, $0.024 per decision) and Arm B was scored by the **reference
> lexical server, not a trained model**. Do not quote its speedup as a Reflex
> result.

Arm B tiers on the 8-step Mail workflow: 5 local, 2 Gate-0 holds (`spend`,
`send`), 1 escalation (ambiguous folder choice), 1 `toc_hash` re-observe after
injected UI drift (then local). Arm A: 2 hazardous actions reach dispatch with
no Gate-0.

## Not proven here

- Any live macOS app run with a trained scorer (needs a `macos_ax`-evaluated
  checkpoint; use `reflex_splitscreen.py hud` on two real traces).
- The phone-side loopback service still checks its own generation/node-hash
  fields; set `AGY_CUA_REFLEX_INPUT_FORMAT=fnv32_tokens` for it until it accepts
  `toc_hash` + `nodes_text`.
