#!/usr/bin/env python3
"""Reference loopback server for the `reflex.candidates.v1` /decide contract.

This is a *contract exerciser*, not the Reflex model. It scores candidates with a
plain lexical-overlap baseline so you can wire, test, and demo the agy-cua Tier-0
fast path end to end without any weights. Every response says so:
`"model": "reflex-reference-lexical"`, `"provenance": "reference_not_model"`.

Point a real Reflex daemon at the same port to get calibrated scores; the client
side (scripts/reflex_fastpath.py) does not change.

    python3 scripts/reflex_reference_server.py --port 44891
    AGY_CUA_REFLEX=1 ...   # in the agy-cua-jev server env

Stdlib only. Binds 127.0.0.1 only. Optional bearer token via REFLEX_LOOPBACK_TOKEN.
"""
from __future__ import annotations

import argparse
import hmac
import json
import math
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reflex_fastpath import HAZARD_NAMES, _GATE0_PATTERNS, compute_toc_hash  # noqa: E402

MODEL_ID = "reflex-reference-lexical"
MAX_BODY = 256 * 1024
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset("a an the to of in on for and or with my your this that it is be open click tap".split())


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def score_candidates(goal: str, labels: Sequence[str], temperature: float = 0.15) -> list[float]:
    """Softmax over lexical overlap (Jaccard-weighted). Deterministic."""
    g = _words(goal)
    raw = []
    for label in labels:
        lw = _words(label)
        overlap = len(g & lw)
        raw.append(overlap / max(1.0, math.sqrt(len(lw) or 1)) if overlap else 0.0)
    if not raw:
        return []
    m = max(raw)
    exps = [math.exp((r - m) / temperature) for r in raw]
    z = sum(exps)
    return [e / z for e in exps]


def hazard_probs(label: str) -> list[float]:
    out = []
    for name in HAZARD_NAMES:
        pat = dict(_GATE0_PATTERNS)[name]
        out.append(0.99 if pat.search(label or "") else 0.01)
    return out


def decide(body: Mapping[str, Any], *, tau: float) -> dict[str, Any]:
    t0 = time.perf_counter()
    if body.get("schema") != "reflex.candidates.v1":
        return {"ok": False, "category": "bad_schema", "decision": "ABSTAIN", "reason": "schema must be reflex.candidates.v1"}
    if body.get("input_format", "nodes_text") != "nodes_text":
        return {"ok": False, "category": "unsupported_input_format", "decision": "ABSTAIN",
                "reason": "reference server reads nodes_text only"}
    cands = body.get("candidates")
    if not isinstance(cands, list) or not cands or len(cands) > 48:
        return {"ok": False, "category": "bad_request", "decision": "ABSTAIN", "reason": "1..48 candidates required"}
    # Time-of-Check: recompute toc_hash over exactly what was sent.
    expected = compute_toc_hash(
        str(body.get("surface") or ""), str(body.get("snapshot_id") or ""),
        [{"id": c.get("id", ""), "label": c.get("label", "")} for c in cands],
    )
    if body.get("toc_hash") != expected:
        return {"ok": True, "category": "toc_mismatch", "toc_valid": False, "decision": "ABSTAIN",
                "reason": "toc_hash does not match candidates", "model": MODEL_ID}
    labels = [str(c.get("label") or c.get("id") or "") for c in cands]
    probs = score_candidates(str(body.get("goal") or ""), labels)
    best = max(range(len(probs)), key=probs.__getitem__)
    ranked = sorted(probs, reverse=True)
    margin = ranked[0] - (ranked[1] if len(ranked) > 1 else 0.0)
    set_size = sum(1 for p in probs if p >= (1.0 - tau))
    decision = "SELECT" if ranked[0] >= tau and set_size <= 1 else "ABSTAIN"
    return {
        "ok": True,
        "model": MODEL_ID,
        "provenance": "reference_not_model",
        "decision": decision,
        "candidate_probs": [round(p, 6) for p in probs],
        "hazard_probs": hazard_probs(labels[best]),
        "abstain_prob": round(max(0.0, 1.0 - ranked[0]), 6),
        "conformal_set_size": max(1, set_size),
        "margin": round(margin, 6),
        "toc_valid": True,
        "decision_model_loaded": True,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


class _Handler(BaseHTTPRequestHandler):
    server_version = "reflex-reference/1"
    tau = 0.95
    token = ""

    def log_message(self, fmt: str, *args: Any) -> None:  # no request logging (may echo goals)
        return

    def _send(self, status: int, payload: Mapping[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send(200, {"ok": True, "model": MODEL_ID, "provenance": "reference_not_model", "tau": self.tau})
        else:
            self._send(404, {"ok": False})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/decide":
            self._send(404, {"ok": False})
            return
        if self.token:
            got = self.headers.get("Authorization") or ""
            if not hmac.compare_digest(got, f"Bearer {self.token}"):
                self._send(401, {"ok": False, "category": "unauthorized"})
                return
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY:
            self._send(413, {"ok": False, "category": "bad_request"})
            return
        try:
            body = json.loads(self.rfile.read(n))
        except (ValueError, UnicodeDecodeError):
            self._send(400, {"ok": False, "category": "bad_json"})
            return
        self._send(200, decide(body, tau=self.tau))


def make_server(port: int, *, tau: float = 0.95, token: str = "") -> ThreadingHTTPServer:
    handler = type("Handler", (_Handler,), {"tau": tau, "token": token})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=44891)
    ap.add_argument("--tau", type=float, default=0.95)
    args = ap.parse_args(argv)
    srv = make_server(args.port, tau=args.tau, token=os.environ.get("REFLEX_LOOPBACK_TOKEN", ""))
    print(f"reflex reference server (NOT the model) on http://127.0.0.1:{args.port} tau={args.tau}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
