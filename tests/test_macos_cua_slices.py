"""Unit tests for clean-room macOS CUA Slices 1-4 in bin/agy-cua-jev-mcp."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
JEV_MCP_PATH = REPO_ROOT / "bin" / "agy-cua-jev-mcp"


def _load_jev_module():
    loader = importlib.machinery.SourceFileLoader("agy_cua_jev_mcp_slices", str(JEV_MCP_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


jev = _load_jev_module()


def _mock_http_choice(choice_id: str):
    def _post(req, _timeout_s):
        criteria = list(json.loads(req.data.decode("utf-8"))["questions"]["candidate"]["criteria"].keys())
        probs = {
            cid: (0.96 if cid == choice_id else round(0.04 / max(1, len(criteria) - 1), 6))
            for cid in criteria
        }
        return (
            200,
            json.dumps(
                {
                    "model": jev.PINNED_JEV_MODEL,
                    "answers": {"candidate": {"type": "choice", "choice": choice_id, "probabilities": probs}},
                    "usage": {"input_tokens": 12, "output_tokens": 3},
                }
            ),
        )

    return _post


def _make_obs_result(
    *,
    pid: int = 77,
    window_id: int = 9,
    snapshot_id: str = "s00000001",
    label_text: str = "0",
    display_generation: int | None = None,
    captured_monotonic_ns: int | None = None,
    secure_event_input_enabled: bool | None = None,
    secure_event_input_pid: int | None = None,
    input_monitoring: bool | None = None,
    interruption_revision: int | None = None,
    include_image: bool = False,
    elements: list[dict] | None = None,
) -> dict:
    sc: dict = {
        "pid": pid,
        "window_id": window_id,
        "snapshot_id": snapshot_id,
        "ui_tree_revision": 101,
        "window_bounds": {"x": 0, "y": 0, "width": 400, "height": 300},
        "elements_complete": True,
        "truncated": False,
        "elements": elements
        if elements is not None
        else [
            {"element_index": 0, "role": "AXWindow", "label": "Demo"},
            {"element_index": 1, "role": "AXButton", "label": "7", "enabled": True, "actions": ["AXPress"]},
            {"element_index": 2, "role": "AXTextField", "label": "Input", "enabled": True, "value": ""},
            {"element_index": 3, "role": "AXStaticText", "label": label_text, "value": label_text},
        ],
    }
    if display_generation is not None:
        sc["display_generation"] = display_generation
    if captured_monotonic_ns is not None:
        sc["captured_monotonic_ns"] = captured_monotonic_ns
    if secure_event_input_enabled is not None:
        sc["secure_event_input_enabled"] = secure_event_input_enabled
    if secure_event_input_pid is not None:
        sc["secure_event_input_pid"] = secure_event_input_pid
    if input_monitoring is not None:
        sc["input_monitoring"] = input_monitoring
    if interruption_revision is not None:
        sc["interruption_revision"] = interruption_revision

    content: list[dict] = [{"type": "text", "text": f"window_id={window_id} pid={pid} snapshot_id={snapshot_id}\n"}]
    if include_image:
        content.append({"type": "image", "mimeType": "image/png", "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB"})
    return {"content": content, "structuredContent": sc}


def _write_fake_mcp_driver(directory: Path, tools_list: list[dict], log_path: Path) -> Path:
    script = directory / "fake-cua-driver"
    script.write_text(
        "#!" + sys.executable + "\n"
        + textwrap.dedent(
            f"""
            import json, sys
            TOOLS = json.loads({json.dumps(json.dumps(tools_list))})
            LOG_PATH = {json.dumps(str(log_path))}

            def send(obj):
                sys.stdout.write(json.dumps(obj) + "\\n")
                sys.stdout.flush()

            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                method = msg.get("method")
                req_id = msg.get("id")
                params = msg.get("params") or {{}}
                if method == "initialize":
                    send({{
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {{
                            "protocolVersion": "2024-11-05",
                            "capabilities": {{"tools": {{}}}},
                            "serverInfo": {{"name": "cua-driver", "version": "0.62.0"}},
                        }},
                    }})
                elif method == "tools/list":
                    send({{"jsonrpc": "2.0", "id": req_id, "result": {{"tools": TOOLS}}}})
                elif method == "tools/call":
                    with open(LOG_PATH, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps({{"name": params.get("name"), "arguments": params.get("arguments")}}) + "\\n")
                    send({{"jsonrpc": "2.0", "id": req_id, "result": {{"content": [{{"type": "text", "text": "ok"}}], "structuredContent": {{"ok": True}}}}}})
                elif req_id is not None:
                    send({{"jsonrpc": "2.0", "id": req_id, "result": {{}}}})
            """
        )
    )
    script.chmod(0o755)
    return script


class Slice1DisplayGenerationTests(unittest.TestCase):
    def test_driver_client_probes_supports_display_generation_and_interruption_revision(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_path = root / "calls.jsonl"
            tools_with = [
                {
                    "name": "get_window_state",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"pid": {"type": "integer"}, "display_generation": {"type": "integer"}},
                    },
                },
                {
                    "name": "click",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "ui_tree_revision": {"type": "integer"},
                            "display_generation": {"type": "integer"},
                            "interruption_revision": {"type": "integer"},
                        },
                    },
                },
            ]
            drv_bin = _write_fake_mcp_driver(root, tools_with, log_path)
            client = jev.DriverClient(str(drv_bin), env={"PATH": os.environ.get("PATH", "")}, session_id="sess-s1")
            try:
                client.call_tool("get_window_state", {"pid": 77, "window_id": 9})
                self.assertTrue(client.supports_display_generation)
                self.assertTrue(client.supports_interruption_revision)
                self.assertTrue(client.supports_ui_tree_revision)
            finally:
                client.close()

            log_path_old = root / "calls-old.jsonl"
            tools_without = [
                {"name": "get_window_state", "inputSchema": {"type": "object", "properties": {"pid": {"type": "integer"}}}},
                {"name": "click", "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}}}},
            ]
            old_dir = root / "old"
            old_dir.mkdir()
            drv_old_bin = _write_fake_mcp_driver(old_dir, tools_without, log_path_old)
            old_client = jev.DriverClient(str(drv_old_bin), env={"PATH": os.environ.get("PATH", "")}, session_id="sess-old")
            try:
                old_client.call_tool("get_window_state", {"pid": 77, "window_id": 9})
                self.assertFalse(old_client.supports_display_generation)
                self.assertFalse(old_client.supports_interruption_revision)
                self.assertFalse(old_client.supports_ui_tree_revision)
            finally:
                old_client.close()

    def test_display_generation_extraction_forwarding_move_invalidation_and_stale_refusal(self):
        class Slice1Driver:
            def __init__(self, *, supports_display_gen: bool = True, stale_on_click: bool = False):
                self.timeout_ms = 5000
                self.session_id = "sess-1"
                self.supports_ui_tree_revision = True
                self.supports_display_generation = supports_display_gen
                self.supports_interruption_revision = False
                self.supports_agent_display = True
                self.supports_set_window_frame = True
                self.stale_on_click = stale_on_click
                self.calls: list[tuple[str, dict]] = []
                self.obs_n = 0

            def close(self):
                pass

            def call_tool(self, name, arguments, timeout_s=None, deadline_monotonic=None):
                self.calls.append((name, dict(arguments)))
                if name == "get_window_state":
                    self.obs_n += 1
                    snap = f"s100000{self.obs_n:02x}"
                    lbl = "7" if self.obs_n >= 3 else "0"
                    return _make_obs_result(
                        snapshot_id=snap,
                        label_text=lbl,
                        display_generation=14,
                        captured_monotonic_ns=9876543210 + self.obs_n,
                        include_image=bool(arguments.get("include_screenshot")),
                    )
                if name == "agent_display":
                    return {
                        "content": [{"type": "text", "text": "created"}],
                        "structuredContent": {"display_id": 55, "x": 1920, "y": 0, "width": 1920, "height": 1080},
                    }
                if name == "set_window_frame":
                    return {"content": [{"type": "text", "text": "moved"}], "structuredContent": {"ok": True}}
                if name == "click":
                    if self.stale_on_click:
                        return {
                            "isError": True,
                            "content": [{"type": "text", "text": "click refused: stale_display_frame"}],
                            "structuredContent": {
                                "effect": "refused",
                                "refusal": {"code": "stale_display_frame", "expected": 14, "current": 15},
                            },
                        }
                    return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {}}

        drv = Slice1Driver(supports_display_gen=True, stale_on_click=False)
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv,
            http_post=_mock_http_choice("ax.1.7"),
            keychain_reader=lambda _: None,
        )
        try:
            obs_res = srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            obs_sc = obs_res["structuredContent"]
            self.assertEqual(obs_sc["display_generation"], 14)
            self.assertEqual(obs_sc["captured_monotonic_ns"], 9876543211)
            self.assertEqual(srv._display_generations[(77, 9)], 14)

            # Desktop target tracking also works
            srv.record_desktop_observation({
                "content": [{"type": "text", "text": "desktop"}],
                "structuredContent": {"display_generation": 21, "captured_monotonic_ns": 123456789},
            })
            self.assertEqual(srv._display_generations["desktop"], 21)

            # jev_status surfaces display_generation + captured_monotonic_ns
            st_msg = srv.handle_message({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "jev_status", "arguments": {}},
            })
            st_sc = st_msg["result"]["structuredContent"]
            self.assertEqual(st_sc["display_generations"]["77:9"], 14)
            self.assertEqual(st_sc["display_generations"]["desktop"], 21)
            self.assertIn("captured_monotonic_ns", st_sc)

            # handle_step forwards display_generation when supports_display_generation is True
            step_res = srv.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click 7",
                "expected_postcondition": {"static_text_equals": "7"},
            })
            self.assertFalse(step_res["isError"], step_res["structuredContent"])
            click_calls = [a for n, a in drv.calls if n == "click"]
            self.assertEqual(len(click_calls), 1)
            self.assertEqual(click_calls[0]["display_generation"], 14)
            self.assertEqual(step_res["structuredContent"]["pre_display_generation"], 14)
            self.assertEqual(step_res["structuredContent"]["post_display_generation"], 14)

            # Move window to owned display invalidates _visual_snapshots AND tracked display_generation
            obs_vis = srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            self.assertIn((77, 9), srv._visual_snapshots)
            self.assertIn((77, 9), srv._display_generations)
            cr = srv.handle_agent_display({"action": "create", "width": 1920, "height": 1080})
            self.assertFalse(cr["isError"])
            mv = srv.handle_agent_display({"action": "move_window", "pid": 77, "window_id": 9, "display_id": 55})
            self.assertFalse(mv["isError"])
            self.assertNotIn((77, 9), srv._visual_snapshots)
            self.assertNotIn((77, 9), srv._display_generations)
            self.assertNotIn((77, 9), srv._captured_monotonic_ns)

            # Stale source_snapshot_id after move refuses cleanly
            stale_vis = srv.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click canvas",
                "mode": "deterministic",
                "source_snapshot_id": obs_vis["structuredContent"]["snapshot_id"],
                "candidates": [{"id": "c1", "description": "Click canvas", "tool": "click", "x": 100, "y": 100}],
            })
            self.assertTrue(stale_vis["isError"])
            self.assertEqual(stale_vis["structuredContent"]["status"], "stale_snapshot")
        finally:
            srv.close()

        # stale_display_frame refusal classifies pre-delivery not_sent/safe, evicts visual snapshots, does not halt
        drv_stale = Slice1Driver(supports_display_gen=True, stale_on_click=True)
        srv_stale = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv_stale,
            http_post=_mock_http_choice("c1"),
            keychain_reader=lambda _: None,
        )
        try:
            vis = srv_stale.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            vis_snap = vis["structuredContent"]["snapshot_id"]
            self.assertEqual(srv_stale._visual_snapshots[(77, 9)], vis_snap)

            res = srv_stale.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click button",
                "mode": "deterministic",
                "source_snapshot_id": vis_snap,
                "candidates": [{"id": "c1", "description": "Click at 100,100", "tool": "click", "x": 100, "y": 100}],
            })
            sc = res["structuredContent"]
            self.assertTrue(res["isError"])
            self.assertEqual(sc["status"], "stale_display_frame")
            self.assertEqual(sc["error_code"], "stale_display_frame")
            self.assertEqual(sc["delivery"], "not_sent")
            self.assertEqual(sc["retry"], "safe")
            self.assertFalse(sc["action_dispatched"])
            self.assertFalse(srv_stale.accounting.halted)
            self.assertNotIn((77, 9), srv_stale._visual_snapshots)
            self.assertNotIn((77, 9), srv_stale._display_generations)
        finally:
            srv_stale.close()

        # When supports_display_generation is False, display_generation is NOT forwarded
        drv_no_dg = Slice1Driver(supports_display_gen=False)
        srv_no_dg = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv_no_dg,
            http_post=_mock_http_choice("ax.1.7"),
            keychain_reader=lambda _: None,
        )
        try:
            srv_no_dg.handle_step({"pid": 77, "window_id": 9, "goal": "Click 7"})
            click_calls = [a for n, a in drv_no_dg.calls if n == "click"]
            self.assertEqual(len(click_calls), 1)
            self.assertNotIn("display_generation", click_calls[0])
        finally:
            srv_no_dg.close()


class Slice2SecureEventInputTests(unittest.TestCase):
    def test_secure_event_input_pre_delivery_guard_and_allow_override(self):
        class SecureInputDriver:
            def __init__(self, *, sei_enabled: bool = True, sei_pid: int | None = 8812, driver_refusal: str | None = None):
                self.timeout_ms = 5000
                self.session_id = "sess-s2"
                self.supports_ui_tree_revision = True
                self.supports_display_generation = False
                self.supports_interruption_revision = False
                self.sei_enabled = sei_enabled
                self.sei_pid = sei_pid
                self.driver_refusal = driver_refusal
                self.calls: list[tuple[str, dict]] = []
                self.obs_n = 0

            def close(self):
                pass

            def call_tool(self, name, arguments, timeout_s=None, deadline_monotonic=None):
                self.calls.append((name, dict(arguments)))
                if name == "get_window_state":
                    self.obs_n += 1
                    snap = f"s200000{self.obs_n:02x}"
                    return _make_obs_result(
                        snapshot_id=snap,
                        label_text="typed" if self.obs_n >= 3 else "0",
                        secure_event_input_enabled=self.sei_enabled,
                        secure_event_input_pid=self.sei_pid,
                        input_monitoring=True,
                    )
                if self.driver_refusal is not None:
                    ref_body = {"code": self.driver_refusal}
                    if self.driver_refusal == "secure_event_input_active":
                        ref_body["secure_event_input_pid"] = self.sei_pid
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": f"refused: {self.driver_refusal}"}],
                        "structuredContent": {"effect": "refused", "refusal": ref_body},
                    }
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

        drv = SecureInputDriver(sei_enabled=True, sei_pid=8812)
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv,
            http_post=_mock_http_choice("k1"),
            keychain_reader=lambda _: None,
        )
        try:
            obs = srv.handle_observe({"pid": 77, "window_id": 9, "discover_windows": False})
            obs_sc = obs["structuredContent"]
            self.assertIs(obs_sc["secure_event_input_enabled"], True)
            self.assertEqual(obs_sc["secure_event_input_pid"], 8812)
            self.assertIs(obs_sc["input_monitoring"], True)

            # jev_status surfaces security metadata
            st_msg = srv.handle_message({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "jev_status", "arguments": {}},
            })
            st_sc = st_msg["result"]["structuredContent"]
            self.assertIs(st_sc["secure_event_input_enabled"], True)
            self.assertEqual(st_sc["secure_event_input_pid"], 8812)
            self.assertIs(st_sc["input_monitoring"], True)

            # All three synthetic keystroke tools fail closed pre-delivery without dispatching
            for tool_name, extra_args in (
                ("type_text", {"element_index": 2, "text": "hello"}),
                ("press_key", {"key": "Return"}),
                ("hotkey", {"keys": ["cmd", "a"]}),
            ):
                with self.subTest(tool=tool_name):
                    before_count = len(drv.calls)
                    res = srv.handle_step({
                        "pid": 77,
                        "window_id": 9,
                        "goal": f"Run {tool_name}",
                        "mode": "deterministic",
                        "candidates": [{"id": "k1", "description": f"Run {tool_name}", "tool": tool_name, **extra_args}],
                    })
                    sc = res["structuredContent"]
                    self.assertTrue(res["isError"])
                    self.assertEqual(sc["status"], "secure_event_input_active")
                    self.assertEqual(sc["error_code"], "secure_event_input_active")
                    self.assertEqual(sc["delivery"], "not_sent")
                    self.assertEqual(sc["retry"], "safe")
                    self.assertEqual(sc["secure_event_input_pid"], 8812)
                    self.assertFalse(sc["action_dispatched"])
                    self.assertFalse(srv.accounting.halted)
                    dispatched_names = [n for n, _ in drv.calls[before_count:]]
                    self.assertNotIn(tool_name, dispatched_names)

            # Same guard protects jev_batch
            batch_res = srv.handle_batch({
                "pid": 77,
                "window_id": 9,
                "steps": [
                    {
                        "goal": "Press Return",
                        "mode": "deterministic",
                        "candidates": [{"id": "k1", "description": "Press Return", "tool": "press_key", "key": "Return"}],
                        "expected_postcondition": {"static_text_equals": "typed"},
                    }
                ],
            })
            bsc = batch_res["structuredContent"]
            self.assertTrue(batch_res["isError"])
            self.assertEqual(bsc["status"], "secure_event_input_active")
            self.assertEqual(bsc["error_code"], "secure_event_input_active")
            self.assertEqual(bsc["delivery"], "not_sent")
            self.assertEqual(bsc["retry"], "safe")
            self.assertEqual(bsc["secure_event_input_pid"], 8812)

            # Explicit allow_secure_input=True allows keystroke dispatch
            allowed = srv.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Press Return",
                "mode": "deterministic",
                "allow_secure_input": True,
                "candidates": [{"id": "k1", "description": "Press Return", "tool": "press_key", "key": "Return"}],
            })
            self.assertFalse(allowed["isError"], allowed["structuredContent"])
            self.assertTrue(any(n == "press_key" for n, _ in drv.calls))
        finally:
            srv.close()

        # Driver-returned secure_event_input_active and input_monitoring_missing classify as not_sent/safe
        for ref_code in ("secure_event_input_active", "input_monitoring_missing"):
            with self.subTest(ref_code=ref_code):
                d_ref = SecureInputDriver(sei_enabled=False, sei_pid=9901, driver_refusal=ref_code)
                s_ref = jev.JevMcpServer(
                    env={"TYPESAFE_API_KEY": "test-key"},
                    driver_client=d_ref,
                    http_post=_mock_http_choice("k1"),
                    keychain_reader=lambda _: None,
                )
                try:
                    res = s_ref.handle_step({
                        "pid": 77,
                        "window_id": 9,
                        "goal": "Click 7",
                        "mode": "deterministic",
                        "candidates": [{"id": "k1", "description": "Click 7", "tool": "click", "element_index": 1}],
                    })
                    sc = res["structuredContent"]
                    self.assertTrue(res["isError"])
                    self.assertEqual(sc["status"], ref_code)
                    self.assertEqual(sc["error_code"], ref_code)
                    self.assertEqual(sc["delivery"], "not_sent")
                    self.assertEqual(sc["retry"], "safe")
                    self.assertFalse(s_ref.accounting.halted)
                    if ref_code == "secure_event_input_active":
                        self.assertEqual(sc["secure_event_input_pid"], 9901)
                finally:
                    s_ref.close()


class Slice3PreemptionAndDoubleEscapeTests(unittest.TestCase):
    def test_interruption_revision_forwarding_human_preemption_batch_halt_and_reobserve_gate(self):
        class PreemptionDriver:
            def __init__(self):
                self.timeout_ms = 5000
                self.session_id = "sess-s3"
                self.supports_ui_tree_revision = True
                self.supports_display_generation = False
                self.supports_interruption_revision = True
                self.calls: list[tuple[str, dict]] = []
                self.obs_n = 0
                self.click_n = 0
                self.current_int_rev = 3
                self.preempt_on_click_n: int | None = 2

            def close(self):
                pass

            def call_tool(self, name, arguments, timeout_s=None, deadline_monotonic=None):
                self.calls.append((name, dict(arguments)))
                if name == "get_window_state":
                    self.obs_n += 1
                    snap = f"s300000{self.obs_n:02x}"
                    lbl = "7" if self.click_n >= 1 else "0"
                    return _make_obs_result(
                        snapshot_id=snap,
                        label_text=lbl,
                        interruption_revision=self.current_int_rev,
                        include_image=bool(arguments.get("include_screenshot")),
                    )
                if name == "click":
                    self.click_n += 1
                    if self.preempt_on_click_n is not None and self.click_n == self.preempt_on_click_n:
                        self.current_int_rev = 4
                        return {
                            "isError": True,
                            "content": [{"type": "text", "text": "click refused: human_preempted"}],
                            "structuredContent": {
                                "effect": "refused",
                                "refusal": {
                                    "code": "human_preempted",
                                    "interruption_revision": 4,
                                    "interruption_kind": "pointer_move",
                                    "cooldown_remaining_ms": 650,
                                },
                            },
                        }
                    return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {}}

        drv = PreemptionDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv,
            http_post=_mock_http_choice("ax.1.7"),
            keychain_reader=lambda _: None,
        )
        try:
            # Initial visual observation at interruption_revision=3
            obs0 = srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            snap0 = obs0["structuredContent"]["snapshot_id"]
            self.assertEqual(obs0["structuredContent"]["interruption_revision"], 3)
            self.assertIn((77, 9), srv._visual_snapshots)
            self.assertIn((77, 9), srv._last_observations)
            self.assertIn((77, 9), srv._window_token_cache)

            # 3-step batch: step 0 verifies, step 1 hits human_preempted -> immediate halt, no retry
            batch_res = srv.handle_batch({
                "pid": 77,
                "window_id": 9,
                "allow_interstep_drift": True,
                "chain_observations": True,
                "steps": [
                    {
                        "goal": "Step 0 click 7",
                        "mode": "deterministic",
                        "candidates": [{"id": "s0", "description": "Click 7", "tool": "click", "element_index": 1}],
                        "expected_postcondition": {"static_text_equals": "7"},
                    },
                    {
                        "goal": "Step 1 click 7",
                        "mode": "deterministic",
                        "candidates": [{"id": "s1", "description": "Click 7", "tool": "click", "element_index": 1}],
                        "expected_postcondition": {"static_text_equals": "7"},
                    },
                    {
                        "goal": "Step 2 click 7",
                        "mode": "deterministic",
                        "candidates": [{"id": "s2", "description": "Click 7", "tool": "click", "element_index": 1}],
                        "expected_postcondition": {"static_text_equals": "7"},
                    },
                ],
            })
            bsc = batch_res["structuredContent"]
            self.assertTrue(batch_res["isError"])
            self.assertEqual(bsc["status"], "human_preempted")
            self.assertEqual(bsc["error_code"], "human_preempted")
            self.assertEqual(bsc["interruption_revision"], 4)
            self.assertEqual(bsc["interruption_kind"], "pointer_move")
            self.assertEqual(bsc["cooldown_remaining_ms"], 650)
            self.assertEqual(len(bsc["completed_steps"]), 1)
            self.assertEqual(bsc["failed_step"]["step_index"], 1)
            self.assertEqual(bsc["failed_step"]["delivery"], "not_sent")
            self.assertEqual(bsc["failed_step"]["retry"], "after_reobserve")
            self.assertEqual(len(bsc["remaining_steps"]), 1)
            self.assertEqual(bsc["remaining_steps"][0]["step_index"], 2)
            # Never auto-retried click on preemption
            click_calls = [a for n, a in drv.calls if n == "click"]
            self.assertEqual(len(click_calls), 2)
            self.assertEqual(click_calls[0]["interruption_revision"], 3)
            self.assertEqual(click_calls[1]["interruption_revision"], 3)
            # Caches evicted and session NOT halted (only double_escape_abort halts)
            self.assertFalse(srv.accounting.halted)
            self.assertEqual(srv._last_observations, {})
            self.assertEqual(srv._visual_snapshots, {})
            self.assertEqual(srv._window_token_cache, {})

            # Coordinate-addressed jev_step refuses fail-closed before re-observation
            calls_before_gate = len(drv.calls)
            coord_step = srv.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click canvas",
                "mode": "deterministic",
                "source_snapshot_id": snap0,
                "candidates": [{"id": "c1", "description": "Click canvas", "tool": "click", "x": 120, "y": 80}],
            })
            csc = coord_step["structuredContent"]
            self.assertTrue(coord_step["isError"])
            self.assertEqual(csc["status"], "reobserve_required_after_interruption")
            self.assertEqual(csc["error_code"], "reobserve_required_after_interruption")
            self.assertEqual(csc["delivery"], "not_sent")
            self.assertEqual(csc["retry"], "after_reobserve")
            self.assertEqual(csc["interruption_revision"], 4)
            self.assertEqual(len(drv.calls), calls_before_gate)

            # Coordinate-addressed jev_batch also refuses fail-closed and blocks chain_observations
            coord_batch = srv.handle_batch({
                "pid": 77,
                "window_id": 9,
                "allow_interstep_drift": True,
                "chain_observations": True,
                "steps": [
                    {
                        "goal": "Click canvas",
                        "mode": "deterministic",
                        "candidates": [{"id": "c1", "description": "Click canvas", "tool": "click", "x": 120, "y": 80}],
                        "expected_postcondition": {"static_text_equals": "7"},
                    }
                ],
            })
            cbsc = coord_batch["structuredContent"]
            self.assertTrue(coord_batch["isError"])
            self.assertEqual(cbsc["status"], "reobserve_required_after_interruption")
            self.assertEqual(cbsc["delivery"], "not_sent")
            self.assertEqual(cbsc["retry"], "after_reobserve")
            self.assertFalse(cbsc["chain_observations_effective"])
            self.assertEqual(len(drv.calls), calls_before_gate)

            # A stale jev_observe with older interruption_revision (< 4) does NOT clear the gate
            drv.current_int_rev = 3
            srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            self.assertTrue(srv._is_coordinate_blocked_by_interruption(77, 9))

            # Fresh jev_observe at updated interruption_revision=4 clears coordinate gate for (77, 9)
            drv.current_int_rev = 4
            drv.preempt_on_click_n = None
            obs_fresh = srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            self.assertFalse(srv._is_coordinate_blocked_by_interruption(77, 9))
            fresh_snap = obs_fresh["structuredContent"]["snapshot_id"]

            # Coordinate action now succeeds and forwards interruption_revision=4
            ok_coord = srv.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click canvas",
                "mode": "deterministic",
                "source_snapshot_id": fresh_snap,
                "candidates": [{"id": "c1", "description": "Click canvas", "tool": "click", "x": 120, "y": 80}],
            })
            self.assertFalse(ok_coord["isError"], ok_coord["structuredContent"])
            last_click = [a for n, a in drv.calls if n == "click"][-1]
            self.assertEqual(last_click["interruption_revision"], 4)
        finally:
            srv.close()

    def test_double_escape_abort_halts_session_until_reset(self):
        class AbortDriver:
            def __init__(self):
                self.timeout_ms = 5000
                self.session_id = "sess-abort"
                self.supports_ui_tree_revision = True
                self.supports_display_generation = False
                self.supports_interruption_revision = True
                self.calls: list[tuple[str, dict]] = []
                self.obs_n = 0

            def close(self):
                pass

            def call_tool(self, name, arguments, timeout_s=None, deadline_monotonic=None):
                self.calls.append((name, dict(arguments)))
                if name == "get_window_state":
                    self.obs_n += 1
                    return _make_obs_result(snapshot_id=f"s400000{self.obs_n:02x}", interruption_revision=7)
                if name == "click":
                    return {
                        "isError": True,
                        "content": [{"type": "text", "text": "aborted by double Escape"}],
                        "structuredContent": {
                            "effect": "refused",
                            "refusal": {
                                "code": "double_escape_abort",
                                "interruption_revision": 8,
                                "interruption_kind": "double_escape",
                                "cooldown_remaining_ms": 0,
                            },
                        },
                    }
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {}}

        drv = AbortDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv,
            http_post=_mock_http_choice("ax.1.7"),
            keychain_reader=lambda _: None,
        )
        try:
            res = srv.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click 7",
                "mode": "deterministic",
                "candidates": [{"id": "c1", "description": "Click 7", "tool": "click", "element_index": 1}],
            })
            sc = res["structuredContent"]
            self.assertTrue(res["isError"])
            self.assertEqual(sc["status"], "double_escape_abort")
            self.assertEqual(sc["error_code"], "double_escape_abort")
            self.assertEqual(sc["delivery"], "not_sent")
            self.assertEqual(sc["retry"], "unsafe")
            self.assertEqual(sc["interruption_revision"], 8)
            self.assertEqual(sc["interruption_kind"], "double_escape")
            self.assertTrue(srv.accounting.halted)
            self.assertEqual(srv.accounting.halt_reason, "double_escape_abort")

            # Subsequent mutating calls refuse fail-closed without calling driver
            calls_after_abort = len(drv.calls)
            next_step = srv.handle_step({"pid": 77, "window_id": 9, "goal": "Click 7"})
            self.assertTrue(next_step["isError"])
            self.assertEqual(next_step["structuredContent"]["status"], "halted")
            self.assertEqual(next_step["structuredContent"]["reason"], "double_escape_abort")
            self.assertEqual(next_step["structuredContent"]["retry"], "unsafe")

            next_batch = srv.handle_batch({
                "pid": 77,
                "window_id": 9,
                "steps": [{"goal": "Click 7", "expected_postcondition": {"static_text_equals": "7"}}],
            })
            self.assertTrue(next_batch["isError"])
            self.assertEqual(next_batch["structuredContent"]["status"], "halted")
            self.assertEqual(next_batch["structuredContent"]["reason"], "double_escape_abort")

            next_disp = srv.handle_agent_display({"action": "create", "width": 1280, "height": 720})
            self.assertTrue(next_disp["isError"])
            self.assertEqual(next_disp["structuredContent"]["status"], "halted")
            self.assertEqual(next_disp["structuredContent"]["reason"], "double_escape_abort")

            self.assertEqual(len(drv.calls), calls_after_abort)
        finally:
            srv.close()


class Slice4CursorModeAndSessionScopedToolsTests(unittest.TestCase):
    def test_session_scoped_driver_tools_contains_all_slice4_tools(self):
        required = {
            "set_agent_cursor_mode",
            "set_overlay_annotation",
            "remove_overlay_annotation",
            "clear_overlay_annotations",
            "list_overlay_annotations",
            "get_preemption_state",
            "configure_preemption",
            "run_steps",
        }
        self.assertTrue(required.issubset(jev.SESSION_SCOPED_DRIVER_TOOLS))

    def test_driver_client_cursor_modes(self):
        tools_with_mode_tool = [
            {"name": "set_agent_cursor_mode", "inputSchema": {"type": "object", "properties": {"mode": {"type": "string"}}}},
            {"name": "set_agent_cursor_enabled", "inputSchema": {"type": "object", "properties": {"enabled": {"type": "boolean"}}}},
            {"name": "set_overlay_annotation", "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}}},
            {"name": "get_preemption_state", "inputSchema": {"type": "object", "properties": {}}},
        ]
        tools_with_enabled_mode_prop = [
            {
                "name": "set_agent_cursor_enabled",
                "inputSchema": {"type": "object", "properties": {"enabled": {"type": "boolean"}, "mode": {"type": "string"}}},
            },
        ]
        tools_legacy = [
            {"name": "set_agent_cursor_enabled", "inputSchema": {"type": "object", "properties": {"enabled": {"type": "boolean"}}}},
        ]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1. Default ("off") disables cursor for background speed
            d1 = root / "off"
            d1.mkdir()
            log1 = d1 / "calls.jsonl"
            b1 = _write_fake_mcp_driver(d1, tools_with_mode_tool, log1)
            c1 = jev.DriverClient(str(b1), env={"PATH": os.environ.get("PATH", "")}, session_id="s-off")
            try:
                c1.call_tool("get_preemption_state", {})
                self.assertEqual(c1.active_cursor_mode, "off")
                self.assertTrue(c1.supports_agent_cursor_mode)
                self.assertTrue(c1.supports_overlay_annotations)
                self.assertTrue(c1.supports_preemption_state)
            finally:
                c1.close()
            calls1 = [json.loads(line) for line in log1.read_text().splitlines()]
            self.assertIn({"name": "set_agent_cursor_enabled", "arguments": {"session": "s-off", "enabled": False}}, calls1)
            # Session ID attached to new SESSION_SCOPED_DRIVER_TOOLS
            self.assertIn({"name": "get_preemption_state", "arguments": {"session": "s-off"}}, calls1)

            # 2. "parked" uses set_agent_cursor_mode({"mode": "parked"}) when supported
            d2 = root / "parked1"
            d2.mkdir()
            log2 = d2 / "calls.jsonl"
            b2 = _write_fake_mcp_driver(d2, tools_with_mode_tool, log2)
            c2 = jev.DriverClient(
                str(b2),
                env={"PATH": os.environ.get("PATH", ""), "AGY_CUA_JEV_CURSOR_MODE": "parked"},
                session_id="s-parked",
            )
            try:
                c2.call_tool("set_overlay_annotation", {"id": "ann-1", "shape": "box"})
                self.assertEqual(c2.active_cursor_mode, "parked")
            finally:
                c2.close()
            calls2 = [json.loads(line) for line in log2.read_text().splitlines()]
            self.assertIn({"name": "set_agent_cursor_mode", "arguments": {"session": "s-parked", "mode": "parked"}}, calls2)
            self.assertIn(
                {"name": "set_overlay_annotation", "arguments": {"id": "ann-1", "shape": "box", "session": "s-parked"}},
                calls2,
            )

            # 3. "parked" falls back to set_agent_cursor_enabled({"enabled": True, "mode": "parked"}) when supported
            d3 = root / "parked2"
            d3.mkdir()
            log3 = d3 / "calls.jsonl"
            b3 = _write_fake_mcp_driver(d3, tools_with_enabled_mode_prop, log3)
            c3 = jev.DriverClient(
                str(b3),
                env={"PATH": os.environ.get("PATH", ""), "AGY_CUA_JEV_CURSOR_MODE": "parked"},
                session_id="s-parked2",
            )
            try:
                c3.call_tool("list_overlay_annotations", {})
                self.assertEqual(c3.active_cursor_mode, "parked")
            finally:
                c3.close()
            calls3 = [json.loads(line) for line in log3.read_text().splitlines()]
            self.assertIn(
                {"name": "set_agent_cursor_enabled", "arguments": {"session": "s-parked2", "enabled": True, "mode": "parked"}},
                calls3,
            )

            # 4. "parked" on older driver without parked support fails safe to off
            d4 = root / "parked_old"
            d4.mkdir()
            log4 = d4 / "calls.jsonl"
            b4 = _write_fake_mcp_driver(d4, tools_legacy, log4)
            c4 = jev.DriverClient(
                str(b4),
                env={"PATH": os.environ.get("PATH", ""), "AGY_CUA_JEV_CURSOR_MODE": "parked"},
                session_id="s-oldp",
            )
            try:
                c4.call_tool("get_window_state", {"pid": 1, "window_id": 1})
                self.assertEqual(c4.active_cursor_mode, "off")
            finally:
                c4.close()
            calls4 = [json.loads(line) for line in log4.read_text().splitlines()]
            self.assertIn({"name": "set_agent_cursor_enabled", "arguments": {"session": "s-oldp", "enabled": False}}, calls4)

            # 5. "hardware" mode and legacy AGY_CUA_JEV_LEGACY_CURSOR=1
            d5 = root / "hw"
            d5.mkdir()
            log5 = d5 / "calls.jsonl"
            b5 = _write_fake_mcp_driver(d5, tools_with_mode_tool, log5)
            c5 = jev.DriverClient(
                str(b5),
                env={"PATH": os.environ.get("PATH", ""), "AGY_CUA_JEV_CURSOR_MODE": "hardware"},
                session_id="s-hw",
            )
            try:
                c5.call_tool("get_window_state", {"pid": 1, "window_id": 1})
                self.assertEqual(c5.active_cursor_mode, "hardware")
            finally:
                c5.close()
            calls5 = [json.loads(line) for line in log5.read_text().splitlines()]
            self.assertIn({"name": "set_agent_cursor_mode", "arguments": {"session": "s-hw", "mode": "hardware"}}, calls5)

            d6 = root / "legacy"
            d6.mkdir()
            log6 = d6 / "calls.jsonl"
            b6 = _write_fake_mcp_driver(d6, tools_with_mode_tool, log6)
            c6 = jev.DriverClient(
                str(b6),
                env={"PATH": os.environ.get("PATH", ""), "AGY_CUA_JEV_LEGACY_CURSOR": "1"},
                session_id="s-leg",
            )
            try:
                c6.call_tool("get_window_state", {"pid": 1, "window_id": 1})
                self.assertEqual(c6.active_cursor_mode, "hardware")
            finally:
                c6.close()
            calls6 = [json.loads(line) for line in log6.read_text().splitlines()]
            self.assertFalse(any(c["name"] == "set_agent_cursor_enabled" for c in calls6))

    def test_jev_mcp_stdlib_only_imports(self):
        tree = ast.parse(JEV_MCP_PATH.read_text(encoding="utf-8"), filename=str(JEV_MCP_PATH))
        allowed_local = {"reflex_fastpath"}
        bad_imports: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in sys.stdlib_module_names and top not in allowed_local:
                        bad_imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    if top not in sys.stdlib_module_names and top not in allowed_local:
                        bad_imports.append(node.module)
        self.assertEqual(bad_imports, [], f"Non-stdlib imports found in bin/agy-cua-jev-mcp: {bad_imports}")


class VerifierAuditRegressionTests(unittest.TestCase):
    def test_p1_1_display_switch_between_visual_observe_and_coord_step_refuses_stale_display_frame(self):
        class SwitchingDisplayDriver:
            def __init__(self):
                self.timeout_ms = 5000
                self.session_id = "sess-switch"
                self.supports_ui_tree_revision = True
                self.supports_display_generation = True
                self.supports_interruption_revision = False
                self.calls: list[tuple[str, dict]] = []
                self.gen = 14
                self.obs_n = 0

            def close(self):
                pass

            def call_tool(self, name, arguments, timeout_s=None, deadline_monotonic=None):
                self.calls.append((name, dict(arguments)))
                if name == "get_window_state":
                    self.obs_n += 1
                    return _make_obs_result(
                        snapshot_id=f"s500000{self.obs_n:02x}",
                        display_generation=self.gen,
                        captured_monotonic_ns=1000 + self.obs_n,
                        include_image=bool(arguments.get("include_screenshot")),
                    )
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

        drv = SwitchingDisplayDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv,
            http_post=_mock_http_choice("c1"),
            keychain_reader=lambda _: None,
        )
        try:
            vis = srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            vis_snap = vis["structuredContent"]["snapshot_id"]
            self.assertEqual(srv._visual_snapshot_display_generations[(77, 9)], 14)

            # Display switches before coordinate step runs
            drv.gen = 15
            res = srv.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click button at stale coords",
                "mode": "deterministic",
                "source_snapshot_id": vis_snap,
                "candidates": [{"id": "c1", "description": "Click canvas", "tool": "click", "x": 100, "y": 100}],
            })
            sc = res["structuredContent"]
            self.assertTrue(res["isError"])
            self.assertEqual(sc["status"], "stale_display_frame")
            self.assertEqual(sc["error_code"], "stale_display_frame")
            self.assertEqual(sc["delivery"], "not_sent")
            self.assertEqual(sc["retry"], "safe")
            self.assertEqual(sc["expected_display_generation"], 14)
            self.assertEqual(sc["pre_display_generation"], 15)
            self.assertFalse(sc["action_dispatched"])
            self.assertFalse(srv.accounting.halted)
            self.assertNotIn((77, 9), srv._visual_snapshots)
            self.assertNotIn((77, 9), srv._visual_snapshot_display_generations)
            self.assertNotIn((77, 9), srv._display_generations)
            self.assertFalse(any(n == "click" for n, _ in drv.calls))
        finally:
            srv.close()

    def test_p1_2_per_tool_capability_sets_never_inject_into_unsupported_tools(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_path = root / "calls.jsonl"
            tools_schema = [
                {
                    "name": "get_window_state",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"pid": {"type": "integer"}, "display_generation": {"type": "integer"}},
                    },
                },
                {
                    "name": "click",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"pid": {"type": "integer"}, "interruption_revision": {"type": "integer"}},
                    },
                },
                {
                    "name": "invoke_menu",
                    "inputSchema": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"pid": {"type": "integer"}, "window_id": {"type": "integer"}, "path": {"type": "array"}},
                    },
                },
            ]
            drv_bin = _write_fake_mcp_driver(root, tools_schema, log_path)
            client = jev.DriverClient(str(drv_bin), env={"PATH": os.environ.get("PATH", "")}, session_id="s-cap")
            try:
                client.call_tool("get_window_state", {"pid": 77, "window_id": 9})
                self.assertTrue(client.supports_display_generation)
                self.assertTrue(client.supports_interruption_revision)
                self.assertEqual(client._display_generation_tools, {"get_window_state"})
                self.assertEqual(client._interruption_revision_tools, {"click"})

                srv = jev.JevMcpServer(
                    env={"TYPESAFE_API_KEY": "test-key"},
                    driver_client=client,
                    http_post=_mock_http_choice("m1"),
                    keychain_reader=lambda _: None,
                )
                pre_obs = {"display_generation": 12, "interruption_revision": 5}
                # invoke_menu advertises neither -> receives neither
                menu_args = {"pid": 77, "window_id": 9, "path": ["File", "Save"]}
                srv._attach_macos_dispatch_fences(client, "invoke_menu", menu_args, pre_obs, target=(77, 9))
                self.assertNotIn("display_generation", menu_args)
                self.assertNotIn("interruption_revision", menu_args)

                # click advertises interruption_revision only -> gets interruption_revision, NOT display_generation
                click_args = {"pid": 77, "window_id": 9}
                srv._attach_macos_dispatch_fences(client, "click", click_args, pre_obs, target=(77, 9))
                self.assertNotIn("display_generation", click_args)
                self.assertEqual(click_args["interruption_revision"], 5)
            finally:
                client.close()

    def test_p1_3_post_interruption_gate_blocks_all_three_bypasses(self):
        class BypassCheckDriver:
            def __init__(self):
                self.timeout_ms = 5000
                self.session_id = "sess-bypass"
                self.supports_ui_tree_revision = True
                self.supports_display_generation = False
                self.supports_interruption_revision = True
                self.calls: list[tuple[str, dict]] = []
                self.obs_n = 0
                self.next_int_rev: int | None = 4
                self.next_frame_valid = True

            def close(self):
                pass

            def call_tool(self, name, arguments, timeout_s=None, deadline_monotonic=None):
                self.calls.append((name, dict(arguments)))
                if name == "get_window_state":
                    self.obs_n += 1
                    res = _make_obs_result(
                        pid=arguments["pid"],
                        window_id=arguments["window_id"],
                        snapshot_id=f"s600000{self.obs_n:02x}",
                        interruption_revision=self.next_int_rev,
                        include_image=bool(arguments.get("include_screenshot")),
                    )
                    if not self.next_frame_valid:
                        res["structuredContent"]["screenshot_frame_valid"] = False
                    return res
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}

        drv = BypassCheckDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv,
            http_post=_mock_http_choice("c1"),
            keychain_reader=lambda _: None,
        )
        try:
            srv._handle_interruption_state(
                "human_preempted",
                {"interruption_revision": 4, "interruption_kind": "pointer_move", "cooldown_remaining_ms": 500},
            )
            self.assertTrue(srv._is_coordinate_blocked_by_interruption(77, 9))

            # (a) jev_observe omitting interruption_revision (None) must NOT clear gate_rev=4
            drv.next_int_rev = None
            srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            self.assertTrue(srv._is_coordinate_blocked_by_interruption(77, 9))

            # (b1) Text-only jev_observe (include_screenshot=False) at rev=4 must NOT clear coordinate gate
            drv.next_int_rev = 4
            srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": False, "discover_windows": False})
            self.assertTrue(srv._is_coordinate_blocked_by_interruption(77, 9))

            # (b2) Failed screenshot (screenshot_frame_valid=False) at rev=4 must NOT clear coordinate gate
            drv.next_frame_valid = False
            srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            self.assertTrue(srv._is_coordinate_blocked_by_interruption(77, 9))
            drv.next_frame_valid = True

            # (c) Valid visual observe on UNRELATED window (88, 22) unblocks (88, 22) but NOT (77, 9)
            srv.handle_observe({"pid": 88, "window_id": 22, "include_screenshot": True, "discover_windows": False})
            self.assertFalse(srv._is_coordinate_blocked_by_interruption(88, 22))
            self.assertTrue(srv._is_coordinate_blocked_by_interruption(77, 9))

            refused = srv.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click coords on (77, 9)",
                "mode": "deterministic",
                "candidates": [{"id": "c1", "description": "Click canvas", "tool": "click", "x": 50, "y": 50}],
            })
            self.assertTrue(refused["isError"])
            self.assertEqual(refused["structuredContent"]["status"], "reobserve_required_after_interruption")

            # Valid visual observe on matching target (77, 9) at rev=4 finally unblocks (77, 9)
            srv.handle_observe({"pid": 77, "window_id": 9, "include_screenshot": True, "discover_windows": False})
            self.assertFalse(srv._is_coordinate_blocked_by_interruption(77, 9))
        finally:
            srv.close()

    def test_p1_4_batch_with_prefix_element_step_and_coord_step_accounts_for_all_steps(self):
        class PrefixBatchDriver:
            def __init__(self):
                self.timeout_ms = 5000
                self.session_id = "sess-p14"
                self.supports_ui_tree_revision = True
                self.supports_display_generation = False
                self.supports_interruption_revision = True
                self.obs_n = 0
                self.click_n = 0

            def close(self):
                pass

            def call_tool(self, name, arguments, timeout_s=None, deadline_monotonic=None):
                if name == "get_window_state":
                    self.obs_n += 1
                    lbl = "7" if self.click_n >= 1 else "0"
                    return _make_obs_result(snapshot_id=f"s700000{self.obs_n:02x}", label_text=lbl, interruption_revision=5)
                if name == "click":
                    self.click_n += 1
                    return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"effect": "confirmed"}}
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {}}

        drv = PrefixBatchDriver()
        srv = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv,
            http_post=_mock_http_choice("s0"),
            keychain_reader=lambda _: None,
        )
        try:
            srv._handle_interruption_state(
                "human_preempted",
                {"interruption_revision": 5, "interruption_kind": "pointer_move", "cooldown_remaining_ms": 200},
            )
            res = srv.handle_batch({
                "pid": 77,
                "window_id": 9,
                "allow_interstep_drift": True,
                "chain_observations": True,
                "steps": [
                    {
                        "goal": "Element click 0",
                        "mode": "deterministic",
                        "candidates": [{"id": "s0", "description": "Click 7", "tool": "click", "element_index": 1}],
                        "expected_postcondition": {"static_text_equals": "7"},
                    },
                    {
                        "goal": "Coord click 1",
                        "mode": "deterministic",
                        "candidates": [{"id": "s1", "description": "Click canvas", "tool": "click", "x": 100, "y": 100}],
                        "expected_postcondition": {"static_text_equals": "7"},
                    },
                    {
                        "goal": "Element click 2",
                        "mode": "deterministic",
                        "candidates": [{"id": "s2", "description": "Click 7", "tool": "click", "element_index": 1}],
                        "expected_postcondition": {"static_text_equals": "7"},
                    },
                ],
            })
            bsc = res["structuredContent"]
            self.assertTrue(res["isError"])
            self.assertEqual(bsc["status"], "reobserve_required_after_interruption")
            self.assertFalse(bsc["chain_observations_effective"])
            self.assertEqual([s["step_index"] for s in bsc["completed_steps"]], [0])
            self.assertEqual(bsc["failed_step"]["step_index"], 1)
            self.assertEqual([s["step_index"] for s in bsc["remaining_steps"]], [2])
            self.assertEqual(len(bsc["completed_steps"]) + 1 + len(bsc["remaining_steps"]), bsc["total_steps"])
        finally:
            srv.close()

    def test_p2_5_and_nits_browser_preemption_refusal_without_isError_and_cursor_fallback(self):
        class RefusalNoIsErrorDriver:
            def __init__(self, mode: str):
                self.timeout_ms = 5000
                self.session_id = "sess-p25"
                self.supports_ui_tree_revision = True
                self.supports_display_generation = True
                self.supports_interruption_revision = True
                self.mode = mode
                self.calls: list[tuple[str, dict]] = []
                self.obs_n = 0

            def close(self):
                pass

            def call_tool(self, name, arguments, timeout_s=None, deadline_monotonic=None):
                self.calls.append((name, dict(arguments)))
                if name == "get_window_state":
                    self.obs_n += 1
                    return _make_obs_result(
                        snapshot_id=f"s800000{self.obs_n:02x}",
                        display_generation=9,
                        interruption_revision=2,
                        secure_event_input_enabled=True,
                        secure_event_input_pid=(444 if self.obs_n == 1 else None),
                    )
                if name == "get_browser_state":
                    self.obs_n += 1
                    return {
                        "content": [{"type": "text", "text": "browser ok"}],
                        "structuredContent": {
                            "target_id": "t1",
                            "tab_id": "tab1",
                            "snapshot_id": f"bs{self.obs_n:08d}",
                            "url": "http://127.0.0.1:8080/",
                            "elements": [{"ref": "e1", "role": "button", "name": "Go", "enabled": True}],
                        },
                    }
                if name in {"click", "browser_click"}:
                    # Structured refusal WITHOUT isError=True
                    return {
                        "content": [{"type": "text", "text": f"refused: {self.mode}"}],
                        "structuredContent": {
                            "status": "refused",
                            "effect": "refused",
                            "refusal": {
                                "code": self.mode,
                                "interruption_revision": 9,
                                "interruption_kind": "double_escape" if self.mode == "double_escape_abort" else "pointer_move",
                                "cooldown_remaining_ms": 0 if self.mode == "double_escape_abort" else 400,
                            },
                        },
                    }
                return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"ok": True}}

        # 1. handle_step catches structured refusal WITHOUT isError=True + Nit 1 clears stale secure_event_input_pid
        drv_step = RefusalNoIsErrorDriver("human_preempted")
        srv_step = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv_step,
            http_post=_mock_http_choice("c1"),
            keychain_reader=lambda _: None,
        )
        try:
            srv_step.handle_observe({"pid": 77, "window_id": 9, "discover_windows": False})
            self.assertEqual(srv_step._last_security_state["secure_event_input_pid"], 444)
            # Second observe has sei_enabled=True, sei_pid=None -> stale pid 444 must be cleared
            srv_step.handle_observe({"pid": 77, "window_id": 9, "discover_windows": False})
            self.assertIsNone(srv_step._last_security_state["secure_event_input_pid"])

            res = srv_step.handle_step({
                "pid": 77,
                "window_id": 9,
                "goal": "Click 7",
                "mode": "deterministic",
                "candidates": [{"id": "c1", "description": "Click 7", "tool": "click", "element_index": 1}],
            })
            sc = res["structuredContent"]
            self.assertTrue(res["isError"])
            self.assertEqual(sc["status"], "human_preempted")
            self.assertEqual(sc["delivery"], "not_sent")
            self.assertEqual(sc["retry"], "after_reobserve")
            self.assertTrue(srv_step._is_coordinate_blocked_by_interruption(77, 9))
        finally:
            srv_step.close()

        # 2. handle_browser_step handles double_escape_abort (without isError=True) -> halts session -> handle_browser_prepare refuses fail-closed
        drv_b = RefusalNoIsErrorDriver("double_escape_abort")
        srv_b = jev.JevMcpServer(
            env={"TYPESAFE_API_KEY": "test-key"},
            driver_client=drv_b,
            http_post=_mock_http_choice("b1"),
            keychain_reader=lambda _: None,
        )
        try:
            bres = srv_b.handle_browser_step({
                "goal": "Click Go",
                "target_id": "t1",
                "tab_id": "tab1",
                "mode": "deterministic",
                "candidates": [{"id": "b1", "description": "Click Go", "tool": "browser_click", "ref": "e1"}],
            })
            bsc = bres["structuredContent"]
            self.assertTrue(bres["isError"])
            self.assertEqual(bsc["status"], "double_escape_abort")
            self.assertEqual(bsc["error_code"], "double_escape_abort")
            self.assertEqual(bsc["delivery"], "not_sent")
            self.assertEqual(bsc["retry"], "unsafe")
            self.assertTrue(srv_b.accounting.halted)
            self.assertEqual(srv_b.accounting.halt_reason, "double_escape_abort")

            calls_before_prep = len(drv_b.calls)
            prep = srv_b.handle_browser_prepare({"mode": "isolated", "url": "http://127.0.0.1:8080/"})
            psc = prep["structuredContent"]
            self.assertTrue(prep["isError"])
            self.assertEqual(psc["status"], "halted")
            self.assertEqual(psc["reason"], "double_escape_abort")
            self.assertEqual(psc["error_code"], "double_escape_abort")
            self.assertEqual(psc["delivery"], "not_sent")
            self.assertEqual(psc["retry"], "unsafe")
            self.assertEqual(len(drv_b.calls), calls_before_prep)
        finally:
            srv_b.close()

        # 3. Nit 2: if set_agent_cursor_mode(mode="parked") returns isError, DriverClient falls back to off
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            log_path = root / "cursor-fail.jsonl"
            script = root / "fail-cursor-driver"
            script.write_text(
                "#!" + sys.executable + "\n"
                + textwrap.dedent(
                    f"""
                    import json, sys
                    LOG_PATH = {json.dumps(str(log_path))}
                    TOOLS = [
                        {{"name": "set_agent_cursor_mode", "inputSchema": {{"type": "object", "properties": {{"mode": {{"type": "string"}}}}}}}},
                        {{"name": "set_agent_cursor_enabled", "inputSchema": {{"type": "object", "properties": {{"enabled": {{"type": "boolean"}}}}}}}},
                    ]
                    def send(obj):
                        sys.stdout.write(json.dumps(obj) + "\\n")
                        sys.stdout.flush()
                    for line in sys.stdin:
                        line = line.strip()
                        if not line:
                            continue
                        msg = json.loads(line)
                        m, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {{}}
                        if m == "initialize":
                            send({{"jsonrpc": "2.0", "id": rid, "result": {{"protocolVersion": "2024-11-05", "capabilities": {{"tools": {{}}}}, "serverInfo": {{"name": "cua-driver", "version": "0.62.0"}}}}}})
                        elif m == "tools/list":
                            send({{"jsonrpc": "2.0", "id": rid, "result": {{"tools": TOOLS}}}})
                        elif m == "tools/call":
                            name = params.get("name")
                            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                                fh.write(json.dumps({{"name": name, "arguments": params.get("arguments")}}) + "\\n")
                            if name == "set_agent_cursor_mode":
                                send({{"jsonrpc": "2.0", "id": rid, "result": {{"isError": True, "content": [{{"type": "text", "text": "unsupported"}}], "structuredContent": {{"effect": "refused"}}}}}})
                            else:
                                send({{"jsonrpc": "2.0", "id": rid, "result": {{"content": [{{"type": "text", "text": "ok"}}], "structuredContent": {{"ok": True}}}}}})
                        elif rid is not None:
                            send({{"jsonrpc": "2.0", "id": rid, "result": {{}}}})
                    """
                )
            )
            script.chmod(0o755)
            client = jev.DriverClient(
                str(script),
                env={"PATH": os.environ.get("PATH", ""), "AGY_CUA_JEV_CURSOR_MODE": "parked"},
                session_id="s-fb",
            )
            try:
                client.call_tool("get_window_state", {"pid": 1, "window_id": 1})
                self.assertEqual(client.active_cursor_mode, "off")
            finally:
                client.close()
            calls = [json.loads(line) for line in log_path.read_text().splitlines()]
            self.assertIn({"name": "set_agent_cursor_enabled", "arguments": {"session": "s-fb", "enabled": False}}, calls)


if __name__ == "__main__":
    unittest.main()
