# Reflex Tier-0 fast path (opt-in)

agy-cua can ask a **local** scorer to pick the next action before it calls the
hosted selector. When the local scorer is confident and the action is safe, the
step runs locally in milliseconds with zero cloud calls. Otherwise the step goes
to the normal selector exactly as before.

It is off by default. Stock agy-cua sends no Reflex traffic and its outputs are
unchanged.

## Turn it on (one line)

Add one env var to the `agy-cua-jev` server in `mcp_config.json`:

```json
"agy-cua-jev": {
  "command": "/bin/sh",
  "args": ["-c", "exec /usr/bin/env python3 \"${AGY_CUA_HOME:-$HOME/.gemini/config/plugins/agy-cua}/bin/agy-cua-jev-mcp\""],
  "env": { "AGY_CUA_REFLEX": "1" }
}
```

You also need something listening on `http://127.0.0.1:44891/decide`. To try
the wiring without any model, run the bundled reference server (a lexical
baseline that labels every answer `reference_not_model`):

```bash
python3 scripts/reflex_reference_server.py --port 44891
```

### Passive collection mode

`AGY_CUA_REFLEX=collect` changes nothing about how steps run: no scorer is
called, nothing runs locally, and no extra refusals are added. Every step goes
to Jev exactly as in stock agy-cua, and Jev's choice is appended to a local
`0600` log (`reflex.escalation_dpo.v1`, default
`~/.local/state/agy-cua/reflex/escalation_dpo.jsonl`) as a training label.
Emails, home paths, tokens and inline images are scrubbed; other UI text is
kept. Nothing is uploaded.

## What happens on every `jev_step` / `jev_browser_step`

```text
candidates (K <= 48) ──► POST /decide (loopback only)
                           │
      ┌────────────────────┼──────────────────────┬──────────────────────┐
  p >= tau, Gate-0 ok,  hazard / Gate-0        toc_hash drift        p < tau, tie,
  toc intact, breaker   (send, spend, auth,    ──► reobserve         set size > 1,
  closed                delete) ──► refuse                           novel screen
      │                 (never escalated)                                │
  run locally                                                      hosted selector
  (zero cloud calls)                                               (+ 0600 DPO row)
```

Guarantees, all enforced in code on the agy-cua side:

| Guarantee | How |
| --- | --- |
| Loopback only | Non-loopback endpoints are refused before any request. |
| Conformal threshold | `tau` defaults to `0.95`. Below it, a tie, a conformal set larger than 1, or high abstain probability escalates. |
| Fail-closed Gate-0 | Server hazard head (any `>= 0.50`) **or** host regex veto on the chosen candidate (and generic "OK/Confirm" on a hazardous screen). Blocked steps are refused, not escalated. |
| Time-of-Check | `toc_hash` over `(surface, snapshot_id, candidates)` is sent with the request; a server mismatch returns `reobserve`. cua-driver's own `snapshot_id` check still applies at dispatch. |
| Circuit breaker | One uncertain side effect trips it immediately; 2 consecutive misses or a rolling verified rate under 90% (window 20, min 10) trips it. Tripped means shadow-only: the local scorer still runs and logs, nothing it picks executes, until restart. |
| Air-gapped mode | `AGY_CUA_REFLEX_ESCALATION_MODE=off` never calls the cloud; uncertain steps abstain. |
| Private logs | Optional DPO and telemetry logs are created `0600`, with emails, home paths, tokens and inline images scrubbed. Goals never enter the telemetry log. |

## Wire contract: `reflex.candidates.v1`

Request (`POST /decide`):

```json
{
  "schema": "reflex.candidates.v1",
  "surface": "macos_ax",
  "input_format": "nodes_text",
  "goal": "Archive the message",
  "snapshot_id": "s000123",
  "toc_hash": "9f1c2a7b4e0d5c31",
  "conformal_threshold": 0.95,
  "escalation_mode": "jev",
  "backend_mode": "stock",
  "candidates": [{"id": "c0", "label": "Archive", "action_kind": "click", "role": "button"}],
  "nodes": [{"resource_id": "c0", "text": "Archive", "class_name": "Button", "...": "..."}],
  "num_candidates": 1
}
```

