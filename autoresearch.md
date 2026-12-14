# Autoresearch: agy-cua + agy-cua-jev Codex Computer Use Parity

## Objective
Optimize `bin/agy-cua-jev-mcp` so `agy-cua` + `agy-cua-jev` matches Codex Computer Use across background macOS desktop and isolated browser automation:
1. Single-step observe->act reliability & token efficiency (compact AX/DOM representation, low payload bytes, crisp `state_diff`).
2. Batching & reduced round-trips (`jev_batch`, `jev_browser_batch`, observation chaining, fast adaptive settle verification).
3. Stale-snapshot, stale-revision, element-shift & modal-sheet focus-drift recovery.
4. Browser + native parity, zero hanging subprocess timeouts, crisp structured `error_category` payloads.
5. Fast end-to-end step & dense-tree parse latency with 100% existing unit test pass rate.

## Metrics
- **Primary**: `composite_score` (0–1000, higher is better)
- **Hard Gate**: `existing_tests_pass=1` (100% green on `python3 -m unittest discover tests`)
- **Secondary**: `parity_pass_rate` (%), `median_step_ms` (ms), `settle_step_ms` (ms), `stdio_step_ms` (ms), `dense_parse_ms` (ms), `ax_payload_bytes` (bytes), `driver_round_trips` (count), `provider_calls` (count)

## How to Run
`./autoresearch.sh` — syntax check + full `unittest discover tests` gate + deterministic offline `scripts/bench_codex_parity.py`.

## Hard Constraints
- Keep `bin/agy-cua-mcp` a minimal pass-through shim to `cua-driver mcp`.
- Keep `bin/agy-cua-jev-mcp` dependency-free (Python 3 standard library only).
- Never read, print, log, or commit `typesafe-jev` Keychain secret or `TYPESAFE_API_KEY`.
- Never steal desktop focus or touch live foreground apps/browser.

## Summary of Wins (Baseline Trial 0 -> Final Trial 12)
| Metric | Baseline (Trial 0) | Final (Trial 12) | Improvement |
| --- | ---: | ---: | ---: |
| `composite_score` | `210.05` | **`726.91`** | **+516.86 pts (3.46×)** |
| `parity_pass_rate` | `11.11%` (1/9) | **`100.0%` (9/9)** | **+88.89 pp** |
| `ax_payload_bytes` | `181,388 B` | **`18,251 B`** | **9.94× smaller (-89.9%)** |
| `dense_parse_ms` | `87.83 ms` | **`32.80 ms`** | **2.68× faster (-62.7%)** |
| `settle_step_ms` | `105.98 ms` | **`30.89 ms`** | **3.43× faster (-70.9%)** |
| `stdio_step_ms` | `0.872 ms` | **`0.748 ms`** | **14.2% faster** |
| `driver_round_trips` | `42` | **`33`** | **-9 round-trips (-21.4%)** |
| `existing_tests_pass` | `1` (150 ok) | **`1` (155 ok)** | **100% green (+5 new tests)** |

## Experiment Log (`autoresearch.jsonl`)
| Trial | Status | `composite_score` | `parity_pass_rate` | `dense_parse_ms` | `settle_step_ms` | `ax_payload_bytes` | `driver_round_trips` | Hypothesis / Change |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 0 | baseline | 210.05 | 11.11% | 87.83 | 105.98 | 181,388 | 42 | Unmodified `HEAD` baseline |
| 1 | keep | 226.38 | 11.11% | 42.02 | 106.19 | 181,400 | 42 | Eliminate `O(N^2)` `_element_depth_and_toolbar`, static_records, static_texts dedup; single-pass markdown parse |
| 2 | keep | 246.28 | 11.11% | 47.34 | 102.13 | 59,776 | 42 | Compact MCP text JSON (`separators`, top-8 probs, pruned default element fields, deduped batch steps) |
| 3 | keep | 302.69 | 22.22% | 40.76 | 104.07 | 48,508 | 40 | Add secret-safe semantic `state_diff` to `jev_step` and `jev_browser_step` |
| 4 | keep | 363.43 | 22.22% | 41.85 | 30.94 | 48,511 | 40 | Adaptive exponential settle backoff (`25->45->75->100ms`) in `handle_step` and `handle_browser_step` |
| 5 | keep | 497.39 | 55.56% | 40.96 | 28.56 | 49,909 | 42 | Bounded deterministic stale-revision rebind (0 extra Jev calls) + modal-sheet safe re-select in `jev_step` + `jev_batch` |
| 6 | keep | 627.21 | 88.89% | 65.35 | 31.43 | 47,246 | 35 | Browser stale-ref recovery in `jev_browser_step` + guarded `jev_browser_batch` with observation chaining |
| 7 | keep | 684.74 | 100.0% | 47.07 | 31.08 | 47,249 | 33 | Persistent `DriverClient` selectors + non-blocking fast-path read/write + faster hung-process reap + `error_category` |
| 8 | keep | 685.12 | 100.0% | 50.17 | 28.84 | 47,255 | 33 | Precompile safety-gate & analyzer regexes, fast-path `_decode_md_escaped_str`, precomputed role sets, memoized `_parent_chain_info` (-20% calls) |
| 9 | keep | 689.14 | 100.0% | 40.73 | 30.49 | 47,257 | 33 | Fast-path `_coalesce_multiline_md_lines`, precompiled markdown regexes with early exits, O(1) indent stack |
| 10 | keep | 719.08 | 100.0% | 35.68 | 28.07 | 24,076 | 33 | Codex-style grouped compact AX element rendering in `_format_tool_result` (lossless `structuredContent`) |
| 11 | discard | 714.08 | 100.0% | 35.17 | 31.34 | 24,081 | 33 | Shallow `_raw_elements` ref + analyzer short-circuits + compact wire JSON (within noise floor; reverted for defensive immutability) |
| 12 | keep | 726.91 | 100.0% | 32.80 | 30.89 | 18,251 | 33 | Eliminate header-vs-JSON field duplication and default false/step noise in text rendering (lossless `structuredContent`) |
