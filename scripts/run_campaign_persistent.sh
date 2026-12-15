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
FAULT_WINDOW="${9:-30:60}"
RNG_SEED="${10:-$SEED}"
PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
if [[ ! "$SEED" =~ ^[0-9]+$ ]]; then
  echo "error: SEED must be a non-negative integer" >&2
  exit 1
fi
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "error: Python interpreter not found: $PYTHON" >&2
  exit 1
fi
mkdir -p datasets/logs reports
SUMMARY="reports/summary_idSeed_${SEED}.json"
if [[ -e "$SUMMARY" ]]; then
  echo "error: summary already exists: $SUMMARY" >&2
  exit 1
fi
stamp="$(date -u +%Y%m%dT%H%M%S%N)"
output="datasets/real_scale_${SEED}_${stamp}.jsonl"
log="datasets/logs/campaign_${SEED}_${stamp}.log"
status=0
"$PYTHON" scripts/real_scale_runner.py --seed "$RNG_SEED" --agents "$AGENTS" \
  --concurrency "$CONCURRENCY" --rate-limit-rps "$RPS" --bq-table "$BQ_TABLE" \
  --traffic-shape "$TRAFFIC_SHAPE" --fault-mode "$FAULT_MODE" \
  --fault-rate "$FAULT_RATE" --fault-window "$FAULT_WINDOW" --output "$output" 2>&1 | tee "$log" || status=$?
if [[ -s "$output" ]]; then
  "$PYTHON" scripts/campaign_summary.py "$output" "$SUMMARY" || exit 1
  echo "Summary: $SUMMARY"
else
  echo "error: campaign produced no dataset; see $log" >&2
  exit 1
fi
exit "$status"
