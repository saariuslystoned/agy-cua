"""Unit and contract tests for Codex-parity improvements in bin/agy-cua-jev-mcp."""
import importlib.machinery
import importlib.util
import json
import os
import stat
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JEV_MCP = os.path.join(ROOT, "bin", "agy-cua-jev-mcp")

loader = importlib.machinery.SourceFileLoader("agy_cua_jev_mcp_parity_tests", JEV_MCP)
spec = importlib.util.spec_from_loader("agy_cua_jev_mcp_parity_tests", loader)
assert spec is not None
jev = importlib.util.module_from_spec(spec)
loader.exec_module(jev)
# Isolate parity unit tests from host AGY_CUA_REFLEX settings
jev._try_reflex_fastpath = None
jev._reflex_tier0_block = None


def _mock_jev_http(preferred_substrings=None):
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
            tokens = [t for t in goal.split() if t not in {"click", "the", "type", "into", "in"}]
            best = -1
            for cid in exec_cids:
                hay = f"{cid} {criteria[cid]}".lower()
                score = sum(2 for t in tokens if t in hay)
                if score > best:
                    best = score
                    chosen = cid
        if chosen is None:
            chosen = exec_cids[0]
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
            "usage": {"input_tokens": 50, "output_tokens": 4},
        })

    return _http


