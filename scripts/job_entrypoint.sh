#!/usr/bin/env bash
set -euo pipefail

: "${AGENT_URL:?Falta variable AGENT_URL}"
: "${GCS_BUCKET:?Falta variable GCS_BUCKET}"

RUN_MODE="${RUN_MODE:-full_pipeline_15k}"
RUN_TAG="${RUN_TAG:-${RUN_MODE}_$(date -u +%Y%m%dT%H%M%SZ)}"
BRANCH_NAME="${BITBUCKET_BRANCH:-main}"

echo "=== [1/4] Iniciando ejecución remota: $RUN_TAG (modo=$RUN_MODE) contra $AGENT_URL ==="
mkdir -p datasets/logs reports

case "$RUN_MODE" in
  matrix_1k)
    ./scripts/run_1k_full_reproducible_matrix.sh 2>&1 | tee "datasets/logs/${RUN_TAG}.log"
    ;;
  evolutionary_15k)
    if [[ -n "${BASE_RUN_TAG:-}" ]]; then
      echo "Descargando resúmenes base de ${GCS_BUCKET}/${BASE_RUN_TAG}/reports/ ..."
      gcloud storage cp "${GCS_BUCKET}/${BASE_RUN_TAG}/reports/summary_idSeed_*.json" reports/
    fi
    python3 ./scripts/run_evolutionary_15k.py 2>&1 | tee "datasets/logs/${RUN_TAG}.log"
    ;;
  full_pipeline_15k)
    ./scripts/run_1k_full_reproducible_matrix.sh 2>&1 | tee "datasets/logs/${RUN_TAG}.log"
    python3 ./scripts/run_evolutionary_15k.py 2>&1 | tee -a "datasets/logs/${RUN_TAG}.log"
    ;;
  *)
    echo "RUN_MODE no reconocido: $RUN_MODE" >&2
    exit 1
    ;;
esac

echo "=== [2/4] Empaquetando datasets (.jsonl.gz -> .tgz) ==="
find datasets -maxdepth 1 -name "*.jsonl" -exec gzip -f {} +
ARCHIVE_NAME="datasets_${RUN_TAG}.tgz"
tar -czf "/tmp/${ARCHIVE_NAME}" datasets/*.jsonl.gz datasets/logs/ reports/

echo "=== [3/4] Subiendo datasets completos y .tgz a Google Cloud Storage ==="
gcloud storage cp "datasets/*.jsonl.gz" "${GCS_BUCKET}/${RUN_TAG}/jsonl_gz/"
gcloud storage cp "/tmp/${ARCHIVE_NAME}" "${GCS_BUCKET}/${RUN_TAG}/${ARCHIVE_NAME}"
gcloud storage cp -r reports/ "${GCS_BUCKET}/${RUN_TAG}/reports/"

if [[ -n "${BB_TOKEN:-}" && -n "${BITBUCKET_REPO_PATH:-}" && "${BITBUCKET_REPO_PATH}" != "TU_USUARIO/TU_REPO.git" ]]; then
  echo "=== [4/4] Guardando reportes y manifiesto en Bitbucket ==="
  BITBUCKET_REPO_URL="https://x-token-auth:${BB_TOKEN}@bitbucket.org/${BITBUCKET_REPO_PATH}"
  git config --global user.email "geap-runner@t-mobile-lab.local"
  git config --global user.name "GEAP Cloud Run Runner"

  WORK_REPO="/tmp/bb_repo"
  rm -rf "$WORK_REPO"
  git clone --depth 1 --branch "$BRANCH_NAME" "$BITBUCKET_REPO_URL" "$WORK_REPO"

  mkdir -p "${WORK_REPO}/reports/${RUN_TAG}"
  cp -r reports/*.json "${WORK_REPO}/reports/${RUN_TAG}/"
  cp "datasets/logs/${RUN_TAG}.log" "${WORK_REPO}/reports/${RUN_TAG}/"

  cat << MANIFEST > "${WORK_REPO}/reports/${RUN_TAG}/DATASET_MANIFEST.json"
{
  "run_tag": "${RUN_TAG}",
  "run_mode": "${RUN_MODE}",
  "completed_at_utc": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "target_url": "${AGENT_URL}",
  "total_summaries": $(ls reports/summary_idSeed_*.json 2>/dev/null | wc -l),
  "gcs_archive_uri": "${GCS_BUCKET}/${RUN_TAG}/${ARCHIVE_NAME}",
  "gcs_jsonl_prefix": "${GCS_BUCKET}/${RUN_TAG}/jsonl_gz/"
}
MANIFEST

  cd "$WORK_REPO"
  git add "reports/${RUN_TAG}"
  git commit -m "chore(telemetry): reportes ${RUN_MODE} (${RUN_TAG})" || echo "Sin cambios nuevos para commit"
  git push origin "$BRANCH_NAME"
else
  echo "=== [4/4] Omitiendo push a Bitbucket; respaldado en ${GCS_BUCKET}/${RUN_TAG}/ ==="
fi

echo "=== Ejecución completada exitosamente: ${RUN_TAG} ==="
