#!/usr/bin/env bash
set -euo pipefail

# Uso:
#   ./scripts/run_full_exponential_matrix.sh [MODE] [CONCURRENCY] [RPS] [BQ_TABLE]
#   MODE="quick" -> 5 -> 15 -> 50 -> 150 -> 500 -> 1500 -> 5000 (11 shapes x 7 escalones = ~17 min)
#   MODE="full"  -> 5 -> 15 -> 50 -> 150 -> 500 -> 1500 -> 5000 -> 15000 -> 30000 -> 50000 (11 shapes x 10 escalones)

MODE="${1:-full}"
CONCURRENCY="${2:-40}"
RPS="${3:-75}"
BQ_TABLE="${4:-t-mobile-geap-sbox:telemetry_lab.real_scale_50k}"

if [[ "$MODE" == "quick" ]]; then
  STEPS=(5 15 50 150 500 1500 5000)
else
  STEPS=(5 15 50 150 500 1500 5000 15000 30000 50000)
fi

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

cd ~/t-mobile
source .venv/bin/activate
mkdir -p datasets/logs reports

RUN_TS="$(date -u +%Y%m%dT%H%M%SZ)"
MASTER_LOG="datasets/logs/full_exp_matrix_${MODE}_${RUN_TS}.log"
TOTAL_CELLS=$(( ${#STEPS[@]} * ${#SHAPES[@]} ))
CURRENT=0

echo "=========================================================================" | tee -a "$MASTER_LOG"
echo " FULL EXPONENTIAL MATRIX — MODE=${MODE} (${TOTAL_CELLS} total campaigns)" | tee -a "$MASTER_LOG"
echo " Steps: ${STEPS[*]}" | tee -a "$MASTER_LOG"
echo " Shapes (${#SHAPES[@]}): ${SHAPES[*]}" | tee -a "$MASTER_LOG"
echo " BigQuery Target: ${BQ_TABLE}" | tee -a "$MASTER_LOG"
echo "=========================================================================" | tee -a "$MASTER_LOG"

for s_idx in "${!STEPS[@]}"; do
  AGENTS="${STEPS[$s_idx]}"
  # Ajustar concurrencia en escalones muy pequeños para evitar overhead innecesario
  STEP_CONC="$CONCURRENCY"
  if (( AGENTS < CONCURRENCY )); then
    STEP_CONC="$AGENTS"
  fi

  for sh_idx in "${!SHAPES[@]}"; do
    SHAPE="${SHAPES[$sh_idx]}"
    CURRENT=$((CURRENT + 1))
    # Semilla única determinista por celda (ej. 10100, 10101, ..., 11010)
    CELL_SEED=$(( 10000 + (s_idx + 1) * 100 + sh_idx ))

    if [[ -f "reports/summary_idSeed_${CELL_SEED}.json" ]]; then
      echo "[$(date -u +%FT%TZ)] [${CURRENT}/${TOTAL_CELLS}] SKIP idSeed=${CELL_SEED} (already exists)" | tee -a "$MASTER_LOG"
      continue
    fi

    echo "" | tee -a "$MASTER_LOG"
    echo "[$(date -u +%FT%TZ)] [${CURRENT}/${TOTAL_CELLS}] RUN idSeed=${CELL_SEED} | agents=${AGENTS} | shape=${SHAPE} | conc=${STEP_CONC} | rps=${RPS}" | tee -a "$MASTER_LOG"

    ./scripts/run_campaign_persistent.sh \
      "$CELL_SEED" \
      "$AGENTS" \
      "$STEP_CONC" \
      "$RPS" \
      "$BQ_TABLE" \
      "$SHAPE" 2>&1 | tee -a "$MASTER_LOG"
  done
done

echo "" | tee -a "$MASTER_LOG"
echo "[$(date -u +%FT%TZ)] === FULL EXPONENTIAL MATRIX (${MODE}) COMPLETED ===" | tee -a "$MASTER_LOG"
