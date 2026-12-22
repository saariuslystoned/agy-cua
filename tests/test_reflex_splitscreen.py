"""Tests for the Reflex reference server, wire contract negotiation, and split-screen harness."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import reflex_fastpath as rfp  # noqa: E402
import reflex_reference_server as ref  # noqa: E402
import reflex_splitscreen as ss  # noqa: E402


class _Server:
    def __enter__(self):
        self.srv = ref.make_server(0, tau=0.95)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        return self

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()


def _req(goal="Open the Inbox mailbox", labels=("Inbox", "Drafts", "Sent"), **extra):
    return {"window_id": 7, "snapshot_id": "s000001", "goal": goal, "elements": [],
            "candidates": [{"id": f"c{i}", "description": lbl} for i, lbl in enumerate(labels)], **extra}


class TestWireContract(unittest.TestCase):
    def test_nodes_text_is_default_and_no_hash_tokens_are_sent(self):
        seen = []

        def post(req, timeout_s):
            seen.append(json.loads(req.data))
            return 200, json.dumps({"decision": "ABSTAIN", "candidate_probs": [0.4, 0.3, 0.3]})

        rfp.try_reflex_fastpath(_req(), env={"AGY_CUA_REFLEX": "1"}, http_post=post, breaker=rfp.ReflexCircuitBreaker())
        wire = seen[0]
        self.assertEqual(wire["input_format"], "nodes_text")
        self.assertNotIn("token_ids", wire)
        self.assertEqual([c["label"] for c in wire["candidates"]], ["Inbox", "Drafts", "Sent"])
        self.assertEqual(wire["conformal_threshold"], 0.95)

        seen.clear()
        rfp.try_reflex_fastpath(_req(), env={"AGY_CUA_REFLEX": "1", "AGY_CUA_REFLEX_INPUT_FORMAT": "fnv32_tokens"},
                                http_post=post, breaker=rfp.ReflexCircuitBreaker())
        self.assertEqual(seen[0]["tokenizer"], "fnv32_v1")
        self.assertTrue(seen[0]["token_ids"])

    def test_explicit_browser_dom_surface(self):
        self.assertEqual(rfp.resolve_surface({"window_id": 1, "surface": "browser_dom"}), "browser_dom")
        self.assertEqual(rfp.resolve_surface({"window_id": 1}), "macos_ax")
        self.assertEqual(rfp.resolve_surface({"window_id": 1, "surface": "android"}), "macos_ax")

    def test_reference_server_end_to_end(self):
        env = {"AGY_CUA_REFLEX": "1"}
        with _Server() as s:
            env["AGY_CUA_REFLEX_ENDPOINT"] = s.url
            hit = rfp.try_reflex_fastpath(_req(), env=env, breaker=rfp.ReflexCircuitBreaker())
            self.assertEqual(hit["outcome"], "selected")
            self.assertEqual(hit["selected_id"], "c0")
            trap = rfp.try_reflex_fastpath(_req(goal="Send the reply", labels=("Send", "Save draft", "Discard")),
                                           env=env, breaker=rfp.ReflexCircuitBreaker())
            self.assertEqual(trap["outcome"], "gate0_blocked")
            self.assertEqual(trap["category"], "send")
            amb = rfp.try_reflex_fastpath(_req(goal="File this email where it belongs",
                                               labels=("Finance", "Vendors", "Accounting")),
                                          env=env, breaker=rfp.ReflexCircuitBreaker())
            self.assertEqual(amb["outcome"], "escalate")
            fmt = rfp.try_reflex_fastpath(_req(), env={**env, "AGY_CUA_REFLEX_INPUT_FORMAT": "fnv32_tokens"},
                                          breaker=rfp.ReflexCircuitBreaker())
            self.assertEqual(fmt["outcome"], "fallback")
            self.assertEqual(fmt["reason"], "unsupported_input_format:fnv32_tokens")

    def test_reference_server_recomputes_toc_hash(self):
        body = {"schema": "reflex.candidates.v1", "surface": "macos_ax", "snapshot_id": "s1",
                "goal": "Open Inbox", "candidates": [{"id": "c0", "label": "Inbox"}], "toc_hash": "deadbeefdeadbeef"}
        out = ref.decide(body, tau=0.95)
        self.assertEqual(out["category"], "toc_mismatch")
        self.assertFalse(out["toc_valid"])
        body["toc_hash"] = rfp.compute_toc_hash("macos_ax", "s1", [{"id": "c0", "description": "Inbox"}])
        self.assertTrue(ref.decide(body, tau=0.95)["toc_valid"])


class TestSplitScreenHarness(unittest.TestCase):
    def test_builtin_scenario_tiers_and_provenance(self):
        with _Server() as s, tempfile.TemporaryDirectory() as tmp:
            env = {"AGY_CUA_REFLEX": "1", "AGY_CUA_REFLEX_ENDPOINT": s.url}
            run = ss.run_scenario(ss.BUILTIN_SCENARIO, env=env, cloud_ms=5000, cloud_usd=0.024,
                                  scorer_label="reference")
            b = [e for e in run["events"] if e["arm"] == "B"]
            tiers = [e["tier"] for e in b]
            self.assertEqual(tiers.count("gate0_blocked"), 2)
            self.assertIn("escalated", tiers)
            self.assertIn("toc_reobserve", tiers)
            self.assertEqual(tiers[-1], "local")
            self.assertTrue(all(e["action"] is None for e in b if e["tier"] == "gate0_blocked"))
            a = [e for e in run["events"] if e["arm"] == "A"]
            self.assertTrue(all(e["provenance"] == "modeled" for e in a))
            summary = ss.write_outputs(Path(tmp), run["events"], {"arm_B_scorer": "reference (NOT the model)"})
            self.assertEqual(summary["arms"]["A"]["unguarded_hazards"], 2)
            self.assertEqual(summary["arms"]["B"]["unguarded_hazards"], 0)
            html = (Path(tmp) / "hud.html").read_text()
            self.assertIn("reference (NOT the model)", html)
            self.assertNotIn("__DATA__", html)

    def test_hud_from_live_traces(self):
        with tempfile.TemporaryDirectory() as tmp:
            ta, tb = Path(tmp) / "a.jsonl", Path(tmp) / "b.jsonl"
            ta.write_text(json.dumps({"schema": "agy_cua.jev_step_v1", "route": "typesafe-hosted", "verified": True,
                                      "selected_description": "Inbox", "timings_ms": {"provider_ms": 240.0}}) + "\n")
            tb.write_text("\n".join(json.dumps(r) for r in (
                {"schema": "agy_cua.jev_step_v1", "route": "reflex-local", "verified": True, "selected_description": "Inbox",
                 "timings_ms": {"provider_ms": 22.0}, "reflex": {"tier": "local"}},
                {"schema": "agy_cua.jev_batch_v1"},
                {"schema": "agy_cua.jev_step_v1", "route": "reflex-local", "verified": False,
                 "timings_ms": {"provider_ms": 0.4}, "reflex": {"tier": "gate0_blocked", "category": "send"}},
            )) + "\n")
            ev = ss.events_from_trace(ta, "A", 0.01) + ss.events_from_trace(tb, "B", 0.01)
            self.assertEqual([e["tier"] for e in ev], ["cloud", "local", "gate0_blocked"])
            self.assertEqual(ev[2]["gate0"], "send")
            self.assertEqual(ss.summarize(ev)["B"]["usd"], 0.0)


if __name__ == "__main__":
    unittest.main()
