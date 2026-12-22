#!/usr/bin/env python3
"""Deterministic, offline Codex-parity benchmark harness for agy-cua-jev.

Zero live desktop interaction, zero focus stealing, zero secrets.
Outputs structured `METRIC name=value` lines and a JSON summary when requested.
"""
import importlib.machinery
import importlib.util
import json
import os
import stat
import statistics
import subprocess
import sys
import tempfile
import textwrap
import time
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JEV_MCP = os.path.join(ROOT, "bin", "agy-cua-jev-mcp")


def load_jev_module():
    loader = importlib.machinery.SourceFileLoader("agy_cua_jev_mcp_bench", JEV_MCP)
    spec = importlib.util.spec_from_loader("agy_cua_jev_mcp_bench", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    # Isolate benchmark from host AGY_CUA_REFLEX settings
    mod._try_reflex_fastpath = None
    mod._reflex_tier0_block = None
    return mod


def build_dense_enterprise_tree(
    *,
    snapshot_id: str = "s0000aa01",
    ui_tree_revision: int = 100,
    table_rows: int = 420,
    inspector_status: str = "Ready",
    target_shift: int = 0,
) -> dict[str, Any]:
    """Build a deterministic ~1,500-node 4-region enterprise macOS AX snapshot."""
    elements: list[dict[str, Any]] = [
        {"element_index": 0, "role": "AXWindow", "label": "Enterprise Workspace"},
        {"element_index": 1, "role": "AXToolbar", "label": "Main Toolbar", "parent_index": 0},
        {"element_index": 2, "role": "AXButton", "label": "Refresh", "enabled": True, "parent_index": 1, "actions": ["AXPress"]},
        {"element_index": 3, "role": "AXButton", "label": "New Record", "enabled": True, "parent_index": 1, "actions": ["AXPress"]},
        {"element_index": 4, "role": "AXSearchField", "label": "Filter", "value": "", "enabled": True, "parent_index": 1, "actions": ["AXPress"]},
        {"element_index": 5, "role": "AXStaticText", "label": inspector_status, "value": inspector_status, "parent_index": 0},
    ]
    md_lines = [
        '- [0] AXWindow "Enterprise Workspace"',
        '  - [1] AXToolbar "Main Toolbar"',
        '    - [2] AXButton "Refresh" [actions=[press]]',
        '    - [3] AXButton "New Record" [actions=[press]]',
        '    - [4] AXSearchField "Filter" = ""',
        f'  - [5] AXStaticText = "{inspector_status}"',
    ]

    idx = 6
    if target_shift > 0:
        md_lines.append('  - AXGroup "Toast Banner"')
        for b in range(target_shift):
            elements.append({
                "element_index": idx,
                "role": "AXStaticText",
                "label": f"Notice {b}",
                "value": f"Notice {b}",
                "parent_index": 0,
            })
            md_lines.append(f'    - [{idx}] AXStaticText = "Notice {b}"')
            idx += 1

    # Region 1: Sidebar
    sidebar_idx = idx
    elements.append({"element_index": sidebar_idx, "role": "AXGroup", "label": "Navigation Sidebar", "parent_index": 0})
    md_lines.append(f'  - [{sidebar_idx}] AXGroup "Navigation Sidebar"')
    idx += 1
    for s in range(18):
        elements.append({
            "element_index": idx,
            "role": "AXButton",
            "label": f"Project {s:02d}",
            "enabled": True,
            "parent_index": sidebar_idx,
            "actions": ["AXPress"],
        })
        md_lines.append(f'    - [{idx}] AXButton "Project {s:02d}" [actions=[press]]')
        idx += 1

    # Region 2: Dense 420-row table (~1,260 nodes)
    table_group_idx = idx
    elements.append({"element_index": table_group_idx, "role": "AXGroup", "label": "Records Table", "parent_index": 0})
    md_lines.append(f'  - [{table_group_idx}] AXGroup "Records Table"')
    idx += 1
    for r in range(table_rows):
        row_idx = idx
        elements.append({"element_index": row_idx, "role": "AXRow", "label": f"Row {r:04d}", "enabled": True, "parent_index": table_group_idx, "actions": ["AXPress"]})
        md_lines.append(f'    - [{row_idx}] AXRow "Row {r:04d}" [actions=[press]]')
        idx += 1
        cell_idx = idx
        elements.append({"element_index": cell_idx, "role": "AXCell", "label": f"Ticket-{r:04d}", "enabled": True, "parent_index": row_idx, "actions": ["AXPress"]})
        md_lines.append(f'      - [{cell_idx}] AXCell "Ticket-{r:04d}" [actions=[press]]')
        idx += 1
        st_idx = idx
        elements.append({"element_index": st_idx, "role": "AXStaticText", "label": f"Status-{r % 5}", "value": f"Status-{r % 5}", "parent_index": row_idx})
        md_lines.append(f'      - [{st_idx}] AXStaticText = "Status-{r % 5}"')
        idx += 1

    # Region 3: Inspector pane
    insp_idx = idx
    elements.append({"element_index": insp_idx, "role": "AXGroup", "label": "Inspector Pane", "parent_index": 0})
    md_lines.append(f'  - [{insp_idx}] AXGroup "Inspector Pane"')
    idx += 1
    for f_i in range(12):
        elements.append({
            "element_index": idx,
            "role": "AXTextField",
            "label": f"Field {f_i}",
            "value": f"val-{f_i}",
            "enabled": True,
            "parent_index": insp_idx,
        })
        md_lines.append(f'    - [{idx}] AXTextField "Field {f_i}" = "val-{f_i}"')
        idx += 1
    apply_idx = idx
    elements.append({
        "element_index": apply_idx,
        "role": "AXButton",
        "label": "Apply Changes",
        "enabled": True,
        "parent_index": insp_idx,
        "actions": ["AXPress"],
    })
    md_lines.append(f'    - [{apply_idx}] AXButton "Apply Changes" [actions=[press]]')
    idx += 1
    auto_cb_idx = idx
    elements.append({
        "element_index": auto_cb_idx,
        "role": "AXCheckBox",
        "label": "Auto Sync",
        "value": "0",
        "enabled": True,
        "parent_index": insp_idx,
        "actions": ["AXPress"],
    })
    md_lines.append(f'    - [{auto_cb_idx}] AXCheckBox "Auto Sync" = "0" [actions=[press]]')

    md = "\n".join(md_lines)
    return {
        "content": [{"type": "text", "text": f"window_id=501 pid=4242 elements={len(elements)} snapshot_id={snapshot_id} ui_tree_revision={ui_tree_revision}\n{md}"}],
        "structuredContent": {
            "pid": 4242,
            "window_id": 501,
            "snapshot_id": snapshot_id,
            "ui_tree_revision": ui_tree_revision,
            "app_name": "EnterpriseApp",
            "window_title": "Enterprise Workspace",
            "elements_complete": True,
            "truncated": False,
            "tree_markdown": md,
            "elements": elements,
            "regions": [
                {"label": "Navigation Sidebar", "region_token": f"{snapshot_id}:r1", "role": "AXGroup", "depth": 1, "element_index": sidebar_idx},
                {"label": "Records Table", "region_token": f"{snapshot_id}:r2", "role": "AXGroup", "depth": 1, "element_index": table_group_idx},
                {"label": "Inspector Pane", "region_token": f"{snapshot_id}:r3", "role": "AXGroup", "depth": 1, "element_index": insp_idx},
            ],
        },
    }


def build_dense_browser_state(
    *,
    snapshot_id: str = "bsnap-001",
    url: str = "http://127.0.0.1:8787/dashboard",
    status_text: str = "Idle",
    noise_nodes: int = 240,
    actionable_nodes: int = 120,
    ref_offset: int = 0,
    filter_value: str = "",
) -> dict[str, Any]:
    """Build a deterministic ~400-node SPA browser DOM observation."""
    elements: list[dict[str, Any]] = []
    outline_lines: list[str] = [f'- heading "Dashboard ({status_text})"']
    for n in range(noise_nodes):
        elements.append({
            "ref": f"n_{n}",
            "role": "generic" if n % 2 == 0 else "div",
            "label": "",
            "visibility": "unknown",
            "enabled": True,
        })
    elements.append({
        "ref": f"ref_{1 + ref_offset}",
        "role": "textbox",
        "label": "Filter Query",
        "value": filter_value,
        "enabled": True,
        "actions": ["type", "click"],
    })
    elements.append({
        "ref": f"ref_{2 + ref_offset}",
        "role": "button",
        "label": "Submit Filter",
        "enabled": True,
        "actions": ["click"],
    })
    elements.append({
        "ref": f"ref_{3 + ref_offset}",
        "role": "button",
        "label": "Export CSV",
        "enabled": True,
        "actions": ["click"],
    })
    for a in range(actionable_nodes):
        elements.append({
            "ref": f"ref_{10 + ref_offset + a}",
            "role": "button" if a % 3 else "link",
            "label": f"Item Action {a:03d}",
            "enabled": True,
            "actions": ["click"],
        })
        outline_lines.append(f'- StaticText "Row {a:03d} Summary"')
    elements.append({
        "ref": "st_status",
        "role": "StaticText",
        "label": status_text,
        "value": status_text,
        "enabled": True,
    })
    return {
        "content": [{"type": "text", "text": f"browser snapshot_id={snapshot_id}"}],
        "structuredContent": {
            "target_id": "isolated",
            "tab_id": "tab-1",
            "snapshot_id": snapshot_id,
            "url": url,
            "title": "Local Dashboard",
            "elements": elements,
            "static_texts": ["Local Dashboard", status_text],
            "outline": "\n".join(outline_lines),
        },
    }


def make_deterministic_jev_http(preferred_substrings: list[str] | None = None):
    """Return a zero-network deterministic fake Jev provider picking the best matching candidate."""
    preferred = [s.lower() for s in (preferred_substrings or [])]

    def _http(req, _timeout_s):
        body = json.loads(req.data.decode("utf-8"))
        goal = str(body.get("state", {}).get("goal") or "").lower()
        criteria = body.get("questions", {}).get("candidate", {}).get("criteria") or {}
        cids = list(criteria.keys())
        exec_cids = [c for c in cids if c not in ("reobserve", "abstain")]
        chosen = None
        for pref in preferred:
            for cid in exec_cids:
                if pref in cid.lower() or pref in str(criteria[cid]).lower():
                    chosen = cid
                    break
            if chosen:
                break
        if chosen is None:
            goal_tokens = [tok for tok in goal.replace('"', " ").replace("'", " ").split() if len(tok) >= 1 and tok not in {"click", "the", "in", "on", "to", "or", "type", "into"}]
            best_score = -1
            for cid in exec_cids:
                hay = f"{cid} {criteria[cid]}".lower()
                score = sum(
                    4 if (f'"{tok}"' in hay or f".{tok}" in cid.lower()) else (2 if tok in hay else 0)
                    for tok in goal_tokens
                )
                if "drill." in cid and score == 0:
                    score = -1
                if score > best_score:
                    best_score = score
                    chosen = cid
        if chosen is None:
            chosen = exec_cids[0] if exec_cids else "abstain"
        others = [c for c in cids if c != chosen]
        rem_p = round(0.04 / max(1, len(others)), 6)
        probs = {c: rem_p for c in others}
        probs[chosen] = round(1.0 - rem_p * len(others), 6)
        return 200, json.dumps({
            "model": "jev-1.13.0",
            "answers": {
                "candidate": {
                    "type": "choice",
                    "choice": chosen,
                    "confidence": probs[chosen],
                    "probabilities": probs,
                }
            },
            "usage": {"input_tokens": max(20, len(req.data) // 4), "output_tokens": 4},
        })

    return _http


def run_benchmark() -> dict[str, Any]:
    jev = load_jev_module()
    scenario_results: dict[str, bool] = {}
    step_latencies_ms: list[float] = []
    total_payload_bytes = 0
    total_round_trips = 0
    total_driver_calls = 0
    total_text_view_bytes = 0
    total_full_response_bytes = 0
    total_provider_calls = 0

    def _record_payload(resp: dict[str, Any]) -> None:
        nonlocal total_text_view_bytes, total_full_response_bytes
        total_text_view_bytes += len(resp["content"][0]["text"].encode("utf-8"))
        total_full_response_bytes += len(json.dumps(resp, separators=(",", ":")).encode("utf-8"))

    class _CountingDriver:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def call_tool(self, name, args, **kwargs):
            nonlocal total_driver_calls
            total_driver_calls += 1
            return self._inner.call_tool(name, args, **kwargs)

        def close(self):
            return self._inner.close()

    # --- 1. Dense AX + Browser DOM parse micro-benchmark (5 runs median) ---
    dense_raw = build_dense_enterprise_tree(table_rows=420)
    dense_dom_raw = build_dense_browser_state(noise_nodes=240, actionable_nodes=120)
    parse_times_ms: list[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        obs = jev.extract_window_observation(
            dense_raw,
            expected_pid=4242,
            expected_window_id=501,
            max_elements_cap=jev.V2_MAX_ELEMENTS,
            max_auto_candidates=jev.V2_MAX_AUTO_CANDIDATES,
            enrich_descriptions=True,
        )
        cands = jev.build_bound_candidates(
            None,
            obs,
            max_auto_candidates=jev.V2_MAX_AUTO_CANDIDATES,
            enrich_descriptions=True,
        )
        sel_els = [
            {
                "element_index": e["element_index"],
                "role": e["role"],
                "label": e["label"],
                "state": e["state"],
                "depth": e["depth"],
                "in_toolbar": e["in_toolbar"],
                "supported_actions": list(e.get("supported_actions") or []),
                **({"container_path": e["container_path"]} if e.get("container_path") else {}),
            }
            for e in obs["elements"]
        ]
        fitted = jev._fit_select_request_to_byte_budget(
            {
                "goal": "Click Apply Changes",
                "pid": 4242,
                "window_id": 501,
                "snapshot_id": obs["snapshot_id"],
                "elements": sel_els,
                "candidates": [{"id": c["id"], "description": c["description"]} for c in cands],
            },
            max_json_bytes=jev.V2_MAX_JSON_BYTES,
        )
        jev.validate_select_request(
            fitted,
            max_elements=jev.V2_MAX_ELEMENTS,
            max_candidates=jev.V2_MAX_CANDIDATES,
            max_json_bytes=jev.V2_MAX_JSON_BYTES,
        )
        b_obs = jev.extract_browser_observation(
            dense_dom_raw,
            expected_target_id="isolated",
            expected_tab_id="tab-1",
            max_elements_cap=jev.V2_MAX_ELEMENTS,
            max_auto_candidates=jev.V2_MAX_AUTO_CANDIDATES,
        )
        jev.build_bound_browser_candidates(
            None,
            b_obs,
            max_auto_candidates=jev.V2_MAX_AUTO_CANDIDATES,
        )
        parse_times_ms.append((time.perf_counter() - t0) * 1000.0)
    dense_parse_ms = round(statistics.median(parse_times_ms), 2)

    # --- 2. Dense Observe + Single-Step + State Diff + Token/Payload Footprint ---
    class DenseDesktopDriver:
        def __init__(self):
            self.session_id = "bench-dense"
            self.timeout_ms = 5000
            self.supports_ui_tree_revision = True
            self.supports_root_element_token = False
            self.supports_include_menubar = True
            self.snap_seq = 0
            self.applied = False
            self.reads = 0

        def close(self):
            pass

        def call_tool(self, name, args, **_kwargs):
            if name == "get_window_state":
                self.reads += 1
                self.snap_seq += 1
                return build_dense_enterprise_tree(
                    snapshot_id=f"s0000d{self.snap_seq:03x}",
                    ui_tree_revision=100 + self.snap_seq,
                    table_rows=420,
                    inspector_status="Applied" if self.applied else "Ready",
                )
            if name == "list_windows":
                return {"content": [{"type": "text", "text": "[]"}], "structuredContent": {"windows": []}}
            self.applied = True
            return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

    with tempfile.TemporaryDirectory() as td:
        drv = DenseDesktopDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "bench-test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "s1.json")},
            keychain_reader=lambda _: None,
            http_post=make_deterministic_jev_http(["refresh"]),
            driver_client=_CountingDriver(drv),
        )
        try:
            obs_res = srv.handle_observe({"pid": 4242, "window_id": 501, "discover_windows": False})
            _record_payload(obs_res)
            t0 = time.perf_counter()
            step_res = srv.handle_step({
                "pid": 4242,
                "window_id": 501,
                "goal": "Click Refresh",
                "expected_postcondition": {"static_text_equals": "Applied"},
            })
            step_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            _record_payload(step_res)
            total_round_trips += drv.reads
            total_provider_calls += srv.accounting.calls_used
            sc = step_res["structuredContent"]
            diff = sc.get("state_diff") if isinstance(sc.get("state_diff"), dict) else {}
            scenario_results["state_diff_desktop"] = bool(
                sc.get("status") == "verified"
                and "Applied" in (diff.get("added_static_texts") or [])
                and "Ready" in (diff.get("removed_static_texts") or [])
            )
        finally:
            srv.close()

    # --- 3. Stale-Revision Element-Shift Recovery (deterministic rebind, 0 extra Jev calls) ---
    class StaleShiftDriver:
        def __init__(self):
            self.session_id = "bench-stale"
            self.timeout_ms = 5000
            self.supports_ui_tree_revision = True
            self.supports_root_element_token = False
            self.supports_include_menubar = False
            self.obs_n = 0
            self.click_n = 0
            self.applied = False

        def close(self):
            pass

        def call_tool(self, name, args, **_kwargs):
            if name == "get_window_state":
                self.obs_n += 1
                # On read #2 (re-observe after stale refusal), 3 toast nodes shift target index by +3
                shift = 3 if self.obs_n >= 2 else 0
                return build_dense_enterprise_tree(
                    snapshot_id=f"s0000f{self.obs_n:03x}",
                    ui_tree_revision=200 + self.obs_n,
                    table_rows=30,
                    inspector_status="Synced" if self.applied else "Idle",
                    target_shift=shift,
                )
            if name == "click":
                self.click_n += 1
                if self.click_n == 1:
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": "click refused: stale_revision"}],
                        "structuredContent": {
                            "effect": "refused",
                            "refusal": {"code": "stale_revision", "expected": 201, "current": 202},
                        },
                    }
                self.applied = True
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}
            return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

    with tempfile.TemporaryDirectory() as td:
        drv = StaleShiftDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "bench-test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "s2.json")},
            keychain_reader=lambda _: None,
            http_post=make_deterministic_jev_http(["apply changes"]),
            driver_client=_CountingDriver(drv),
        )
        try:
            t0 = time.perf_counter()
            res = srv.handle_step({
                "pid": 4242,
                "window_id": 501,
                "goal": "Click Apply Changes in Inspector Pane",
                "expected_postcondition": {"static_text_equals": "Synced"},
            })
            step_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            total_round_trips += drv.obs_n
            total_provider_calls += srv.accounting.calls_used
            sc = res["structuredContent"]
            scenario_results["stale_revision_rebind"] = bool(
                sc.get("status") == "verified"
                and sc.get("verified") is True
                and sc.get("stale_recovered") is True
                and srv.accounting.calls_used == 1
            )
        finally:
            srv.close()

    # --- 4. Modal Sheet / Target Replaced Recovery (re-observe + safe re-select) ---
    class ModalSheetDriver:
        def __init__(self):
            self.session_id = "bench-sheet"
            self.timeout_ms = 5000
            self.supports_ui_tree_revision = True
            self.supports_root_element_token = False
            self.supports_include_menubar = False
            self.obs_n = 0
            self.click_n = 0
            self.done = False

        def close(self):
            pass

        def call_tool(self, name, args, **_kwargs):
            if name == "get_window_state":
                self.obs_n += 1
                snap = f"s0000e{self.obs_n:03x}"
                if self.obs_n == 1:
                    md = '- [0] AXWindow "SyncApp"\n  - [1] AXStaticText = "Pending"\n  - [2] AXButton "Start Sync" [actions=[press]]'
                    els = [
                        {"element_index": 0, "role": "AXWindow", "label": "SyncApp"},
                        {"element_index": 1, "role": "AXStaticText", "label": "Pending", "value": "Pending", "parent_index": 0},
                        {"element_index": 2, "role": "AXButton", "label": "Start Sync", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                    ]
                    surfaces = []
                else:
                    status = "Sync Enabled" if self.done else "Confirm Sync Sheet"
                    md = f'- [0] AXWindow "SyncApp"\n  - [1] AXStaticText = "{status}"\n  - [3] AXSheet "Permission"\n    - [4] AXButton "Allow Sync" [actions=[press]]'
                    els = [
                        {"element_index": 0, "role": "AXWindow", "label": "SyncApp"},
                        {"element_index": 1, "role": "AXStaticText", "label": status, "value": status, "parent_index": 0},
                        {"element_index": 3, "role": "AXSheet", "label": "Permission", "parent_index": 0},
                        {"element_index": 4, "role": "AXButton", "label": "Allow Sync", "enabled": True, "parent_index": 3, "actions": ["AXPress"]},
                    ]
                    surfaces = [{"kind": "sheet", "role": "AXSheet", "title": "Permission", "element_index": 3}]
                return {
                    "content": [{"type": "text", "text": md}],
                    "structuredContent": {
                        "pid": 77,
                        "window_id": 88,
                        "snapshot_id": snap,
                        "ui_tree_revision": 300 + self.obs_n,
                        "elements_complete": True,
                        "truncated": False,
                        "tree_markdown": md,
                        "elements": els,
                        "surfaces": surfaces,
                    },
                }
            if name == "click":
                self.click_n += 1
                if self.click_n == 1:
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": "click refused: stale_revision"}],
                        "structuredContent": {
                            "effect": "refused",
                            "refusal": {"code": "stale_revision", "expected": 301, "current": 302},
                        },
                    }
                self.done = True
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}
            return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

    with tempfile.TemporaryDirectory() as td:
        drv = ModalSheetDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "bench-test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "s3.json")},
            keychain_reader=lambda _: None,
            http_post=make_deterministic_jev_http(["allow sync", "start sync"]),
            driver_client=_CountingDriver(drv),
        )
        try:
            res = srv.handle_step({
                "pid": 77,
                "window_id": 88,
                "goal": "Click Start Sync or Allow Sync",
                "expected_postcondition": {"static_text_equals": "Sync Enabled"},
            })
            total_round_trips += drv.obs_n
            total_provider_calls += srv.accounting.calls_used
            sc = res["structuredContent"]
            scenario_results["stale_sheet_reselect"] = bool(
                sc.get("status") == "verified"
                and sc.get("verified") is True
                and sc.get("stale_recovered") is True
            )
        finally:
            srv.close()

    # --- 5. Multi-Step Native Batch with Mid-Batch Stale-Revision Recovery ---
    class BatchStaleDriver:
        def __init__(self):
            self.session_id = "bench-batch"
            self.timeout_ms = 5000
            self.supports_ui_tree_revision = True
            self.supports_root_element_token = False
            self.supports_include_menubar = False
            self.obs_n = 0
            self.click_n = 0
            self.display = "0"
            self.stale_injected = False

        def close(self):
            pass

        def call_tool(self, name, args, **_kwargs):
            if name == "get_window_state":
                self.obs_n += 1
                snap = f"s0000b{self.obs_n:03x}"
                md = (
                    f'- [0] AXWindow "Calc"\n'
                    f'  - [1] AXStaticText = "{self.display}"\n'
                    f'  - [2] AXButton "7" [actions=[press]]\n'
                    f'  - [3] AXButton "Multiply" [actions=[press]]\n'
                    f'  - [4] AXButton "6" [actions=[press]]\n'
                    f'  - [5] AXButton "Equals" [actions=[press]]\n'
                    f'  - [6] AXButton "Clear" [actions=[press]]'
                )
                return {
                    "content": [{"type": "text", "text": md}],
                    "structuredContent": {
                        "pid": 55,
                        "window_id": 12,
                        "snapshot_id": snap,
                        "ui_tree_revision": 400 + self.obs_n,
                        "elements_complete": True,
                        "truncated": False,
                        "tree_markdown": md,
                        "elements": [
                            {"element_index": 0, "role": "AXWindow", "label": "Calc"},
                            {"element_index": 1, "role": "AXStaticText", "label": self.display, "value": self.display, "parent_index": 0},
                            {"element_index": 2, "role": "AXButton", "label": "7", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                            {"element_index": 3, "role": "AXButton", "label": "Multiply", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                            {"element_index": 4, "role": "AXButton", "label": "6", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                            {"element_index": 5, "role": "AXButton", "label": "Equals", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                            {"element_index": 6, "role": "AXButton", "label": "Clear", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                        ],
                    },
                }
            if name == "click":
                self.click_n += 1
                tok = str(args.get("element_token") or "")
                idx = int(tok.split(":")[-1])
                if self.click_n == 3 and not self.stale_injected:
                    self.stale_injected = True
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": "click refused: stale_revision"}],
                        "structuredContent": {
                            "effect": "refused",
                            "refusal": {"code": "stale_revision", "expected": 403, "current": 404},
                        },
                    }
                mapping = {6: "0", 2: "7", 3: "7×", 4: "6", 5: "42"}
                self.display = mapping.get(idx, self.display)
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}
            return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

    with tempfile.TemporaryDirectory() as td:
        drv = BatchStaleDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "bench-test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "s4.json")},
            keychain_reader=lambda _: None,
            http_post=make_deterministic_jev_http(),
            driver_client=_CountingDriver(drv),
        )
        try:
            t0 = time.perf_counter()
            res = srv.handle_batch({
                "pid": 55,
                "window_id": 12,
                "chain_observations": True,
                "allow_interstep_drift": True,
                "steps": [
                    {"goal": "Click Clear", "expected_postcondition": {"static_text_equals": "0"}},
                    {"goal": "Click 7", "expected_postcondition": {"static_text_equals": "7"}},
                    {"goal": "Click Multiply", "expected_postcondition": {"static_text_equals": "7×"}},
                    {"goal": "Click 6", "expected_postcondition": {"static_text_equals": "6"}},
                    {"goal": "Click Equals", "expected_postcondition": {"static_text_equals": "42"}},
                ],
            })
            elapsed = (time.perf_counter() - t0) * 1000.0
            step_latencies_ms.append(elapsed / 5.0)
            _record_payload(res)
            total_round_trips += drv.obs_n
            total_provider_calls += srv.accounting.calls_used
            sc = res["structuredContent"]
            scenario_results["batch_stale_recovery"] = bool(
                sc.get("status") == "verified"
                and sc.get("completed_count") == 5
                and sc.get("all_verified") is True
            )
        finally:
            srv.close()

    # --- 6. Async Settle Verification Latency (20ms app settle time x 3 steps) ---
    class AsyncSettleDriver:
        def __init__(self):
            self.session_id = "bench-settle"
            self.timeout_ms = 5000
            self.supports_ui_tree_revision = True
            self.supports_root_element_token = False
            self.supports_include_menubar = False
            self.obs_n = 0
            self.click_at: float | None = None
            self.step_val = 0

        def close(self):
            pass

        def call_tool(self, name, args, **_kwargs):
            if name == "get_window_state":
                self.obs_n += 1
                settled = self.click_at is not None and (time.monotonic() - self.click_at) >= 0.020
                lbl = f"Step={self.step_val}" if settled else f"Step={max(0, self.step_val - 1)}"
                snap = f"s0000c{self.obs_n:03x}"
                md = f'- [0] AXWindow "Async"\n  - [1] AXStaticText = "{lbl}"\n  - [2] AXButton "Next" [actions=[press]]'
                return {
                    "content": [{"type": "text", "text": md}],
                    "structuredContent": {
                        "pid": 61,
                        "window_id": 62,
                        "snapshot_id": snap,
                        "ui_tree_revision": 500 + self.obs_n,
                        "elements_complete": True,
                        "truncated": False,
                        "tree_markdown": md,
                        "elements": [
                            {"element_index": 0, "role": "AXWindow", "label": "Async"},
                            {"element_index": 1, "role": "AXStaticText", "label": lbl, "value": lbl, "parent_index": 0},
                            {"element_index": 2, "role": "AXButton", "label": "Next", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                        ],
                    },
                }
            self.step_val += 1
            self.click_at = time.monotonic()
            return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

    settle_times_ms: list[float] = []
    with tempfile.TemporaryDirectory() as td:
        drv = AsyncSettleDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "bench-test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "s5.json")},
            keychain_reader=lambda _: None,
            http_post=make_deterministic_jev_http(["next"]),
            driver_client=_CountingDriver(drv),
        )
        try:
            settle_ok = True
            for step_idx in range(1, 4):
                t0 = time.perf_counter()
                res = srv.handle_step({
                    "pid": 61,
                    "window_id": 62,
                    "goal": "Click Next",
                    "wait_timeout_ms": 600,
                    "expected_postcondition": {"static_text_equals": f"Step={step_idx}"},
                })
                settle_times_ms.append((time.perf_counter() - t0) * 1000.0)
                if res["structuredContent"].get("status") != "verified":
                    settle_ok = False
            step_latencies_ms.append(statistics.median(settle_times_ms))
            total_round_trips += drv.obs_n
            total_provider_calls += srv.accounting.calls_used
            scenario_results["async_settle_verified"] = settle_ok
        finally:
            srv.close()

    # --- 7. Browser Parity: Stale-Ref Recovery + State Diff + Multi-Step Browser Batch ---
    class BrowserParityDriver:
        def __init__(self):
            self.session_id = "bench-browser"
            self.timeout_ms = 5000
            self.obs_n = 0
            self.click_n = 0
            self.stale_once = True
            self.status_text = "Idle"
            self.filter_val = ""
            self.ref_offset = 0

        def close(self):
            pass

        def call_tool(self, name, args, **_kwargs):
            if name == "get_browser_state":
                self.obs_n += 1
                return build_dense_browser_state(
                    snapshot_id=f"bsnap-{self.obs_n:03d}",
                    status_text=self.status_text,
                    noise_nodes=180,
                    actionable_nodes=60,
                    ref_offset=self.ref_offset,
                    filter_value=self.filter_val,
                )
            if name == "browser_type":
                self.filter_val = str(args.get("text") or "")
                self.status_text = f"Typed:{self.filter_val}"
                return {"content": [{"type": "text", "text": "typed"}], "structuredContent": {"effect": "confirmed"}}
            if name == "browser_click":
                self.click_n += 1
                if self.stale_once and self.click_n == 1:
                    self.stale_once = False
                    self.ref_offset = 7  # SPA re-rendered refs!
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": "browser_click refused: stale_snapshot"}],
                        "structuredContent": {
                            "effect": "refused",
                            "refusal": {"code": "stale_snapshot", "reason": "dom mutated"},
                        },
                    }
                expected_ref = f"ref_{2 + self.ref_offset}"
                if args.get("ref") != expected_ref:
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": f"browser_click refused: wrong_ref (got {args.get('ref')}, expected {expected_ref})"}],
                        "structuredContent": {
                            "effect": "refused",
                            "refusal": {"code": "wrong_ref", "reason": f"expected {expected_ref}"},
                        },
                    }
                self.status_text = f"Filtered:{self.filter_val or 'all'}:{self.click_n}"
                return {"content": [{"type": "text", "text": "clicked"}], "structuredContent": {"effect": "confirmed"}}
            return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

    with tempfile.TemporaryDirectory() as td:
        drv = BrowserParityDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "bench-test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "s6.json")},
            keychain_reader=lambda _: None,
            http_post=make_deterministic_jev_http(),
            driver_client=_CountingDriver(drv),
        )
        try:
            # 7a: Stale-ref recovery + state_diff on jev_browser_step
            t0 = time.perf_counter()
            bres = srv.handle_browser_step({
                "goal": "Click Submit Filter",
                "target_id": "isolated",
                "tab_id": "tab-1",
                "expected_postcondition": {"static_text_contains": "Filtered:all"},
            })
            step_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            _record_payload(bres)
            bsc = bres["structuredContent"]
            bdiff = bsc.get("state_diff") if isinstance(bsc.get("state_diff"), dict) else {}
            scenario_results["browser_stale_ref_recovery"] = bool(
                bsc.get("status") == "verified"
                and bsc.get("stale_recovered") is True
                and srv.accounting.calls_used == 1
            )
            scenario_results["state_diff_browser"] = bool(
                bsc.get("status") == "verified"
                and any("Filtered:all" in t for t in (bdiff.get("added_static_texts") or []))
            )

            # 7b: Multi-step browser batching (4 steps)
            reads_before_batch = drv.obs_n
            batch_steps = [
                {"goal": "Type into Filter Query", "value": "urgent", "expected_postcondition": {"static_text_contains": "Typed:urgent"}},
                {"goal": "Click Submit Filter", "expected_postcondition": {"static_text_contains": "Filtered:urgent"}},
                {"goal": "Type into Filter Query", "value": "p0", "expected_postcondition": {"static_text_contains": "Typed:p0"}},
                {"goal": "Click Submit Filter", "expected_postcondition": {"static_text_contains": "Filtered:p0"}},
            ]
            if hasattr(srv, "handle_browser_batch"):
                t0 = time.perf_counter()
                bb_res = srv.handle_browser_batch({
                    "target_id": "isolated",
                    "tab_id": "tab-1",
                    "chain_observations": True,
                    "allow_interstep_drift": True,
                    "steps": batch_steps,
                })
                step_latencies_ms.append(((time.perf_counter() - t0) * 1000.0) / 4.0)
                _record_payload(bb_res)
                bb_sc = bb_res["structuredContent"]
                batch_reads = drv.obs_n - reads_before_batch
                scenario_results["browser_batch_chaining"] = bool(
                    bb_sc.get("status") == "verified"
                    and bb_sc.get("completed_count") == 4
                    and batch_reads <= 5
                )
            else:
                # Baseline fallback: 4 separate browser steps (8 reads, no browser batch tool)
                fb_times: list[float] = []
                for bs in batch_steps:
                    t0 = time.perf_counter()
                    r = srv.handle_browser_step({"target_id": "isolated", "tab_id": "tab-1", **bs})
                    fb_times.append((time.perf_counter() - t0) * 1000.0)
                    _record_payload(r)
                step_latencies_ms.append(statistics.median(fb_times))
                scenario_results["browser_batch_chaining"] = False

            total_round_trips += drv.obs_n
            total_provider_calls += srv.accounting.calls_used
        finally:
            srv.close()

    # --- 8. Real Stdio Subprocess DriverClient Throughput + Timeout/Hang Recovery ---
    with tempfile.TemporaryDirectory() as td:
        drv_script = os.path.join(td, "fake-stdio-driver")
        stdio_calls_path = os.path.join(td, "stdio_calls.count")
        with open(drv_script, "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(f"""\
                #!/usr/bin/env python3
                import json, sys, time
                reads = 0
                total_calls = 0
                val = 0
                for line in sys.stdin:
                    msg = json.loads(line)
                    if "id" not in msg:
                        continue
                    method = msg.get("method")
                    if method == "initialize":
                        res = {{"protocolVersion": "2025-06-18", "capabilities": {{}}, "serverInfo": {{"name": "fake-stdio"}}}}
                    elif method == "tools/call":
                        total_calls += 1
                        with open({stdio_calls_path!r}, "w", encoding="utf-8") as cf:
                            cf.write(str(total_calls))
                        p = msg.get("params", {{}})
                        name = p.get("name")
                        args = p.get("arguments", {{}})
                        if name == "get_window_state":
                            if args.get("query") == "__HANG__":
                                sys.stdout.write('{{"jsonrpc":"2.0","id":' + str(msg["id"]) + ',"partial":')
                                sys.stdout.flush()
                                time.sleep(5.0)
                                continue
                            reads += 1
                            snap = f"s00009{{reads:03x}}"
                            md = f'- [0] AXWindow "StdioApp"\\n  - [1] AXStaticText = "V={{val}}"\\n  - [2] AXButton "Inc" [actions=[press]]'
                            res = {{
                                "content": [{{"type": "text", "text": md}}],
                                "structuredContent": {{
                                    "pid": 91, "window_id": 92, "snapshot_id": snap, "ui_tree_revision": reads,
                                    "elements_complete": True, "truncated": False, "tree_markdown": md,
                                    "elements": [
                                        {{"element_index": 0, "role": "AXWindow", "label": "StdioApp"}},
                                        {{"element_index": 1, "role": "AXStaticText", "label": f"V={{val}}", "value": f"V={{val}}", "parent_index": 0}},
                                        {{"element_index": 2, "role": "AXButton", "label": "Inc", "enabled": True, "parent_index": 0, "actions": ["AXPress"]}},
                                    ],
                                }},
                            }}
                        elif name == "click":
                            val += 1
                            res = {{"content": [{{"type": "text", "text": "ok"}}], "structuredContent": {{"effect": "confirmed"}}}}
                        else:
                            res = {{"content": [{{"type": "text", "text": "ok"}}], "structuredContent": {{}}}}
                    else:
                        res = {{}}
                    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": res}}) + "\\n")
                    sys.stdout.flush()
            """))
        os.chmod(drv_script, os.stat(drv_script).st_mode | stat.S_IEXEC)

        srv = jev.JevMcpServer(
            env={
                "AGY_CUA_DRIVER": drv_script,
                "AGY_CUA_DRIVER_TIMEOUT_MS": "150",
                "TYPESAFE_API_KEY": "bench-test-key",
                "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "s7.json"),
            },
            keychain_reader=lambda _: None,
            http_post=make_deterministic_jev_http(["inc"]),
        )
        try:
            # 12 back-to-back stdio steps
            stdio_ok = True
            stdio_times: list[float] = []
            for i in range(1, 13):
                t0 = time.perf_counter()
                r = srv.handle_step({
                    "pid": 91,
                    "window_id": 92,
                    "goal": "Click Inc",
                    "mode": "deterministic",
                    "candidates": [{"id": "c.inc", "description": "Click Inc", "element_index": 2}],
                    "expected_postcondition": {"static_text_equals": f"V={i}"},
                })
                stdio_times.append((time.perf_counter() - t0) * 1000.0)
                if r["structuredContent"].get("status") != "verified":
                    stdio_ok = False
            step_latencies_ms.append(statistics.median(stdio_times))

            # Hang / partial-line timeout + crisp error + clean recovery on next call
            t_hang = time.perf_counter()
            hang_res = srv.handle_observe({"pid": 91, "window_id": 92, "query": "__HANG__", "discover_windows": False})
            hang_ms = (time.perf_counter() - t_hang) * 1000.0
            hang_sc = hang_res["structuredContent"]
            rec_res = srv.handle_observe({"pid": 91, "window_id": 92, "discover_windows": False})
            rec_sc = rec_res["structuredContent"]
            scenario_results["timeout_hang_resilience"] = bool(
                stdio_ok
                and hang_res.get("isError") is True
                and hang_ms < 700.0
                and hang_sc.get("delivery") == "not_sent"
                and hang_sc.get("retry") == "safe"
                and hang_sc.get("error_category") == "driver_timeout"
                and rec_sc.get("status") == "ok"
            )
        finally:
            srv.close()
            if os.path.exists(stdio_calls_path):
                with open(stdio_calls_path, encoding="utf-8") as cf:
                    total_driver_calls += int(cf.read().strip() or "0")

    passed_count = sum(1 for v in scenario_results.values() if v)
    total_scenarios = len(scenario_results)
    parity_pass_rate = round((passed_count / total_scenarios) * 100.0, 2)
    median_step_ms = round(statistics.median(step_latencies_ms), 3)
    settle_median_ms = round(statistics.median(settle_times_ms), 3)
    stdio_median_ms = round(statistics.median(stdio_times), 3)

    # Count all driver calls across all scenarios (including stdio) and keep failure penalty separate
    failed_scenarios = total_scenarios - passed_count
    failure_penalty_round_trips = failed_scenarios * 2
    scored_round_trips = total_driver_calls + failure_penalty_round_trips

    # Composite score (0..1000, higher is better)
    score_reliability = 400.0 * (parity_pass_rate / 100.0)
    score_latency = 220.0 / (1.0 + (0.5 * median_step_ms + 0.5 * settle_median_ms) / 25.0)
    score_parse = 140.0 / (1.0 + dense_parse_ms / 15.0)
    score_payload = 140.0 / (1.0 + total_text_view_bytes / 20000.0)
    score_roundtrips = 100.0 * min(1.0, 90.0 / max(1, scored_round_trips))
    composite_score = round(
        score_reliability + score_latency + score_parse + score_payload + score_roundtrips,
        2,
    )

    return {
        "composite_score": composite_score,
        "parity_pass_rate": parity_pass_rate,
        "scenarios_passed": passed_count,
        "scenarios_total": total_scenarios,
        "scenario_results": scenario_results,
        "median_step_ms": median_step_ms,
        "settle_step_ms": settle_median_ms,
        "stdio_step_ms": stdio_median_ms,
        "dense_parse_ms": dense_parse_ms,
        "text_view_bytes": total_text_view_bytes,
        "full_response_bytes": total_full_response_bytes,
        "total_driver_calls": total_driver_calls,
        "observation_round_trips": total_round_trips,
        "failure_penalty_round_trips": failure_penalty_round_trips,
        "scored_round_trips": scored_round_trips,
        "provider_calls": total_provider_calls,
        "score_breakdown": {
            "reliability": round(score_reliability, 2),
            "latency": round(score_latency, 2),
            "parse": round(score_parse, 2),
            "payload": round(score_payload, 2),
            "roundtrips": round(score_roundtrips, 2),
        },
    }


def main() -> int:
    summary = run_benchmark()
    if "--json" in sys.argv:
        print(json.dumps(summary, indent=2, sort_keys=True))
    print(f"METRIC composite_score={summary['composite_score']}")
    print(f"METRIC parity_pass_rate={summary['parity_pass_rate']}")
    print(f"METRIC median_step_ms={summary['median_step_ms']}")
    print(f"METRIC settle_step_ms={summary['settle_step_ms']}")
    print(f"METRIC stdio_step_ms={summary['stdio_step_ms']}")
    print(f"METRIC dense_parse_ms={summary['dense_parse_ms']}")
    print(f"METRIC text_view_bytes={summary['text_view_bytes']}")
    print(f"METRIC full_response_bytes={summary['full_response_bytes']}")
    print(f"METRIC total_driver_calls={summary['total_driver_calls']}")
    print(f"METRIC observation_round_trips={summary['observation_round_trips']}")
    print(f"METRIC failure_penalty_round_trips={summary['failure_penalty_round_trips']}")
    print(f"METRIC scored_round_trips={summary['scored_round_trips']}")
    print(f"METRIC provider_calls={summary['provider_calls']}")
    for k, v in sorted(summary["scenario_results"].items()):
        print(f"SCENARIO {k}={'PASS' if v else 'FAIL'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
