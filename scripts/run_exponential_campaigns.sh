#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
BASE_SEED="${SEED:-42}"
CONCURRENCY="${CONCURRENCY:-40}"
RPS="${RPS:-75}"
BURST_SENSITIVITY="${BURST_SENSITIVITY:-0.65}"
BQ_TABLE="${BQ_TABLE-t-mobile-geap-sbox:telemetry_lab.real_scale_50k}"
if [[ ! "$BASE_SEED" =~ ^[0-9]+$ ]]; then
  echo "error: SEED must be a non-negative integer" >&2
  exit 1
fi
scales=(5 15 50 150 500 1500 5000 15000 30000 50000)
shapes=(uniform_steady periodic_cron_spikes sawtooth_ramp sinusoidal_diurnal
  flash_crowd_storm double_tap_burst adversarial_wave otel_drift_oscillation
  heavy_tail_pareto random_walk_markov random_brownian)
index=0
for agents in "${scales[@]}"; do
  for shape in "${shapes[@]}"; do
    seed=$((10#$BASE_SEED + index))
    echo "Campaign seed=$seed agents=$agents shape=$shape"
    "$ROOT/scripts/run_campaign_persistent.sh" "$seed" "$agents" "$CONCURRENCY" "$RPS" "$BQ_TABLE" "$shape"
    index=$((index + 1))
  done
done

# Comparative resilience and Pareto battery
echo "Running Resilience Best Case (1500 agents, uniform_steady, deterministic_cutover)"
REPORTS_DIR=reports/forensics/best "$ROOT/scripts/run_campaign_persistent.sh" "$BASE_SEED" 1500 "$CONCURRENCY" "$RPS" "$BQ_TABLE" uniform_steady deterministic_cutover 0.05 MCP_UPSTREAM_500,MCP_LATENCY_SPIKE 30:60 "$BURST_SENSITIVITY"
echo "Running Resilience Average Case (5000 agents, sinusoidal_diurnal, load_coupled)"
REPORTS_DIR=reports/forensics/average "$ROOT/scripts/run_campaign_persistent.sh" "$BASE_SEED" 5000 "$CONCURRENCY" "$RPS" "$BQ_TABLE" sinusoidal_diurnal load_coupled 0.15 MCP_UPSTREAM_500,MCP_LATENCY_SPIKE 30:60 "$BURST_SENSITIVITY"
echo "Running Resilience Worst Case (30000 agents, sawtooth_ramp, load_coupled)"
REPORTS_DIR=reports/forensics/worst "$ROOT/scripts/run_campaign_persistent.sh" "$BASE_SEED" 30000 "$CONCURRENCY" "$RPS" "$BQ_TABLE" sawtooth_ramp load_coupled 0.25 MCP_UPSTREAM_500,MCP_LATENCY_SPIKE 30:60 "$BURST_SENSITIVITY"
