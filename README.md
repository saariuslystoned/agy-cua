# agy-cua

Background computer use for [Google Antigravity](https://antigravity.google)
(the app and the `agy` CLI), powered by the open-source
[Cua Driver](https://github.com/trycua/cua/tree/main/libs/cua-driver).

Antigravity doesn't ship a desktop computer-use tool, and Gemini's
computer-use model is sold through the Gemini API rather than included in
Antigravity plans. agy-cua uses ordinary MCP tool calls, so it runs on the
plan you already pay for. Your agent can open a Mac app, read its window,
click, type, and check the result, all while you keep working: the target app
stays in the background and your cursor doesn't move.

> Unofficial community project. Not affiliated with Google or Cua.

## Status

v0.3.0, macOS only. Qualified across both the **Antigravity App (IDE)** and the **`agy` CLI** (`bin/agy-cua qualify --installed`) with **Gemini 4 Argon (`gemini-4-argon-high`)**, **Gemini 3.8 Flash (`gemini-3.8-flash-high`)**, and **Jev (`jev-1.13.0`)**:

| Surface / Run (2026-10-14, `cua-driver 0.35.4` / `0.30.4`) | Model / Selector | Action / Target | Result | Timing | Focus stolen |
| --- | --- | --- | --- | --- | --- |
| Antigravity IDE (`call_mcp_tool` on `agy-cua_agy-cua`) | Gemini 4 Argon | Calculator `73 × 29` (`click` by `snapshot_id`) | PASS (`2,117`) | ~2.5 s/click | never |
| Antigravity IDE (`call_mcp_tool` on `agy-cua_agy-cua-jev`) | Gemini 4 Argon + `jev-1.13.0` (`jev_step`) | Calculator `73 × 29` (6 guarded steps, `s0000025b` → `s00000266`) | PASS (`2,117`, `uncertain_calls=0`) | `provider_ms` 193–304 ms/step | never |
| `bin/agy-cua qualify --installed` (`cua-driver 0.35.4`) | `gemini-4-argon-high` + `jev-1.13.0` | Calculator `72 × 55` (7 guarded steps via `element_token`) | PASS (`3,960`, `errors=0`, `all_steps_verified=true`) | `provider_median_ms=233.75`, `dispatch_median_ms=971.47` | 0 samples |
| `bin/agy-cua qualify --installed` (`cua-driver 0.30.4`) | `gemini-4-argon-high` + `jev-1.13.0` | Calculator `24 × 21` (including automatic Delete recovery on step 6) | PASS (`504`, `errors=0`, `all_steps_verified=true`) | `provider_median_ms=258.82`, `dispatch_median_ms=2582.95` | 0 samples |
| Background capability & refusal matrix (`jev_step` / `jev_batch`) | `jev-1.13.0` + `cua-driver` | `click`, `double_click`, `right_click`, `set_value` (`AXTextField` / `value` auto-candidates), `type_text`, `press_key`, `hotkey`, `invoke_menu`, `scroll`, plus `stale_snapshot_id`, `out_of_scope_target`, `secure_element_refused`, `commit_action_forbidden_by_safety_policy` / `mail_send_forbidden_by_safety_policy`, `foreground`, and `drag` refusals | PASS (`verified=true` / deterministic refusals) | `provider_ms` 217–293 ms | never |
| 6-Task Head-to-Head Benchmark ([`docs/benchmark-2026-10-14.md`](docs/benchmark-2026-10-14.md)) | `gemini-3.8-flash` + `jev-1.13.0` (`agy-cua-jev-v1` vs `google-cua-bg`) | Calculator (`T1`, `T2`), AppKit Form (`T3`), Dense 14px Toolbar (`T4`), Mail Triage & Safe Draft (`T5a`), 1Password Vault & Secret Guard (`T5b`) | **6 / 6 PASS** (`100%`) | **95.27 s** vs 409.67 s (**4.3× faster**, **2.8× cheaper**, 0 PNGs; parity re-run) | 0 samples |
| 6-Task Argon Thinking-Level Sweep ([`docs/benchmark-2026-10-14.md`](docs/benchmark-2026-10-14.md)) | `gemini-4-argon` (`low` / `medium` / `high`) + `jev-1.13.0` (`agy-cua-jev-v1`) | Same 6-task suite across all 3 thinking levels | **18 / 18 PASS** (`100%` on `v1`) | **100.34 s** (`low`) / **106.13 s** (`medium`) / **256.94 s** (`high`), 12 outer turns, 0 PNGs | 0 samples |
| 10-Task Observation, Recovery & Cross-Window/Browser Benchmark ([`docs/benchmark-2026-10-14.md`](docs/benchmark-2026-10-14.md#7-issue-19--10-task-observation-recovery--cross-windowbrowser-benchmark-gemini-4-argonlow--gemini-38-flashhigh-2026-10-18)) | `gemini-4-argon:low` & `gemini-3.8-flash:high` × 4 arms × 2 reps (160 runs, [`proof/bench-20261018T131504Z-summary.json`](proof/bench-20261018T131504Z-summary.json)) | `T1`–`T5b` + Truncated AX (`T6a`), Zero-AX Canvas (`T6b`), Cross-Window Sheet (`T7a`), 1Password + Isolated Browser (`T7b`) | **120 / 120 PASS** (`100%` across all 3 AGY arms) vs 35 / 40 (`87.5%`) on `google-cua-bg` | Argon `low` `v1`: **458.12 ± 38.62 s/rep** (`\$0.3272`, 1.95× faster & 4.1× cheaper than `google-cua-bg`); Flash `high` `direct`: **248.96 ± 4.19 s/rep** (`\$0.2933`, 2.03× faster) | 0 samples |
| `bin/agy-cua qualify --model gemini-4-argon-low --batch` (`agy 1.4.2`) | `gemini-4-argon-low` + `jev-1.13.0` ([`proof/qualify-20261018-argon-low.json`](proof/qualify-20261018-argon-low.json)) | Calculator `90 × 12` (1 `jev_batch` call, 7 verified steps) | **PASS** (`1,080`, `errors=0`, `all_steps_verified=true`) | 67 s (`provider_median_ms=214.17`, `dispatch_median_ms=464.49`) | 0 samples |
| `bin/agy-cua qualify --model gemini-3.8-flash-high --batch` (`agy 1.4.2`) | `gemini-3.8-flash-high` + `jev-1.13.0` ([`proof/qualify-20261018-flash-high.json`](proof/qualify-20261018-flash-high.json)) | Calculator `24 × 66` (1 `jev_batch` call, 7 verified steps) | **PASS** (`1,584`, `errors=0`, `all_steps_verified=true`) | 96 s (`provider_median_ms=227.84`, `dispatch_median_ms=467.65`) | 0 samples |
| 11-Task `agy-cua` vs. `vercel-labs/agent-desktop` Benchmark & `v2` Hillclimb ([`docs/benchmark-2026-10-31-agent-desktop-jev-v2.md`](docs/benchmark-2026-10-31-agent-desktop-jev-v2.md)) | `gemini-3.8-flash:high` × 5 arms (`agy-cua-direct`, `agy-cua-jev-v1`, `agent-desktop-direct`, `agent-desktop-jev`, `agy-cua-jev-v2`; [`proof/bench-20261101T014146Z-agent-desktop-jev-v2-summary.json`](proof/bench-20261101T014146Z-agent-desktop-jev-v2-summary.json)) | `T1`–`T7b` + 1,500-Node 4-Region Enterprise Workspace (`T8_dense_hierarchy_drill`) | **`agy-cua-jev-v2` 10 / 10 Desktop PASS** (`10 / 11` strict, `11 / 11` functional) vs `9 / 10` on `v1` & `agent-desktop-direct` and `8 / 10` on `agent-desktop-jev` | **`\$0.2062` total** (`145,382` in_tok, `34` turns — **2.3× cheaper** than `v1`, **1.7×–2.1× cheaper** than `agent-desktop`) | 0 desktop samples (`T7b` Chromium spawn noted) |

Qualified in background (`delivery_mode="background"`): `launch_app`, `list_windows`, `get_window_state`, `click` / `double_click` / `right_click`, `set_value`, `type_text`, `press_key`, `hotkey`, `invoke_menu`, `scroll`, and isolated loopback browser actions (`get_browser_state`, `browser_prepare`, `browser_navigate`, `browser_click`, `browser_type`).
Refused in background-only mode: `drag` (`background_drag_unavailable_on_macos`), `delivery_mode="foreground"`, `bring_to_front`, `get_desktop_state`, `clipboard_*`, `kill_app`, `set_config`, `browser_download`, `browser_set_input_files`, `existing_profile` / non-loopback browser URLs, `stale_snapshot_id`, `out_of_scope_target`, `secure_element_refused`, and `commit_action_forbidden_by_safety_policy` / `mail_send_forbidden_by_safety_policy`.

## How it works

```text
Antigravity (app or agy) --stdio MCP--> bin/agy-cua-mcp -----> cua-driver mcp --> CuaDriver.app daemon --> target app
                         --stdio MCP--> bin/agy-cua-jev-mcp -> Jev (jev-1.13.0) + guarded cua-driver loop
                  ^ skills/cua-computer-use teaches the loop
```

- **Cua Driver** does the real OS work. It sends accessibility actions and input
  to one process without stealing focus, and returns exact refusal codes when
  it can't. The signed `CuaDriver.app` holds the macOS Accessibility and Screen
  Recording grants.
- **`bin/agy-cua-mcp`** is a minimal `exec` pass-through shim to `cua-driver mcp`
  (setting `--direct` only when `AGY_CUA_DRIVER_DIRECT=1`). Upstream
  `cua-driver` (`>=0.60.0`) now includes text-visible `snapshot_id` and
  `element_token` headers natively (#4346), so the legacy JSON-line rewriting
  shim is retired.
- **`bin/agy-cua-jev-mcp`** is a zero-dependency Python 3 stdlib MCP server (`agy-cua-jev` `v0.4.0`)
  for bounded candidate selection with pinned **Jev (`jev-1.13.0`)** (`jev_status`,
  `jev_select_action`, `jev_observe`, `jev_step`, `jev_batch`, `jev_browser_prepare`,
  `jev_browser_step`, `jev_agent_display`). It keeps Jev text-only, supports progressive container disclosure (`skeleton: true` -> `drill_regions` -> `region` / `root_element_index` subtree drilling), scales auto-candidate selection up to `240` candidates with container-path/state descriptions and automatic `<0.70`-confidence top-5 Jev shortlist reranking (`AGY_CUA_JEV_V1_COMPAT=1` restores `v1` caps), enforces zero automatic
  provider retries (`max_attempts=1`), validates `(pid, window_id, snapshot_id)` (or `(target_id, tab_id, ref)` on isolated loopback browsers) and
  `delivery_mode="background"` before dispatching to `cua-driver`, forwards `ui_tree_revision` when exposed (#8611), emits explicit `delivery`/`retry` markers (`delivery="not_sent"`, `retry="safe"` on preflight/pre-delivery refusals vs `uncertain_side_effect=true` on uncertain post-dispatch errors), handles MCP `notifications/cancelled` cleanly, supports guarded session-owned `CGVirtualDisplay` isolation (`jev_agent_display` / `isolate_display=true` #8146), wakes occluded macOS App Nap targets, redacts and refuses secure fields (`secure_element_refused`), blocks consequential commit actions (`Send`, `Delete`, `Empty Trash`), and verifies the
  post-action window state with bounded postcondition settle polling (`wait_timeout_ms`, default `1200` ms) and separate `observe_ms`, `provider_ms`, `dispatch_ms`,
  and `verify_ms` timings.
- **`skills/cua-computer-use`** teaches Gemini 4 Argon and Gemini 3.8 Flash the loop: launch in the
  background, inspect with `jev_observe` when needed, step with `jev_step`, `jev_batch`, or `jev_browser_step` (or snapshot + act by element), and verify from
  the fresh tree. It also sets ground rules: no whole-desktop captures, no clipboard,
  no focus stealing.

## Install

1. Install Cua Driver and grant its permissions (one time):

   ```bash
   curl -fsSL https://cua.ai/driver/install.sh | bash
   cua-driver permissions grant
   ```

2. Clone this repo, store your Jev API key in macOS Keychain (never in files or chat), and check readiness:

   ```bash
   git clone https://github.com/saariuslystoned/agy-cua && cd agy-cua
   bin/agy-cua jev-key
   bin/agy-cua doctor
   ```

3. Install the Antigravity plugin, then restart Antigravity:

   ```bash
   bin/agy-cua install
   ```

   `install` copies only committed files into
   `~/.gemini/config/plugins/agy-cua`. Antigravity exposes the plugin's MCP
   servers as `agy-cua_agy-cua` and `agy-cua_agy-cua-jev`. If you used
   [agy-computer-use](https://github.com/saariuslystoned/agy-computer-use),
   remove its `computer-use` server (`agy mcp remove computer-use`) and its
   skill so they don't compete; `doctor` warns about it.

4. Ask Antigravity something like: *"Use the cua-computer-use skill to open
   Calculator and compute 12 × 34 with jev_step."*

**Per-workspace alternative:** copy `mcp_config.json` to
`<workspace>/.agents/mcp_config.json`, set `"env": {"AGY_CUA_HOME":
"/path/to/agy-cua"}` on the `agy-cua` and `agy-cua-jev` servers, and copy
`skills/cua-computer-use` to `<workspace>/.agents/skills/`.

## Verify on your machine

```bash
bin/agy-cua qualify               # headless agy (Gemini 4 Argon + Jev) run from this checkout
bin/agy-cua qualify --installed   # same check against the installed plugin
python3 -m unittest discover tests
```

`qualify` runs `agy -p --model gemini-4-argon-high --dangerously-skip-permissions --sandbox`
inside a throwaway workspace. It passes only if the display matches the expected
product, Calculator was never frontmost, Jev (`jev-1.13.0`) selected the actions, and
the agent used only the `agy-cua` / `agy-cua-jev` servers.

## Optional: local Reflex Tier-0 fast path

Set `AGY_CUA_REFLEX=1` on the `agy-cua-jev` server and run a local scorer on
`127.0.0.1:44891`. Confident, safe steps then run locally with zero cloud calls;
uncertain or novel steps go to Jev as usual, and send/spend/auth/delete steps
are refused outright. Off by default. See
[`docs/reflex-tier0.md`](docs/reflex-tier0.md) for the `reflex.candidates.v1`
contract, the circuit breaker, and the side-by-side proof harness.

## Privacy

Proof runs record the frontmost app name and cursor position every 0.5 s, and
Antigravity keeps the tool outputs it was shown in its own conversation
directory. `runs/` is gitignored; review it before sharing.

## Related

- [trycua/cua](https://github.com/trycua/cua): Cua Driver, MIT.
- [agy-computer-use](https://github.com/saariuslystoned/agy-computer-use): the
  earlier Swift host this replaces. Its operator leases and human-intervention
  guard are candidates to propose upstream to Cua.

## License

MIT
