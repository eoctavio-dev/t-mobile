#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
SEED="${1:-42}"
AGENTS="${2:-50000}"
CONCURRENCY="${3:-40}"
RPS="${4:-75}"
BQ_TABLE="${5-t-mobile-geap-sbox:telemetry_lab.real_scale_50k}"
TRAFFIC_SHAPE="${6:-uniform_steady}"
FAULT_MODE="${7:-none}"
FAULT_RATE="${8:-0.0}"
if [[ "${9:-}" == *:* ]]; then
  FAULT_TYPES="MCP_UPSTREAM_500,MCP_LATENCY_SPIKE"
  FAULT_WINDOW="${9}"
  RNG_SEED="${10:-$SEED}"
  BURST_SENSITIVITY="0.65"
else
  FAULT_TYPES="${9:-MCP_UPSTREAM_500,MCP_LATENCY_SPIKE}"
  FAULT_WINDOW="${10:-30:60}"
  RNG_SEED="$SEED"
  BURST_SENSITIVITY="${11:-0.65}"
fi
PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
REPORTS_DIR="${REPORTS_DIR:-reports}"
if [[ ! "$SEED" =~ ^[0-9]+$ ]]; then
  echo "error: SEED must be a non-negative integer" >&2
  exit 1
fi
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "error: Python interpreter not found: $PYTHON" >&2
  exit 1
fi
mkdir -p datasets/logs "$REPORTS_DIR"
SUMMARY="$REPORTS_DIR/summary_idSeed_${SEED}.json"
if [[ -e "$SUMMARY" ]]; then
  echo "error: summary already exists: $SUMMARY" >&2
  exit 1
fi
stamp="$(date -u +%Y%m%dT%H%M%S%N)"
output="datasets/real_scale_${SEED}_${stamp}.jsonl.gz"
log="datasets/logs/campaign_${SEED}_${stamp}.log"
status=0
"$PYTHON" scripts/real_scale_runner.py --seed "$RNG_SEED" --agents "$AGENTS" \
  --concurrency "$CONCURRENCY" --rate-limit-rps "$RPS" --bq-table "$BQ_TABLE" \
  --traffic-shape "$TRAFFIC_SHAPE" --fault-mode "$FAULT_MODE" --fault-rate "$FAULT_RATE" \
  --fault-types "$FAULT_TYPES" --fault-window "$FAULT_WINDOW" \
  --burst-sensitivity "$BURST_SENSITIVITY" --compress-output \
  --output "$output" 2>&1 | tee "$log" || status=$?
if [[ -s "$output" ]]; then
  total_duration="$("$PYTHON" - "$log" <<'PY'
import json
import sys
from pathlib import Path

for line in reversed(Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()):
    try:
        value = json.loads(line)
    except json.JSONDecodeError:
        continue
    if isinstance(value, dict) and isinstance(value.get("total_execution_duration_s"), (int, float)):
        print(value["total_execution_duration_s"])
        break
PY
)"
  summary_args=()
  if [[ -n "$total_duration" ]]; then
    summary_args+=(--total-execution-duration-s "$total_duration")
  fi
  "$PYTHON" scripts/campaign_summary.py "$output" "$SUMMARY" "${summary_args[@]}" || exit 1
  analyzer_args=()
  if [[ -n "$total_duration" ]]; then
    analyzer_args+=(--total-execution-duration-s "$total_duration")
  fi
  "$PYTHON" scripts/analyze_stage_forensics.py "$output" "${analyzer_args[@]}" || exit 1
  echo "Summary: $SUMMARY"
else
  echo "error: campaign produced no dataset; see $log" >&2
  exit 1
fi
exit "$status"
