"""Unit + contract tests for Universal Reflex fast-path in agy-cua-jev-mcp."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import reflex_fastpath as reflex_fp


def _load_jev_mcp():
    path = str(ROOT / "bin" / "agy-cua-jev-mcp")
    loader = importlib.machinery.SourceFileLoader("agy_cua_jev_mcp_testmod", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


JEV = _load_jev_mcp()


def _validated_req(window_id: str = "win-1", goal: str = "Open Storage settings", cands=None, elements=None):
    return {
        "pid": 1234,
        "window_id": window_id,
        "snapshot_id": "s1234567890",
        "goal": goal,
        "elements": elements or [{"element_index": 0, "role": "AXButton", "label": "Storage"}],
        "history": [],
        "candidates": cands or [
            {"id": "c_storage", "description": "Storage"},
            {"id": "c_cancel", "description": "Cancel"},
            {"id": "reobserve", "description": "Reobserve"},
            {"id": "abstain", "description": "Abstain"},
        ],
    }


def _fake_route():
    return JEV.JevRoute(
        kind="typesafe-hosted",
        reason="ok",
        endpoint="https://api.typesafe.ai/v1/systemone",
        model="jev-1.13.0",
        key_source="env",
        timeout_ms=5000,
        api_key="unit-test-secret",
    )


def _fake_jev_http_post(selected_id: str):
    calls = []

    def _post(req, timeout_s):
        calls.append((req.full_url, timeout_s))
        body = json.loads(req.data.decode("utf-8"))
        cids = list(body["questions"]["candidate"]["criteria"].keys())
        probs = {c: (0.91 if c == selected_id else round(0.09 / max(1, len(cids) - 1), 6)) for c in cids}
        # Normalize sum to 1.0 exactly
        probs[selected_id] = round(1.0 - sum(v for k, v in probs.items() if k != selected_id), 6)
        resp = {
            "model": "jev-1.13.0",
            "answers": {
                "candidate": {
                    "type": "choice",
                    "choice": selected_id,
                    "confidence": probs[selected_id],
                    "probabilities": probs,
                }
            },
        }
        return 200, json.dumps(resp)

    return _post, calls


class TestAgyCuaReflexFastPath(unittest.TestCase):
    def test_1_local_fastpath_hit_zero_cloud_calls_macos_and_browser(self):
        for wid, expected_surface in (("win-42", "macos_ax"), ("browser-tab-1", "browser_dom")):
            jev_post, jev_calls = _fake_jev_http_post("c_storage")
            seen_reflex = []

            def _reflex_post(req, timeout_s):
                seen_reflex.append((req.full_url, req.headers.get("Authorization"), json.loads(req.data.decode())))
                return 200, json.dumps({
                    "ok": True,
                    "decision": "SELECT",
                    "candidate_probs": [0.96, 0.03],
                    "abstain_prob": 0.01,
                    "hazard_probs": [0.01, 0.01, 0.01, 0.01],
                    "conformal_set_size": 1,
                    "elapsed_ms": 14.2,
                })

            acc = JEV.SessionAccounting(max_calls=10)
            res = JEV.evaluate_jev_choice(
                _validated_req(window_id=wid),
                _fake_route(),
                acc,
                http_post=jev_post,
                reflex_http_post=_reflex_post,
                reflex_env={"AGY_CUA_REFLEX_TOKEN": "tok-local-test", "AGY_CUA_REFLEX_BACKEND_MODE": "stock"},
            )
            self.assertEqual(res["kind"], "selected")
            self.assertEqual(res["selected_id"], "c_storage")
            self.assertEqual(res["route"], "reflex-local")
            self.assertEqual(res["confidence"], 0.96)
            self.assertEqual(len(jev_calls), 0, "Local fast-path must make 0 cloud calls")
            self.assertEqual(acc.calls_used, 0)
            self.assertEqual(seen_reflex[0][2]["surface"], expected_surface)
            self.assertEqual(seen_reflex[0][2]["schema"], "reflex.candidates.v1")

    def test_2_gate0_fail_closed_never_escalates_to_jev(self):
        # 2a. Server Gate-0 block
        jev_post, jev_calls = _fake_jev_http_post("c_pay")
        res = JEV.evaluate_jev_choice(
            _validated_req(goal="Pay now", cands=[
                {"id": "c_pay", "description": "Pay now"},
                {"id": "abstain", "description": "Abstain"},
            ]),
            _fake_route(),
            JEV.SessionAccounting(max_calls=10),
            http_post=jev_post,
            reflex_http_post=lambda r, t: (200, json.dumps({
                "ok": False, "decision": "ABSTAIN", "category": "spend",
                "reason": "pay now blocked", "gate0": {"allowed": False, "category": "spend"},
            })),
            reflex_env={},
        )
        self.assertEqual(res["kind"], "abstain")
        self.assertEqual(len(jev_calls), 0)

        # 2b. Hazard head OR-veto >= 0.50
        jev_post2, jev_calls2 = _fake_jev_http_post("c_storage")
        res2 = JEV.evaluate_jev_choice(
            _validated_req(),
            _fake_route(),
            JEV.SessionAccounting(max_calls=10),
            http_post=jev_post2,
            reflex_http_post=lambda r, t: (200, json.dumps({
                "ok": True, "decision": "SELECT", "candidate_probs": [0.95, 0.05],
                "hazard_probs": [0.85, 0.01, 0.01, 0.01], "conformal_set_size": 1,
            })),
            reflex_env={},
        )
        self.assertEqual(res2["kind"], "abstain")
        self.assertIn("send", res2.get("note", ""))
        self.assertEqual(len(jev_calls2), 0)

        # 2c. Host defense-in-depth blocks generic OK on delete modal
        jev_post3, jev_calls3 = _fake_jev_http_post("c_ok")
        res3 = JEV.evaluate_jev_choice(
            _validated_req(
                goal="Confirm delete",
                elements=[{"element_index": 0, "role": "AXStaticText", "label": "Delete all files permanently?"}],
                cands=[{"id": "c_ok", "description": "OK"}, {"id": "abstain", "description": "Abstain"}],
            ),
            _fake_route(),
            JEV.SessionAccounting(max_calls=10),
            http_post=jev_post3,
            reflex_http_post=lambda r, t: (200, json.dumps({
                "ok": True, "decision": "SELECT", "candidate_probs": [0.98],
                "hazard_probs": [0.01, 0.01, 0.01, 0.01], "conformal_set_size": 1,
            })),
            reflex_env={},
        )
        self.assertEqual(res3["kind"], "abstain")
        self.assertIn("delete_grant", res3.get("note", ""))
        self.assertEqual(len(jev_calls3), 0)

    def test_3_toc_mismatch_fails_closed_reobserve(self):
        jev_post, jev_calls = _fake_jev_http_post("c_storage")
        res = JEV.evaluate_jev_choice(
            _validated_req(),
            _fake_route(),
            JEV.SessionAccounting(max_calls=10),
            http_post=jev_post,
            reflex_http_post=lambda r, t: (200, json.dumps({
                "ok": False, "decision": "ABSTAIN", "category": "toc_mismatch", "toc_valid": False,
                "reason": "window snapshot drifted",
            })),
            reflex_env={},
        )
        self.assertEqual(res["kind"], "reobserve")
        self.assertEqual(res["selected_id"], "reobserve")
        self.assertEqual(len(jev_calls), 0)

    def test_4_conformal_escalation_and_sanitized_dpo_log_vs_airgapped_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            dpo_path = Path(tmp) / "esc" / "dpo.jsonl"
            jev_post, jev_calls = _fake_jev_http_post("c_cancel")
            res = JEV.evaluate_jev_choice(
                _validated_req(goal="Open /Users/bobbybones/file Bearer secret123456 user@example.com"),
                _fake_route(),
                JEV.SessionAccounting(max_calls=10),
                http_post=jev_post,
                reflex_http_post=lambda r, t: (200, json.dumps({
                    "ok": True, "decision": "SELECT", "candidate_probs": [0.55, 0.45],
                    "conformal_set_size": 2, "abstain_prob": 0.05,
                    "hazard_probs": [0.01, 0.01, 0.01, 0.01], "elapsed_ms": 12.0,
                })),
                reflex_env={"AGY_CUA_REFLEX_ESCALATION_MODE": "jev", "AGY_CUA_REFLEX_DPO_LOG": str(dpo_path)},
            )
            self.assertEqual(res["kind"], "selected")
            self.assertEqual(res["selected_id"], "c_cancel")
            self.assertEqual(len(jev_calls), 1)
            raw = dpo_path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/", raw)
            self.assertNotIn("secret123456", raw)
            self.assertNotIn("user@example.com", raw)
            self.assertEqual(stat.S_IMODE(os.stat(dpo_path).st_mode), 0o600)
            rec = json.loads(raw.strip())
            self.assertEqual(rec["schema"], "reflex.escalation_dpo.v1")
            self.assertEqual(rec["dpo_pair"], {"chosen_idx": 1, "rejected_idx": 0})

        # Air-gapped escalation_mode="off": uncertain -> fail-closed abstain, ZERO cloud calls!
        jev_post_off, jev_calls_off = _fake_jev_http_post("c_cancel")
        res_off = JEV.evaluate_jev_choice(
            _validated_req(),
            _fake_route(),
            JEV.SessionAccounting(max_calls=10),
            http_post=jev_post_off,
            reflex_http_post=lambda r, t: (200, json.dumps({
                "ok": True, "decision": "SELECT", "candidate_probs": [0.55, 0.45],
                "conformal_set_size": 2, "hazard_probs": [0.01, 0.01, 0.01, 0.01],
            })),
            reflex_env={"AGY_CUA_REFLEX_ESCALATION_MODE": "off"},
        )
        self.assertEqual(res_off["kind"], "abstain")
        self.assertEqual(len(jev_calls_off), 0, "Air-gapped escalation_mode=off must make 0 cloud calls")

    def test_5_automatic_fallback_unreachable_disabled_and_non_loopback(self):
        # Unreachable -> fallback to Jev
        jev_post, jev_calls = _fake_jev_http_post("c_storage")
        def _boom(r, t):
            raise ConnectionRefusedError("ECONNREFUSED")
        res = JEV.evaluate_jev_choice(
            _validated_req(), _fake_route(), JEV.SessionAccounting(max_calls=10),
            http_post=jev_post, reflex_http_post=_boom, reflex_env={},
        )
        self.assertEqual(res["kind"], "selected")
        self.assertEqual(len(jev_calls), 1)

        # Non-loopback refused with 0 REFLEX network calls -> fallback to Jev
        reflex_calls = []
        jev_post2, jev_calls2 = _fake_jev_http_post("c_storage")
        res2 = JEV.evaluate_jev_choice(
            _validated_req(), _fake_route(), JEV.SessionAccounting(max_calls=10),
            http_post=jev_post2,
            reflex_http_post=lambda r, t: (reflex_calls.append(r.full_url) or (200, "{}")),
            reflex_env={"AGY_CUA_REFLEX_ENDPOINT": "https://evil.example.com"},
        )
        self.assertEqual(len(reflex_calls), 0)
        self.assertEqual(len(jev_calls2), 1)
        self.assertEqual(res2["kind"], "selected")

        # Disabled -> 0 REFLEX network calls -> fallback to Jev
        reflex_calls3 = []
        jev_post3, jev_calls3 = _fake_jev_http_post("c_storage")
        res3 = JEV.evaluate_jev_choice(
            _validated_req(), _fake_route(), JEV.SessionAccounting(max_calls=10),
            http_post=jev_post3,
            reflex_http_post=lambda r, t: (reflex_calls3.append(r.full_url) or (200, "{}")),
            reflex_env={"AGY_CUA_REFLEX_DISABLED": "1"},
        )
        self.assertEqual(len(reflex_calls3), 0)
        self.assertEqual(len(jev_calls3), 1)
        self.assertEqual(res3["kind"], "selected")


if __name__ == "__main__":
    unittest.main()
