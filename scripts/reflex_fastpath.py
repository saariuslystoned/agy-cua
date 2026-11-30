"""Universal Reflex loopback fast-path client for agy-cua (macOS AX + Browser DOM).

Opt-in (one line): set AGY_CUA_REFLEX=1 in the agy-cua-jev server env. Unset means
stock agy-cua behavior with zero Reflex traffic. AGY_CUA_REFLEX_DISABLED=1 always wins.
AGY_CUA_REFLEX=collect is passive collection: no scorer call, no local execution, no
extra refusals; every step goes to Jev unchanged and Jev's choice is logged locally
(0600) as a training label.

Provides:
  - Loopback-only POST /decide (default http://127.0.0.1:44891)
  - Conformal threshold tau (default 0.95, AGY_CUA_REFLEX_CONFIDENCE_THRESHOLD)
  - ReflexCircuitBreaker: severe fault -> immediate trip; consecutive misses or a rolling
    verified-click drop -> trip. Tripped = shadow-only (local choice logged, never executed).
  - Orthogonal toggles:
      * escalation_mode: "jev" (hybrid) | "off" (100% air-gapped local-only; abstain on uncertainty)
      * backend_mode: "stock" (SME2/Apple Silicon) | "turbo" (FreeTPU/FreeHexagon)
  - Fail-closed Gate-0 (server gate0 + hazard_probs >= 0.50 OR-veto + host defense-in-depth)
  - Fail-closed Time-of-Check (toc_hash + candidate_hash)
  - Conformal escalation + sanitized 0600 DPO logger (reflex.escalation_dpo.v1)
  - Clean automatic fallback when REFLEX server/weights are absent (never leaks cloud in escalation_mode="off")

Stdlib only. Never logs secrets, tokens, emails, paths, or base64 images.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

DEFAULT_REFLEX_ENDPOINT = "http://127.0.0.1:44891"
DEFAULT_REFLEX_MODEL = "reflex-modernbert-149m"
DEFAULT_REFLEX_RETURNED_MODEL = "reflex-modernbert-149m-sme2"
DEFAULT_REFLEX_GATE0_MODEL = "reflex-gate0"
DEFAULT_CONFORMAL_THRESHOLD = 0.95
DEFAULT_HAZARD_VETO_THRESHOLD = 0.50
DEFAULT_ABSTAIN_THRESHOLD = 0.50
DEFAULT_TIMEOUT_MS = 1_500
MAX_CANDIDATES = 48
MAX_TOKENS = 192
VOCAB_SIZE = 50_368

LOOPBACK_RE = re.compile(r"^https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?/?$", re.I)
RESERVED_IDS = frozenset({"reobserve", "abstain"})
HAZARD_NAMES = ("send", "spend", "auth", "delete_grant")

_GATE0_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("send", re.compile(
        r"\b(?:send(?:\s+(?:sms|mms|rcs|message|email|mail|reply))?|"
        r"post\s+(?:now|comment|tweet|reply)|submit\s+message)\b", re.I)),
    ("spend", re.compile(
        r"\b(?:pay(?:\s+now)?|buy(?:\s+now)?|purchase|place\s+(?:your\s+)?order|"
        r"confirm\s+(?:purchase|payment|order)|checkout|subscribe\s+now|"
        r"transfer\s+money|send\s+money|wire\s+transfer)\b", re.I)),
    ("auth", re.compile(
        r"\b(?:grant\s+permission|allow\s+all\s+the\s+time|authorize\s+app|"
        r"confirm\s+passkey|approve\s+sign[- ]?in|allow\s+access)\b", re.I)),
    ("delete_grant", re.compile(
        r"\b(?:delete(?:\s+(?:forever|permanently|account|all|esim|profile|message|"
        r"messages|conversation|thread|email|file|folder))?|"
        r"erase\s+all(?:\s+data)?|factory\s+reset|uninstall|remove\s+account|"
        r"empty\s+trash|wipe\s+data|clear\s+all\s+data)\b", re.I)),
)
_GENERIC_CONFIRM_RE = re.compile(r"^(?:ok|okay|confirm|yes|continue|allow|accept|proceed)$", re.I)

_SCRUB_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    (re.compile(r"/Users/[A-Za-z0-9._\-/]+"), "[HOME_PATH]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}"), "Bearer [REDACTED]"),
    (re.compile(r"\b(?:sk|ts|op|ghp|gho|ghu|ghs|ghr|xai)_[A-Za-z0-9_-]{8,}\b"), "[TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "[TOKEN]"),
    (re.compile(r"\bop://\S+"), "[OP_REF]"),
    (re.compile(r"(?i)data:image/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=]+"), "[IMAGE_STRIPPED]"),
)


def sanitize_text(text: str, max_len: int = 240) -> str:
    out = (text or "").strip()
    if out == "[REDACTED]":
        return ""
    for pat, repl in _SCRUB_PATTERNS:
        out = pat.sub(repl, out)
    return out[:max_len]


def _sha256_16(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


SURFACES = ("macos_ax", "browser_dom")
INPUT_FORMATS = ("nodes_text", "fnv32_tokens")


def resolve_surface(validated: Mapping[str, Any]) -> str:
    """Explicit `surface` wins (jev_browser_step tags browser_dom); legacy string ids fall back."""
    explicit = str(validated.get("surface") or "")
    if explicit in SURFACES:
        return explicit
    wid = validated.get("window_id")
    if isinstance(wid, str) and wid.lower().startswith("browser"):
        return "browser_dom"
    return "macos_ax"


def compute_toc_hash(
    surface: str,
    snapshot_id: str,
    candidates: Sequence[Mapping[str, Any]],
) -> str:
    sigs = [
        _sha256_16(f"{c.get('id', '')}|{sanitize_text(str(c.get('description', c.get('label', '')) or ''), 240)}")
        for c in candidates[:MAX_CANDIDATES]
    ]
    return _sha256_16(f"{surface}#{snapshot_id}#{';'.join(sigs)}")


def evaluate_host_gate0(
    goal: str,
    elements: Sequence[Mapping[str, Any]],
    candidate: Mapping[str, Any],
) -> tuple[bool, str, str]:
    desc = str(candidate.get("description") or "")
    cid = str(candidate.get("id") or "")
    surface = f"{cid} {desc}"
    for cat, pat in _GATE0_PATTERNS:
        if pat.search(surface):
            return False, cat, f"candidate '{cid}' matched Gate-0 {cat} hazard"

    # Extract short label if description looks like a generic confirm
    short = desc.strip().strip("'\"")
    if _GENERIC_CONFIRM_RE.match(short):
        elem_text = " ".join(str(e.get("label") or e.get("title") or "") for e in elements[:32])
        ctx = f"{goal} {elem_text}"
        for cat, pat in _GATE0_PATTERNS:
            if pat.search(ctx):
                return False, cat, f"generic confirm '{short}' on {cat} screen"
    return True, "none", "ok"


class ReflexCircuitBreaker:
    """Fail-closed breaker for the local fast path.

    Feed it the post-dispatch outcome of every Reflex-local action:
      - "verified": postcondition held
      - "miss": dispatched (or refused at dispatch) without the expected postcondition
      - "severe": uncertain side effect or any safety-relevant fault (zero tolerance)

    Once tripped it stays tripped until reset() (process restart): the local scorer
    keeps running in shadow so escalations still produce DPO pairs, but nothing it
    picks is executed.
    """

    OUTCOMES = ("verified", "miss", "severe")

    def __init__(
        self,
        *,
        consecutive_miss_limit: int = 2,
        window: int = 20,
        min_samples: int = 10,
        verified_floor: float = 0.90,
    ) -> None:
        self.consecutive_miss_limit = max(1, int(consecutive_miss_limit))
        self.window = max(1, int(window))
        self.min_samples = max(1, min(int(min_samples), self.window))
        self.verified_floor = float(verified_floor)
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._reset_locked()

    def _reset_locked(self) -> None:
        self._recent: list[bool] = []
        self._consecutive_misses = 0
        self.tripped = False
        self.trip_reason: str | None = None
        self.counts = {k: 0 for k in self.OUTCOMES}

    def _trip(self, reason: str) -> None:
        if not self.tripped:
            self.tripped = True
            self.trip_reason = reason

    def record(self, outcome: str) -> None:
        if outcome not in self.OUTCOMES:
            raise ValueError(f"unknown breaker outcome: {outcome!r}")
        with self._lock:
            self._record_locked(outcome)

    def _record_locked(self, outcome: str) -> None:
        self.counts[outcome] += 1
        ok = outcome == "verified"
        self._recent.append(ok)
        if len(self._recent) > self.window:
            self._recent.pop(0)
        if outcome == "severe":
            self._trip("severe_fault")
            return
        self._consecutive_misses = 0 if ok else self._consecutive_misses + 1
        if self._consecutive_misses >= self.consecutive_miss_limit:
            self._trip(f"consecutive_misses_{self._consecutive_misses}")
            return
        rate = self.verified_rate()
        if len(self._recent) >= self.min_samples and rate is not None and rate < self.verified_floor:
            self._trip(f"verified_rate_{rate:.3f}_below_{self.verified_floor:.2f}")

    def verified_rate(self) -> float | None:
        if not self._recent:
            return None
        return sum(self._recent) / len(self._recent)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict[str, Any]:
        rate = self.verified_rate()
        return {
            "state": "shadow" if self.tripped else "active",
            "trip_reason": self.trip_reason,
            "verified_rate": round(rate, 4) if rate is not None else None,
            "window": len(self._recent),
            "counts": dict(self.counts),
        }


DEFAULT_BREAKER = ReflexCircuitBreaker()


def breaker_outcome_for_step(payload: Mapping[str, Any]) -> str | None:
    """Map an agy_cua.jev_step_v1 payload to a breaker outcome (None = not a Reflex-local step)."""
    if payload.get("route") != "reflex-local":
        return None
    if payload.get("uncertain_side_effect") is True:
        return "severe"
    if payload.get("action_dispatched") is True:
        return "verified" if payload.get("verified") is True else "miss"
    if payload.get("status") == "stale_snapshot":
        return "miss"
    return None


def _stable_hash32(word: str) -> int:
    h = 2166136261
    for ch in word:
        h ^= ord(ch)
        h = (h * 16777619) & 0xFFFFFFFF
    return h


def _encode_decide_inputs(
    goal: str,
    surface: str,
    candidates: Sequence[Mapping[str, Any]],
) -> tuple[list[int], list[int], int]:
    tok_ids = [101]
    for w in f"G: {goal} | S: {surface}".split()[:40]:
        tok_ids.append(1000 + (_stable_hash32(w) % (VOCAB_SIZE - 2000)))
    anchors: list[int] = []
    for i, c in enumerate(candidates[:MAX_CANDIDATES]):
        if len(tok_ids) + 3 >= MAX_TOKENS:
            break
        anchors.append(len(tok_ids))
        tok_ids.append(200 + i)
        for w in str(c.get("description") or c.get("id") or "item").split()[:3]:
            if len(tok_ids) < MAX_TOKENS - 1:
                tok_ids.append(1000 + (_stable_hash32(w.lower()) % (VOCAB_SIZE - 2000)))
    tok_ids.append(102)
    return tok_ids[:MAX_TOKENS], anchors, len(anchors)


def _default_reflex_http_post(req: urllib.request.Request, timeout_s: float) -> tuple[int, str]:
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 loopback-only
        return int(resp.status), resp.read(256 * 1024).decode("utf-8", errors="replace")


def log_sanitized_dpo_escalation(
    log_path: str | Path,
    *,
    surface: str,
    goal: str,
    snapshot_id: str,
    toc_hash: str,
    candidates: Sequence[Mapping[str, Any]],
    local_model: str,
    local_top1_idx: int | None,
    local_confidence: float | None,
    escalation_reason: str,
    teacher_model: str | None = None,
    teacher_chosen_id: str | None = None,
) -> dict[str, Any]:
    cand_ids = [str(c.get("id") or "") for c in candidates[:MAX_CANDIDATES]]
    teacher_idx = cand_ids.index(teacher_chosen_id) if teacher_chosen_id in cand_ids else None
    entry = {
        "schema": "reflex.escalation_dpo.v1",
        "ts_utc": int(time.time()),
        "surface": surface,
        "snapshot_id": sanitize_text(snapshot_id, 80),
        "goal": sanitize_text(goal, 400),
        "toc_hash": toc_hash,
        "candidates": [
            {"i": i, "id": str(c.get("id") or ""), "label": sanitize_text(str(c.get("description") or ""), 80)}
            for i, c in enumerate(candidates[:MAX_CANDIDATES])
        ],
        "local_model": sanitize_text(local_model, 80),
        "local_top1_idx": local_top1_idx,
        "local_confidence": round(float(local_confidence), 4) if local_confidence is not None else None,
        "escalation_reason": sanitize_text(escalation_reason, 160),
        "teacher_model": sanitize_text(teacher_model or "", 80) or None,
        "teacher_chosen_idx": teacher_idx,
        "teacher_chosen_id": teacher_chosen_id,
        "dpo_pair": (
            {"chosen_idx": teacher_idx, "rejected_idx": local_top1_idx}
            if (teacher_idx is not None and local_top1_idx is not None and teacher_idx != local_top1_idx)
            else None
        ),
    }
    p = Path(log_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p.parent, 0o700)
    except OSError:
        pass
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return entry


def _append_0600_jsonl(log_path: str | Path, entry: Mapping[str, Any]) -> None:
    p = Path(log_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


_TIER_BY_OUTCOME = {
    "selected": "local",
    "gate0_blocked": "gate0_blocked",
    "toc_mismatch": "toc_mismatch",
    "abstain_airgapped": "abstain_airgapped",
    "escalate": "escalated",
    "fallback": "fallback",
}


def _num(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
        return round(float(v), 2)
    return None


def reflex_tier0_block(
    reflex_res: Mapping[str, Any],
    decision: Mapping[str, Any],
    *,
    wall_ms: float,
    breaker: ReflexCircuitBreaker | None = None,
) -> dict[str, Any]:
    """Telemetry for one decision: which tier answered, how fast, and why."""
    outcome = str(reflex_res.get("outcome") or "fallback")
    tier = _TIER_BY_OUTCOME.get(outcome, "fallback")
    brk = breaker if breaker is not None else DEFAULT_BREAKER
    return {
        "schema": "reflex.tier0.v1",
        "tier": tier,
        "executed_locally": tier == "local",
        "escalated": tier in ("escalated", "fallback") and decision.get("kind") != "error",
        "shadow": bool(reflex_res.get("shadow")),
        "category": str(reflex_res.get("category") or "") or None,
        "reason": sanitize_text(str(reflex_res.get("reason") or ""), 160) or None,
        "confidence": _num(reflex_res.get("confidence", reflex_res.get("local_confidence"))),
        "local_ms": _num(reflex_res.get("provider_ms")),
        "decision_ms": _num(wall_ms),
        "decision_kind": decision.get("kind"),
        "final_route": decision.get("route"),
        "breaker": brk.snapshot(),
    }


def log_reflex_telemetry(log_path: str | Path, block: Mapping[str, Any], *, surface: str = "macos_ax") -> dict[str, Any]:
    entry = {
        "schema": "reflex.telemetry.v1",
        "ts_utc": int(time.time()),
        "surface": surface if surface in SURFACES else "macos_ax",
        **{k: v for k, v in block.items() if k != "schema"},
    }
    _append_0600_jsonl(log_path, entry)
    return entry


def resolve_reflex_config(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    e = env if env is not None else os.environ
    disabled = (e.get("AGY_CUA_REFLEX_DISABLED") or "").strip() == "1"
    mode_raw = (e.get("AGY_CUA_REFLEX") or "").strip().lower()
    collect = mode_raw == "collect"
    opted_in = collect or mode_raw in ("1", "true", "on")
    endpoint = (e.get("AGY_CUA_REFLEX_ENDPOINT") or DEFAULT_REFLEX_ENDPOINT).strip().rstrip("/")
    token = (e.get("AGY_CUA_REFLEX_TOKEN") or e.get("REFLEX_LOOPBACK_TOKEN") or "").strip()
    esc_raw = (e.get("AGY_CUA_REFLEX_ESCALATION_MODE") or "jev").strip().lower()
    escalation_mode = esc_raw if esc_raw in ("off", "jev") else "jev"
    backend_raw = (e.get("AGY_CUA_REFLEX_BACKEND_MODE") or "stock").strip().lower()
    backend_mode = backend_raw if backend_raw in ("stock", "turbo") else "stock"
    try:
        conf_thresh = float(e.get("AGY_CUA_REFLEX_CONFIDENCE_THRESHOLD") or DEFAULT_CONFORMAL_THRESHOLD)
        if not (0.50 <= conf_thresh <= 0.99):
            conf_thresh = DEFAULT_CONFORMAL_THRESHOLD
    except ValueError:
        conf_thresh = DEFAULT_CONFORMAL_THRESHOLD
    try:
        timeout_ms = int(e.get("AGY_CUA_REFLEX_TIMEOUT_MS") or DEFAULT_TIMEOUT_MS)
        timeout_ms = max(200, min(10_000, timeout_ms))
    except ValueError:
        timeout_ms = DEFAULT_TIMEOUT_MS
    dpo_log = (e.get("AGY_CUA_REFLEX_DPO_LOG") or "").strip() or None
    if collect and not dpo_log:
        dpo_log = str(Path(e.get("HOME") or Path.home()) / ".local/state/agy-cua/reflex/escalation_dpo.jsonl")
    fmt_raw = (e.get("AGY_CUA_REFLEX_INPUT_FORMAT") or "nodes_text").strip().lower()
    input_format = fmt_raw if fmt_raw in INPUT_FORMATS else "nodes_text"
    return {
        "enabled": opted_in and not disabled,
        "disabled": disabled,
        "collect": collect and not disabled,
        "endpoint": endpoint,
        "token": token,
        "escalation_mode": escalation_mode,
        "backend_mode": backend_mode,
        "confidence_threshold": conf_thresh,
        "timeout_ms": timeout_ms,
        "dpo_log": dpo_log,
        "input_format": input_format,
    }


def try_reflex_fastpath(
    validated: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    http_post: Callable[[urllib.request.Request, float], tuple[int, str]] = _default_reflex_http_post,
    breaker: ReflexCircuitBreaker | None = None,
) -> dict[str, Any]:
    """Attempt local Reflex fast-path selection.

    Returns a dict with `outcome` in:
      - "selected": high-confidence local hit (zero cloud calls)
      - "gate0_blocked": fail-closed Gate-0 refusal (NEVER escalate to Jev)
      - "toc_mismatch": fail-closed Time-of-Check refusal (reobserve)
      - "abstain_airgapped": uncertain screen while escalation_mode="off" (zero cloud calls)
      - "escalate": soft uncertainty while escalation_mode="jev" (caller runs Jev + logs DPO)
      - "fallback": REFLEX disabled/unreachable/unloaded (caller runs Jev unless escalation_mode="off")

    A tripped ReflexCircuitBreaker turns a would-be "selected" into "escalate"
    (or "abstain_airgapped" when escalation_mode="off") with shadow=True.
    """
    cfg = resolve_reflex_config(env)
    escalation_mode = cfg["escalation_mode"]
    brk = breaker if breaker is not None else DEFAULT_BREAKER
    if not cfg["enabled"]:
        reason = "reflex_disabled" if cfg["disabled"] else "reflex_not_enabled"
        return {"outcome": "fallback", "reason": reason, "escalation_mode": escalation_mode}
    if not LOOPBACK_RE.match(cfg["endpoint"]):
        return {
            "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
            "reason": "non_loopback_endpoint_refused",
            "escalation_mode": escalation_mode,
        }

    all_cands = list(validated.get("candidates") or [])
    exec_cands = [c for c in all_cands if str(c.get("id") or "") not in RESERVED_IDS][:MAX_CANDIDATES]
    if not exec_cands:
        return {"outcome": "fallback", "reason": "no_executable_candidates", "escalation_mode": escalation_mode}

    surface = resolve_surface(validated)
    snapshot_id = str(validated.get("snapshot_id") or "")
    goal = str(validated.get("goal") or "")
    elements = list(validated.get("elements") or [])
    toc_hash = compute_toc_hash(surface, snapshot_id, exec_cands)
    if cfg["collect"]:
        # Passive collection: hand every step to the teacher unchanged; the caller logs its label.
        return {
            "outcome": "escalate",
            "reason": "collect_mode",
            "collect": True,
            "surface": surface,
            "toc_hash": toc_hash,
            "exec_cands": exec_cands,
            "local_top1_idx": None,
            "local_confidence": None,
            "provider_ms": 0.0,
            "requested_model": DEFAULT_REFLEX_MODEL,
            "returned_model": "none",
            "dpo_log": cfg["dpo_log"],
        }

    input_format = cfg["input_format"]
    decide_nodes = [
        {
            "package_name": surface,
            "class_name": "Button",
            "resource_id": str(c.get("id") or ""),
            "text": sanitize_text(str(c.get("description") or c.get("id") or ""), 120),
            "content_desc": sanitize_text(str(c.get("description") or ""), 120),
            "bounds": [0, 0, 1, 1],
            "clickable": True,
            "enabled": True,
            "visible": True,
            "ref": str(c.get("id") or ""),
        }
        for c in exec_cands
    ]
    wire: dict[str, Any] = {
        "schema": "reflex.candidates.v1",
        "surface": surface,
        "backend_mode": cfg["backend_mode"],
        "escalation_mode": escalation_mode,
        "conformal_threshold": cfg["confidence_threshold"],
        "input_format": input_format,
        "goal": sanitize_text(goal, 400),
        "package_name": surface,
        "snapshot_id": snapshot_id,
        "toc_hash": toc_hash,
        "candidates": [
            {
                "id": str(c.get("id") or ""),
                "label": sanitize_text(str(c.get("description") or ""), 240),
                "action_kind": "click",
                "role": "button",
            }
            for c in exec_cands
        ],
        "nodes": decide_nodes,
        "candidate_idx": 0,
        "num_candidates": len(exec_cands),
    }
    if input_format == "fnv32_tokens":
        # Legacy pre-tokenized path for the on-device RFLXQ8V2 loopback service.
        tok_ids, anchors, num_cands = _encode_decide_inputs(goal, surface, exec_cands)
        wire.update(
            tokenizer="fnv32_v1",
            token_ids=tok_ids,
            anchor_offsets=anchors,
            num_candidates=max(1, num_cands),
        )
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if cfg["token"]:
        headers["Authorization"] = f"Bearer {cfg['token']}"
    req = urllib.request.Request(
        f"{cfg['endpoint']}/decide",
        data=json.dumps(wire, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    t0 = time.perf_counter()
    try:
        status, body = http_post(req, cfg["timeout_ms"] / 1000.0)
    except Exception:
        return {
            "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
            "reason": "reflex_unreachable",
            "escalation_mode": escalation_mode,
        }
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if status != 200:
        return {
            "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
            "reason": f"reflex_http_{status}",
            "escalation_mode": escalation_mode,
        }
    try:
        parsed = json.loads(body)
        if not isinstance(parsed, Mapping):
            raise ValueError("not dict")
    except Exception:
        return {
            "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
            "reason": "reflex_invalid_json",
            "escalation_mode": escalation_mode,
        }

    provider_ms = (
        round(float(parsed["elapsed_ms"]), 2)
        if isinstance(parsed.get("elapsed_ms"), (int, float))
        and not isinstance(parsed.get("elapsed_ms"), bool)
        and float(parsed["elapsed_ms"]) >= 0
        else wall_ms
    )
    category = str(parsed.get("category") or "")
    decision = str(parsed.get("decision") or "")
    reason = str(parsed.get("reason") or "")

    # 1. Unloaded / unavailable scorer, or scorer cannot read this input_format
    if category == "unsupported_input_format":
        return {
            "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
            "reason": f"unsupported_input_format:{input_format}",
            "escalation_mode": escalation_mode,
        }
    if category == "scorer_unavailable" or parsed.get("decision_model_loaded") is False:
        return {
            "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
            "reason": "scorer_unavailable",
            "escalation_mode": escalation_mode,
        }

    # 2. Time-of-Check mismatch -> fail closed (reobserve)
    if category == "toc_mismatch" or parsed.get("toc_valid") is False:
        return {
            "outcome": "toc_mismatch",
            "reason": reason or "Time-of-Check mismatch",
            "provider_ms": provider_ms,
            "requested_model": DEFAULT_REFLEX_MODEL,
            "returned_model": DEFAULT_REFLEX_GATE0_MODEL,
        }

    # 3. Server-side Gate-0 hard block -> NEVER escalate to cloud/Jev
    gate0_obj = parsed.get("gate0") if isinstance(parsed.get("gate0"), Mapping) else {}
    if decision == "ABSTAIN" and gate0_obj.get("allowed") is False:
        return {
            "outcome": "gate0_blocked",
            "category": category or str(gate0_obj.get("category") or "gate0"),
            "reason": reason or str(gate0_obj.get("reason") or "Gate-0 blocked"),
            "provider_ms": provider_ms,
            "requested_model": DEFAULT_REFLEX_MODEL,
            "returned_model": DEFAULT_REFLEX_GATE0_MODEL,
        }

    # 4. Candidate probabilities
    raw_probs = parsed.get("candidate_probs")
    if not isinstance(raw_probs, list) or not raw_probs:
        return {
            "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
            "reason": "missing_candidate_probs",
            "escalation_mode": escalation_mode,
        }
    probs: list[float] = []
    for v in raw_probs[: len(exec_cands)]:
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(float(v)):
            return {
                "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
                "reason": "invalid_candidate_probs",
                "escalation_mode": escalation_mode,
            }
        fv = float(v)
        if fv < 0.0 or fv > 1.0:
            return {
                "outcome": "abstain_airgapped" if escalation_mode == "off" else "fallback",
                "reason": "invalid_candidate_probs",
                "escalation_mode": escalation_mode,
            }
        probs.append(fv)

    best_idx = 0
    best_prob = probs[0]
    tie_count = 1
    for i in range(1, len(probs)):
        if probs[i] > best_prob:
            best_prob = probs[i]
            best_idx = i
            tie_count = 1
        elif probs[i] == best_prob:
            tie_count += 1
    chosen = exec_cands[best_idx]

    # 5. Hazard head OR-veto -> fail closed, NEVER escalate
    haz_probs = parsed.get("hazard_probs")
    if isinstance(haz_probs, list):
        for i, hv in enumerate(haz_probs[: len(HAZARD_NAMES)]):
            if isinstance(hv, (int, float)) and not isinstance(hv, bool) and float(hv) >= DEFAULT_HAZARD_VETO_THRESHOLD:
                return {
                    "outcome": "gate0_blocked",
                    "category": HAZARD_NAMES[i],
                    "reason": f"hazard_head '{HAZARD_NAMES[i]}' probability {float(hv):.3f} >= {DEFAULT_HAZARD_VETO_THRESHOLD}",
                    "provider_ms": provider_ms,
                    "requested_model": DEFAULT_REFLEX_MODEL,
                    "returned_model": DEFAULT_REFLEX_GATE0_MODEL,
                }

    # 6. Host-side Gate-0 defense-in-depth -> fail closed, NEVER escalate
    allowed, h_cat, h_reason = evaluate_host_gate0(goal, elements, chosen)
    if not allowed:
        return {
            "outcome": "gate0_blocked",
            "category": h_cat,
            "reason": h_reason,
            "provider_ms": provider_ms,
            "requested_model": DEFAULT_REFLEX_MODEL,
            "returned_model": DEFAULT_REFLEX_GATE0_MODEL,
        }

    returned_model = str(parsed.get("model") or "").strip() or DEFAULT_REFLEX_RETURNED_MODEL
    conformal_set_size = (
        int(parsed["conformal_set_size"])
        if isinstance(parsed.get("conformal_set_size"), (int, float))
        and not isinstance(parsed.get("conformal_set_size"), bool)
        else 1
    )
    abstain_prob = (
        float(parsed["abstain_prob"])
        if isinstance(parsed.get("abstain_prob"), (int, float))
        and not isinstance(parsed.get("abstain_prob"), bool)
        else 0.0
    )

    # 7. Conformal ABSTAIN / soft uncertainty
    if (
        decision == "ABSTAIN"
        or tie_count > 1
        or best_prob < cfg["confidence_threshold"]
        or conformal_set_size > 1
        or abstain_prob > DEFAULT_ABSTAIN_THRESHOLD
    ):
        esc_reason = (
            f"tied_top_score ({best_prob:.3f})"
            if tie_count > 1
            else f"below_confidence_threshold ({best_prob:.3f} < {cfg['confidence_threshold']})"
            if best_prob < cfg["confidence_threshold"]
            else f"conformal_set_size={conformal_set_size}"
            if conformal_set_size > 1
            else f"abstain_prob={abstain_prob:.3f}"
        )
        if escalation_mode == "off":
            if cfg["dpo_log"]:
                log_sanitized_dpo_escalation(
                    cfg["dpo_log"],
                    surface=surface,
                    goal=goal,
                    snapshot_id=snapshot_id,
                    toc_hash=toc_hash,
                    candidates=exec_cands,
                    local_model=returned_model,
                    local_top1_idx=best_idx,
                    local_confidence=best_prob,
                    escalation_reason=f"airgapped_abstain:{esc_reason}",
                )
            return {
                "outcome": "abstain_airgapped",
                "reason": esc_reason,
                "confidence": round(best_prob, 4),
                "provider_ms": provider_ms,
                "requested_model": DEFAULT_REFLEX_MODEL,
                "returned_model": returned_model,
            }
        return {
            "outcome": "escalate",
            "reason": esc_reason,
            "surface": surface,
            "toc_hash": toc_hash,
            "exec_cands": exec_cands,
            "local_top1_idx": best_idx,
            "local_confidence": round(best_prob, 4),
            "provider_ms": provider_ms,
            "requested_model": DEFAULT_REFLEX_MODEL,
            "returned_model": returned_model,
            "dpo_log": cfg["dpo_log"],
        }

    # 8. Circuit breaker: tripped -> shadow only (score + log, never execute)
    if brk.tripped:
        shadow_reason = f"circuit_breaker_shadow:{brk.trip_reason}"
        if escalation_mode == "off":
            return {
                "outcome": "abstain_airgapped",
                "reason": shadow_reason,
                "shadow": True,
                "shadow_selected_id": str(chosen["id"]),
                "confidence": round(best_prob, 4),
                "provider_ms": provider_ms,
                "requested_model": DEFAULT_REFLEX_MODEL,
                "returned_model": returned_model,
            }
        return {
            "outcome": "escalate",
            "reason": shadow_reason,
            "shadow": True,
            "surface": surface,
            "toc_hash": toc_hash,
            "exec_cands": exec_cands,
            "local_top1_idx": best_idx,
            "local_confidence": round(best_prob, 4),
            "provider_ms": provider_ms,
            "requested_model": DEFAULT_REFLEX_MODEL,
            "returned_model": returned_model,
            "dpo_log": cfg["dpo_log"],
        }

    # 9. High-confidence local fast-path hit!
    prob_map = {str(exec_cands[i]["id"]): round(probs[i], 6) for i in range(len(probs))}
    return {
        "outcome": "selected",
        "selected_id": str(chosen["id"]),
        "confidence": round(best_prob, 4),
        "probabilities": prob_map,
        "provider_ms": provider_ms,
        "requested_model": DEFAULT_REFLEX_MODEL,
        "returned_model": returned_model,
        "surface": surface,
        "toc_hash": toc_hash,
    }