class CodexParityTest(unittest.TestCase):
    def test_state_diff_desktop_redacts_secure_and_reports_deltas(self):
        pre = {
            "static_texts": ["Idle", "Count=1"],
            "all_elements": [
                {"element_index": 2, "role": "AXTextField", "label": "Title", "value": "Old", "state": "enabled"},
                {"element_index": 3, "role": "AXSecureTextField", "label": "Password", "value": "secret-a", "state": "enabled (secure)"},
            ],
            "secure_element_ids": {3},
        }
        post = {
            "static_texts": ["Saved", "Count=2"],
            "all_elements": [
                {"element_index": 2, "role": "AXTextField", "label": "Title", "value": "New", "state": "enabled"},
                {"element_index": 3, "role": "AXSecureTextField", "label": "Password", "value": "secret-b", "state": "enabled (secure)"},
                {"element_index": 4, "role": "AXButton", "label": "Done", "state": "enabled"},
            ],
            "secure_element_ids": {3},
        }
        diff = jev._compute_state_diff(pre, post, is_browser=False)
        self.assertEqual(diff["added_static_texts"], ["Saved", "Count=2"])
        self.assertEqual(diff["removed_static_texts"], ["Idle", "Count=1"])
        self.assertEqual(diff["added_elements_count"], 1)
        self.assertEqual(diff["removed_elements_count"], 0)
        self.assertEqual(len(diff["changed_elements"]), 1)
        self.assertEqual(diff["changed_elements"][0]["element_index"], 2)
        self.assertEqual(diff["changed_elements"][0]["before_value"], "Old")
        self.assertEqual(diff["changed_elements"][0]["after_value"], "New")
        self.assertNotIn("secret-a", json.dumps(diff))
        self.assertNotIn("secret-b", json.dumps(diff))

    def test_stale_revision_deterministic_rebind_zero_extra_provider_calls(self):
        class ShiftDriver:
            def __init__(self):
                self.session_id = "t-shift"
                self.timeout_ms = 5000
                self.supports_ui_tree_revision = True
                self.supports_root_element_token = False
                self.supports_include_menubar = False
                self.obs_n = 0
                self.clicks = []
                self.done = False

            def close(self):
                pass

            def call_tool(self, name, args, **_kwargs):
                if name == "get_window_state":
                    self.obs_n += 1
                    snap = f"s000010{self.obs_n:02x}"
                    btn_idx = 2 if self.obs_n == 1 else 5
                    status = "Confirmed" if self.done else "Pending"
                    md = f'- [0] AXWindow "App"\n  - [1] AXStaticText = "{status}"\n  - [{btn_idx}] AXButton "Apply" [actions=[press]]'
                    return {
                        "content": [{"type": "text", "text": md}],
                        "structuredContent": {
                            "pid": 11,
                            "window_id": 22,
                            "snapshot_id": snap,
                            "ui_tree_revision": 100 + self.obs_n,
                            "elements_complete": True,
                            "truncated": False,
                            "tree_markdown": md,
                            "elements": [
                                {"element_index": 0, "role": "AXWindow", "label": "App"},
                                {"element_index": 1, "role": "AXStaticText", "label": status, "value": status, "parent_index": 0},
                                {"element_index": btn_idx, "role": "AXButton", "label": "Apply", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                            ],
                        },
                    }
                self.clicks.append(dict(args))
                if len(self.clicks) == 1:
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": "click refused: stale_revision"}],
                        "structuredContent": {"effect": "refused", "refusal": {"code": "stale_revision"}},
                    }
                self.done = True
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

        with tempfile.TemporaryDirectory() as td:
            drv = ShiftDriver()
            srv = jev.JevMcpServer(
                env={"TYPESAFE_API_KEY": "test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "st.json")},
                keychain_reader=lambda _: None,
                http_post=_mock_jev_http(["apply"]),
                driver_client=drv,
            )
            try:
                res = srv.handle_step({
                    "pid": 11,
                    "window_id": 22,
                    "goal": "Click Apply",
                    "expected_postcondition": {"static_text_equals": "Confirmed"},
                })
                sc = res["structuredContent"]
                self.assertFalse(res["isError"], sc)
                self.assertEqual(sc["status"], "verified")
                self.assertTrue(sc["stale_recovered"])
                self.assertEqual(sc["stale_recovery_attempts"], 1)
                self.assertEqual(sc["stale_recovery_strategy"], "deterministic_rebind")
                self.assertEqual(srv.accounting.calls_used, 1)
                self.assertEqual(drv.clicks[0]["element_token"], "s00001001:2")
                self.assertEqual(drv.clicks[1]["element_token"], "s00001002:5")
                self.assertEqual(drv.clicks[1]["ui_tree_revision"], 102)
                self.assertEqual(sc["state_diff"]["added_static_texts"], ["Confirmed"])
            finally:
                srv.close()

    def test_stale_revision_respects_auto_recover_false(self):
        class AlwaysStaleDriver:
            session_id = "t-no-rec"
            timeout_ms = 5000
            supports_ui_tree_revision = True
            supports_root_element_token = False
            supports_include_menubar = False
            obs_n = 0
            click_n = 0

            def close(self):
                pass

            def call_tool(self, name, args, **_kwargs):
                if name == "get_window_state":
                    self.obs_n += 1
                    md = '- [0] AXWindow "App"\n  - [2] AXButton "Apply" [actions=[press]]'
                    return {
                        "content": [{"type": "text", "text": md}],
                        "structuredContent": {
                            "pid": 11, "window_id": 22, "snapshot_id": f"s000020{self.obs_n:02x}",
                            "ui_tree_revision": 200 + self.obs_n, "elements_complete": True, "truncated": False,
                            "tree_markdown": md,
                            "elements": [
                                {"element_index": 0, "role": "AXWindow", "label": "App"},
                                {"element_index": 2, "role": "AXButton", "label": "Apply", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                            ],
                        },
                    }
                self.click_n += 1
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": "click refused: stale_revision"}],
                    "structuredContent": {"effect": "refused", "refusal": {"code": "stale_revision"}},
                }

        with tempfile.TemporaryDirectory() as td:
            drv = AlwaysStaleDriver()
            srv = jev.JevMcpServer(
                env={"TYPESAFE_API_KEY": "test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "st2.json")},
                keychain_reader=lambda _: None,
                http_post=_mock_jev_http(["apply"]),
                driver_client=drv,
            )
            try:
                res = srv.handle_step({
                    "pid": 11,
                    "window_id": 22,
                    "goal": "Click Apply",
                    "auto_recover_stale": False,
                })
                sc = res["structuredContent"]
                self.assertTrue(res["isError"])
                self.assertEqual(sc["status"], "stale_revision")
                self.assertEqual(sc["delivery"], "not_sent")
                self.assertEqual(sc["retry"], "safe")
                self.assertEqual(drv.click_n, 1)
                self.assertEqual(drv.obs_n, 1)
            finally:
                srv.close()

    def test_browser_stale_ref_recovery_and_browser_batch_chaining(self):
        class BrowserDriver:
            def __init__(self):
                self.session_id = "t-browser"
                self.timeout_ms = 5000
                self.reads = 0
                self.clicks = 0
                self.offset = 0
                self.status = "Idle"
                self.q = ""

            def close(self):
                pass

            def call_tool(self, name, args, **_kwargs):
                if name == "get_browser_state":
                    self.reads += 1
                    return {
                        "content": [{"type": "text", "text": f"snap-{self.reads}"}],
                        "structuredContent": {
                            "target_id": "isolated",
                            "tab_id": "tab-1",
                            "snapshot_id": f"bs-{self.reads:03d}",
                            "url": "http://127.0.0.1:8080/app",
                            "title": "Demo",
                            "static_texts": ["Demo", self.status],
                            "elements": [
                                {"ref": f"r_{1 + self.offset}", "role": "textbox", "label": "Query", "value": self.q, "enabled": True, "actions": ["type", "click"]},
                                {"ref": f"r_{2 + self.offset}", "role": "button", "label": "Search", "enabled": True, "actions": ["click"]},
                            ],
                        },
                    }
                if name == "browser_type":
                    self.q = str(args.get("text") or "")
                    self.status = f"Typed:{self.q}"
                    return {"content": [{"type": "text", "text": "typed"}], "structuredContent": {"effect": "confirmed"}}
                if name == "browser_click":
                    self.clicks += 1
                    if self.clicks == 1:
                        self.offset = 10
                        return {
                            "isError": True,
                            "content": [{"type": "text", "text": "stale_snapshot"}],
                            "structuredContent": {"effect": "refused", "refusal": {"code": "stale_snapshot"}},
                        }
                    self.status = f"Results:{self.q or 'all'}"
                    return {"content": [{"type": "text", "text": "clicked"}], "structuredContent": {"effect": "confirmed"}}
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {}}

        with tempfile.TemporaryDirectory() as td:
            drv = BrowserDriver()
            srv = jev.JevMcpServer(
                env={"TYPESAFE_API_KEY": "test-key", "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "sb.json")},
                keychain_reader=lambda _: None,
                http_post=_mock_jev_http(),
                driver_client=drv,
            )
            try:
                # 1. Stale ref recovery via deterministic rebind (0 extra provider calls)
                r1 = srv.handle_browser_step({
                    "goal": "Click Search",
                    "target_id": "isolated",
                    "tab_id": "tab-1",
                    "expected_postcondition": {"static_text_contains": "Results:all"},
                })
                sc1 = r1["structuredContent"]
                self.assertFalse(r1["isError"], sc1)
                self.assertEqual(sc1["status"], "verified")
                self.assertTrue(sc1["stale_recovered"])
                self.assertEqual(sc1["stale_recovery_strategy"], "deterministic_rebind")
                self.assertEqual(srv.accounting.calls_used, 1)
                self.assertIn("Results:all", sc1["state_diff"]["added_static_texts"])

                # 2. jev_browser_batch via MCP handle_message with observation chaining
                reads_before = drv.reads
                rpc = srv.handle_message({
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": "jev_browser_batch",
                        "arguments": {
                            "target_id": "isolated",
                            "tab_id": "tab-1",
                            "chain_observations": True,
                            "allow_interstep_drift": True,
                            "steps": [
                                {"goal": "Type into Query", "value": "alpha", "expected_postcondition": {"static_text_contains": "Typed:alpha"}},
                                {"goal": "Click Search", "expected_postcondition": {"static_text_contains": "Results:alpha"}},
                            ],
                        },
                    },
                })
                self.assertIsNotNone(rpc)
                sc_b = rpc["result"]["structuredContent"]
                self.assertFalse(rpc["result"]["isError"], sc_b)
                self.assertEqual(sc_b["status"], "verified")
                self.assertEqual(sc_b["completed_count"], 2)
                self.assertTrue(sc_b["chain_observations_effective"])
                # 2 chained steps -> 3 get_browser_state reads (initial + 2 post-verify) instead of 4
                self.assertEqual(drv.reads - reads_before, 3)
            finally:
                srv.close()

    def test_timeout_error_category_and_compact_text_lossless_structured(self):
        with tempfile.TemporaryDirectory() as td:
            drv_script = os.path.join(td, "hang-driver")
            with open(drv_script, "w", encoding="utf-8") as fh:
                fh.write(textwrap.dedent("""\
                    #!/usr/bin/env python3
                    import json, sys, time
                    for line in sys.stdin:
                        msg = json.loads(line)
                        if "id" not in msg:
                            continue
                        if msg.get("method") == "initialize":
                            res = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "hang"}}
                        else:
                            p = msg.get("params", {})
                            if p.get("arguments", {}).get("query") == "HANG":
                                time.sleep(5.0)
                                continue
                            md = '- [0] AXWindow "W"\\n  - [1] AXButton "Go" [actions=[press]]'
                            res = {
                                "content": [{"type": "text", "text": md}],
                                "structuredContent": {
                                    "pid": 3, "window_id": 4, "snapshot_id": "s00003333",
                                    "elements_complete": True, "truncated": False, "tree_markdown": md,
                                    "elements": [
                                        {"element_index": 0, "role": "AXWindow", "label": "W"},
                                        {"element_index": 1, "role": "AXButton", "label": "Go", "enabled": True, "parent_index": 0, "actions": ["AXPress"]},
                                    ],
                                },
                            }
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}) + "\\n")
                        sys.stdout.flush()
                """))
            os.chmod(drv_script, os.stat(drv_script).st_mode | stat.S_IEXEC)

            srv = jev.JevMcpServer(
                env={
                    "AGY_CUA_DRIVER": drv_script,
                    "AGY_CUA_DRIVER_TIMEOUT_MS": "120",
                    "TYPESAFE_API_KEY": "test-key",
                    "AGY_CUA_JEV_STATE_FILE": os.path.join(td, "sh.json"),
                },
                keychain_reader=lambda _: None,
            )
            try:
                hang = srv.handle_observe({"pid": 3, "window_id": 4, "query": "HANG", "discover_windows": False})
                self.assertTrue(hang["isError"])
                self.assertEqual(hang["structuredContent"]["error_category"], "driver_timeout")
                self.assertEqual(hang["structuredContent"]["delivery"], "not_sent")
                self.assertEqual(hang["structuredContent"]["retry"], "safe")

                # Driver automatically restarts and succeeds on next observe
                ok = srv.handle_observe({"pid": 3, "window_id": 4, "discover_windows": False})
                self.assertFalse(ok["isError"])
                self.assertEqual(len(ok["structuredContent"]["elements"]), 1)
                self.assertIn('[1] AXButton "Go"', ok["content"][0]["text"])
            finally:
                srv.close()


if __name__ == "__main__":
    unittest.main()