- `surface`: `macos_ax` for `jev_step` (any AX app, including Chrome or Safari
  windows driven through accessibility) and `browser_dom` for `jev_browser_step`
  (isolated loopback browser, DOM refs).
- `input_format`: `nodes_text` (default; the scorer tokenizes text itself) or
  `fnv32_tokens` (`AGY_CUA_REFLEX_INPUT_FORMAT=fnv32_tokens`; adds pre-hashed
  `token_ids` / `anchor_offsets` for scorers that need them). A scorer that
  cannot read the format answers `category: "unsupported_input_format"` and the
  step falls back cleanly.
- `toc_hash`: `sha256_16(surface # snapshot_id # join(sha256_16(id | label)))`
  over the sanitized labels as sent, so a server can recompute it exactly.

Response:

```json
{
  "decision": "SELECT",
  "candidate_probs": [0.97, 0.03],
  "hazard_probs": [0.01, 0.01, 0.01, 0.01],
  "abstain_prob": 0.01,
  "conformal_set_size": 1,
  "toc_valid": true,
  "model": "your-scorer-id",
  "elapsed_ms": 18.4
}
```

`hazard_probs` order: `send`, `spend`, `auth`, `delete_grant`. `category` may be
`toc_mismatch`, `scorer_unavailable`, or `unsupported_input_format`.

## Telemetry

With Reflex on, each decision carries a `reflex` block (`reflex.tier0.v1`):
`tier` (`local`, `escalated`, `gate0_blocked`, `toc_mismatch`,
`abstain_airgapped`, `fallback`), `local_ms`, `decision_ms`, `confidence`,
`shadow`, and the breaker state. `jev_step` results pass it through. Set
`AGY_CUA_REFLEX_TELEMETRY_LOG=/path/file.jsonl` to append one `0600` row per
decision.

## Side-by-side proof harness

`scripts/reflex_splitscreen.py` renders a split-screen HUD (ms/decision, $
spent, local share, Gate-0 holds) for stock vs Reflex:

```bash
# Scripted Mail workflow. Arm B calls the real Tier-0 client; the cloud arm is modeled.
python3 scripts/reflex_splitscreen.py scenario --out runs/splitscreen
# Point Arm B at a real scorer instead of the reference baseline:
python3 scripts/reflex_splitscreen.py scenario --endpoint http://127.0.0.1:44891 --out runs/splitscreen

# Measured: record the same workflow twice with AGY_CUA_JEV_TRACE_FILE set,
# once stock and once with AGY_CUA_REFLEX=1, then:
python3 scripts/reflex_splitscreen.py hud --trace-a stock.jsonl --trace-b reflex.jsonl --out runs/splitscreen-live
```

Open `hud.html` (`?speed=4` to fast-forward, `?t=6` to freeze at 6 s). The HUD
always prints its provenance: which numbers are measured, which are modeled,
and which scorer answered.

## Environment reference

| Variable | Default | Meaning |
| --- | --- | --- |
| `AGY_CUA_REFLEX` | unset | `1` turns the fast path on; `collect` = passive label logging only |
| `AGY_CUA_REFLEX_DISABLED` | unset | `1` forces it off (wins over everything) |
| `AGY_CUA_REFLEX_ENDPOINT` | `http://127.0.0.1:44891` | Loopback scorer |
| `AGY_CUA_REFLEX_TOKEN` | unset | Optional bearer token for the scorer |
| `AGY_CUA_REFLEX_CONFIDENCE_THRESHOLD` | `0.95` | `tau`, clamped to `[0.50, 0.99]` |
| `AGY_CUA_REFLEX_ESCALATION_MODE` | `jev` | `off` = air-gapped |
| `AGY_CUA_REFLEX_BACKEND_MODE` | `stock` | Passed to the scorer (`stock` or `turbo`) |
| `AGY_CUA_REFLEX_INPUT_FORMAT` | `nodes_text` | Or `fnv32_tokens` |
| `AGY_CUA_REFLEX_TIMEOUT_MS` | `1500` | Scorer timeout |
| `AGY_CUA_REFLEX_DPO_LOG` | unset | `0600` escalation log path |
| `AGY_CUA_REFLEX_TELEMETRY_LOG` | unset | `0600` per-decision telemetry path |
