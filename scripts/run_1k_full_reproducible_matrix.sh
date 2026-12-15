#!/usr/bin/env bash
set -euo pipefail

AGENTS=1000
CONC=100
RPS=250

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

# ID_Modo:FaultMode:FaultRate:FaultWindow
FAULT_SCENARIOS=(
  "1:none:0.0:30:60"
  "2:deterministic_cutover:0.15:25:55"
  "3:deterministic_cutover:0.15:45:75"
  "4:stochastic_seed:0.15:30:60"
  "5:load_coupled:0.20:30:60"
)

SEEDS=(101 202 303 404 505)

mkdir -p datasets/logs reports

s_idx=1
for SHAPE in "${SHAPES[@]}"; do
  S_PREFIX=$(printf "%02d" "$s_idx")
  for FSPEC in "${FAULT_SCENARIOS[@]}"; do
    IFS=':' read -r F_ID FMODE FRATE W_START W_END <<< "$FSPEC"
    FWINDOW="${W_START}:${W_END}"
    for SEED in "${SEEDS[@]}"; do
      ID_SEED="${S_PREFIX}${F_ID}${SEED}"
      SUMMARY="reports/summary_idSeed_${ID_SEED}.json"
      if [[ -e "$SUMMARY" ]]; then
        echo "Saltando $ID_SEED ($SHAPE | $FMODE [$FWINDOW] | seed=$SEED) — ya existe"
        continue
      fi

      echo "=== [$ID_SEED] 1,000 agentes | $SHAPE | $FMODE rate=$FRATE win=$FWINDOW | seed=$SEED ==="
      ./scripts/run_campaign_persistent.sh \
        "$ID_SEED" "$AGENTS" "$CONC" "$RPS" "" "$SHAPE" \
        "$FMODE" "$FRATE" "$FWINDOW" "$SEED" || true

      gzip -f datasets/real_scale_${ID_SEED}_*.jsonl 2>/dev/null || true
    done
  done
  s_idx=$((s_idx + 1))
done

echo "=== Matriz completa de 1,000 agentes (275 corridas) finalizada ==="
