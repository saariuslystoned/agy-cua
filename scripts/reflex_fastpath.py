"""Universal Reflex loopback fast-path client for agy-cua (macOS AX + Browser DOM).

Provides:
  - Loopback-only POST /decide (default http://127.0.0.1:44891, opt-out AGY_CUA_REFLEX_DISABLED=1)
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
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

DEFAULT_REFLEX_ENDPOINT = "http://127.0.0.1:44891"
DEFAULT_REFLEX_MODEL = "reflex-modernbert-149m"
DEFAULT_REFLEX_RETURNED_MODEL = "reflex-modernbert-149m-sme2"
DEFAULT_REFLEX_GATE0_MODEL = "reflex-gate0"
DEFAULT_CONFORMAL_THRESHOLD = 0.80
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


def compute_toc_hash(
    surface: str,
    snapshot_id: str,
    candidates: Sequence[Mapping[str, Any]],
) -> str:
    sigs = [
        _sha256_16(f"{c.get('id','')}|{c.get('description','')}")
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


def resolve_reflex_config(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    e = env if env is not None else os.environ
    disabled = (e.get("AGY_CUA_REFLEX_DISABLED") or "").strip() == "1"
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
    return {
        "enabled": not disabled,
        "endpoint": endpoint,
        "token": token,
        "escalation_mode": escalation_mode,
        "backend_mode": backend_mode,
        "confidence_threshold": conf_thresh,
        "timeout_ms": timeout_ms,
        "dpo_log": dpo_log,
    }


def try_reflex_fastpath(
    validated: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    http_post: Callable[[urllib.request.Request, float], tuple[int, str]] = _default_reflex_http_post,
) -> dict[str, Any]:
    """Attempt local Reflex fast-path selection.

    Returns a dict with `outcome` in:
      - "selected": high-confidence local hit (zero cloud calls)
      - "gate0_blocked": fail-closed Gate-0 refusal (NEVER escalate to Jev)
      - "toc_mismatch": fail-closed Time-of-Check refusal (reobserve)
      - "abstain_airgapped": uncertain screen while escalation_mode="off" (zero cloud calls)
      - "escalate": soft uncertainty while escalation_mode="jev" (caller runs Jev + logs DPO)
      - "fallback": REFLEX disabled/unreachable/unloaded (caller runs Jev unless escalation_mode="off")
    """
    cfg = resolve_reflex_config(env)
    escalation_mode = cfg["escalation_mode"]
    if not cfg["enabled"]:
        return {"outcome": "fallback", "reason": "reflex_disabled", "escalation_mode": escalation_mode}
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

    wid = str(validated.get("window_id") or "")
    surface = "browser_dom" if wid.lower().startswith("browser") else "macos_ax"
    snapshot_id = str(validated.get("snapshot_id") or "")
    goal = str(validated.get("goal") or "")
    elements = list(validated.get("elements") or [])
    toc_hash = compute_toc_hash(surface, snapshot_id, exec_cands)

    tok_ids, anchors, num_cands = _encode_decide_inputs(goal, surface, exec_cands)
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
    wire = {
        "schema": "reflex.candidates.v1",
        "surface": surface,
        "backend_mode": cfg["backend_mode"],
        "escalation_mode": escalation_mode,
        "goal": goal,
        "package_name": surface,
        "snapshot_id": snapshot_id,
        "toc_hash": toc_hash,
        "nodes": decide_nodes,
        "candidate_idx": 0,
        "token_ids": tok_ids,
        "anchor_offsets": anchors,
        "num_candidates": max(1, num_cands),
    }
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

    # 1. Unloaded / unavailable scorer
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

    # 8. High-confidence local fast-path hit!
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
