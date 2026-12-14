#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

# Fast syntax check (<0.5s)
python3 -m py_compile bin/agy-cua-jev-mcp bin/agy-cua-mcp scripts/bench_codex_parity.py

# Hard gate: existing test suite must stay 100% green unless --bench-only is explicitly requested
if [[ "${1:-}" != "--bench-only" ]]; then
  if python3 -m unittest discover -q tests >/tmp/agy_cua_unittest.log 2>&1; then
    echo "METRIC existing_tests_pass=1"
  else
    echo "METRIC existing_tests_pass=0"
    tail -n 60 /tmp/agy_cua_unittest.log >&2
    exit 1
  fi
fi

# Run deterministic Codex-parity benchmark harness
python3 scripts/bench_codex_parity.py
