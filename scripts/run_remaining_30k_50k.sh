#!/usr/bin/env bash
set -euo pipefail

# Uso:
#   ./scripts/run_remaining_30k_50k.sh [CONCURRENCY] [RPS] [NEW_BQ_TABLE]

CONCURRENCY="${1:-40}"
RPS="${2:-75}"
NEW_BQ_TABLE="${3:-t-mobile-geap-sbox:telemetry_lab.exp_matrix_full_v1}"

# Índices originales del arreglo STEPS en run_full_exponential_matrix.sh:
# 8 -> 30000 (idSeed 10900..10910)
# 9 -> 50000 (idSeed 11000..11010)
TARGET_INDICES=(8 9)
ALL_STEPS=(5 15 50 150 500 1500 5000 15000 30000 50000)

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
MASTER_LOG="datasets/logs/remaining_30k_50k_${RUN_TS}.log"
TOTAL_CELLS=$(( ${#TARGET_INDICES[@]} * ${#SHAPES[@]} ))
CURRENT=0

echo "=========================================================================" | tee -a "$MASTER_LOG"
echo " REMAINING EXPONENTIAL STEPS (30,000 & 50,000) — ${TOTAL_CELLS} campaigns" | tee -a "$MASTER_LOG"
echo " Target BigQuery Table: ${NEW_BQ_TABLE}" | tee -a "$MASTER_LOG"
echo "=========================================================================" | tee -a "$MASTER_LOG"

for s_idx in "${TARGET_INDICES[@]}"; do
  AGENTS="${ALL_STEPS[$s_idx]}"

  for sh_idx in "${!SHAPES[@]}"; do
    SHAPE="${SHAPES[$sh_idx]}"
    CURRENT=$((CURRENT + 1))
    CELL_SEED=$(( 10000 + (s_idx + 1) * 100 + sh_idx ))

    if [[ -f "reports/summary_idSeed_${CELL_SEED}.json" ]]; then
      echo "[$(date -u +%FT%TZ)] [${CURRENT}/${TOTAL_CELLS}] SKIP idSeed=${CELL_SEED} (already exists)" | tee -a "$MASTER_LOG"
      continue
    fi

    echo "" | tee -a "$MASTER_LOG"
    echo "[$(date -u +%FT%TZ)] [${CURRENT}/${TOTAL_CELLS}] RUN idSeed=${CELL_SEED} | agents=${AGENTS} | shape=${SHAPE} | conc=${CONCURRENCY} | rps=${RPS}" | tee -a "$MASTER_LOG"

    ./scripts/run_campaign_persistent.sh \
      "$CELL_SEED" \
      "$AGENTS" \
      "$CONCURRENCY" \
      "$RPS" \
      "$NEW_BQ_TABLE" \
      "$SHAPE" 2>&1 | tee -a "$MASTER_LOG"
  done
done

echo "" | tee -a "$MASTER_LOG"
echo "[$(date -u +%FT%TZ)] === REMAINING 30k & 50k CAMPAIGNS COMPLETED ===" | tee -a "$MASTER_LOG"
