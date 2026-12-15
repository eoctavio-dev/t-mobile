#!/usr/bin/env bash
set -euo pipefail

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

# Nivel:Concurrencia:RPS
REGIMES=(
  "1:150:250"
  "2:350:500"
)

SEEDS=(101 202 303 404 505)

s_idx=1
for SHAPE in "${SHAPES[@]}"; do
  S_PREFIX=$(printf "%02d" "$s_idx")
  for REG in "${REGIMES[@]}"; do
    IFS=':' read -r R_ID CONC RPS <<< "$REG"
    for SEED in "${SEEDS[@]}"; do
      ID_SEED="${S_PREFIX}${R_ID}${SEED}"
      if [[ -e "reports/summary_idSeed_${ID_SEED}.json" ]]; then
        echo "Saltando $ID_SEED ($SHAPE | regimen=$R_ID | seed=$SEED) — ya existe"
        continue
      fi
      echo "=== [$ID_SEED] 5,000 agentes | $SHAPE | conc=$CONC rps=$RPS | seed=$SEED ==="
      ./scripts/run_campaign_persistent.sh "$ID_SEED" 5000 "$CONC" "$RPS" "" "$SHAPE"
      gzip -f datasets/real_scale_${ID_SEED}_*.jsonl 2>/dev/null || true
    done
  done
  s_idx=$((s_idx + 1))
done
