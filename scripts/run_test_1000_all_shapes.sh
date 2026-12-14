#!/usr/bin/env bash
set -euo pipefail

BASE_SEED="${1:-5000}"
AGENTS=1000
CONCURRENCY=40
RPS=75
BQ_TABLE="${BQ_TABLE:-t-mobile-geap-sbox:telemetry_lab.real_scale_50k}"

SHAPES=(
  "uniform_steady"
  "periodic_cron_spikes"
  "sawtooth_ramp"
  "sinusoidal_diurnal"
  "flash_crowd_storm"
  "double_tap_burst"
  "adversarial_wave"
  "otel_drift_oscillation"
  "heavy_tail_pareto"
  "random_walk_markov"
  "random_brownian"
)

echo "=== Iniciando suite de 1,000 agentes x ${#SHAPES[@]} estrategias (Base Seed: $BASE_SEED) ==="

IDX=0
for SHAPE in "${SHAPES[@]}"; do
  IDX=$((IDX + 1))
  SEED=$((BASE_SEED + IDX))
  echo "----------------------------------------------------------------"
  echo "[$(date -u +%H:%M:%S)] ($IDX/${#SHAPES[@]}) Strategy=$SHAPE | idSeed=$SEED | Agents=$AGENTS"
  ./scripts/run_campaign_persistent.sh "$SEED" "$AGENTS" "$CONCURRENCY" "$RPS" "$BQ_TABLE" "$SHAPE"
  sleep 3
done

echo "=== Suite completada. Todas las estrategias cargadas en $BQ_TABLE ==="
