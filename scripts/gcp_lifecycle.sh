#!/usr/bin/env bash
# Ciclo de vida de la infraestructura GCP del laboratorio.
# Uso: scripts/gcp_lifecycle.sh {deploy|update|destroy} [--force]
# Variables: PROJECT_ID, REGION, DRY_RUN=1 (imprime los comandos sin ejecutarlos).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TF_DIR="${ROOT}/infra/terraform"
PROJECT_ID="${PROJECT_ID:-t-mobile-geap-sbox}"
REGION="${REGION:-us-central1}"
REPO="agent-lab"
IMAGE_NAME="agent-observability-service"
SERVICE="agent-observability-service"
MCP_SERVICE="mock-mcp-server"
DRY_RUN="${DRY_RUN:-0}"

export TF_VAR_project_id="${PROJECT_ID}"
export TF_VAR_region="${REGION}"

usage() {
  echo "Usage: $0 {deploy|update|destroy} [--force]" >&2
  exit 2
}

log() { echo "==> $*"; }

run() {
  echo "+ $*"
  if [ "${DRY_RUN}" != "1" ]; then
    "$@"
  fi
}

require_tools() {
  [ "${DRY_RUN}" = "1" ] && return 0
  for tool in gcloud terraform "$@"; do
    command -v "${tool}" >/dev/null 2>&1 || {
      echo "error: '${tool}' is not installed or not in PATH" >&2
      exit 1
    }
  done
}

require_auth() {
  [ "${DRY_RUN}" = "1" ] && return 0
  local account
  account="$(gcloud auth list --filter=status:ACTIVE --format='value(account)')"
  if [ -z "${account}" ]; then
    echo "error: no active gcloud account. Run 'gcloud auth login' and 'gcloud auth application-default login'." >&2
    exit 1
  fi
  log "Using gcloud account: ${account}"
}

new_tag() {
  local sha
  sha="$(git -C "${ROOT}" rev-parse --short HEAD 2>/dev/null || echo nogit)"
  echo "$(date -u +%Y%m%d%H%M%S)-${sha}"
}

tf_init() {
  run terraform -chdir="${TF_DIR}" init -input=false
}

build_image() {
  local tag="$1"
  local uri="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${IMAGE_NAME}:${tag}"
  log "Building and pushing ${uri}"
  run gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
  run docker build -t "${uri}" "${ROOT}"
  run docker push "${uri}"
  local collector_uri="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/otel-collector:${tag}"
  log "Building and pushing ${collector_uri}"
  run docker build -f "${ROOT}/Dockerfile.otel" -t "${collector_uri}" "${ROOT}"
  run docker push "${collector_uri}"
}

cmd_deploy() {
  require_tools docker
  require_auth
  tf_init
  local tag
  tag="$(new_tag)"
  # El repositorio de imágenes debe existir antes de subir la imagen.
  log "Phase 1: APIs and Artifact Registry"
  run terraform -chdir="${TF_DIR}" apply -auto-approve -input=false \
    -target=google_project_service.apis \
    -target=google_artifact_registry_repository.images
  build_image "${tag}"
  log "Phase 2: full topology"
  run terraform -chdir="${TF_DIR}" apply -auto-approve -input=false -var="image_tag=${tag}"
}

cmd_update() {
  require_tools docker
  require_auth
  tf_init
  local NEW_TAG
  NEW_TAG="$(new_tag)"
  build_image "${NEW_TAG}"
  # Solo cambia la revisión de Cloud Run y las políticas; BigQuery y Pub/Sub no se recrean.
  run terraform -chdir="${TF_DIR}" apply -auto-approve -input=false -var="image_tag=${NEW_TAG}"
}

cmd_destroy() {
  local force="${1:-}"
  require_tools
  require_auth
  if [ "${force}" != "--force" ] && [ "${DRY_RUN}" != "1" ]; then
    read -r -p "This destroys ALL lab resources in project '${PROJECT_ID}'. Type the project id to confirm: " answer
    if [ "${answer}" != "${PROJECT_ID}" ]; then
      echo "Aborted." >&2
      exit 1
    fi
  fi
  tf_init
  run terraform -chdir="${TF_DIR}" destroy -auto-approve -input=false
  log "Verifying that no Cloud Run service is left"
  local service remaining
  for service in "${SERVICE}" "${MCP_SERVICE}"; do
    if [ "${DRY_RUN}" != "1" ]; then
      remaining="$(gcloud run services list --project "${PROJECT_ID}" --region "${REGION}" \
        --filter="metadata.name=${service}" --format='value(metadata.name)')"
      if [ -n "${remaining}" ]; then
        echo "error: Cloud Run service still active: ${remaining}" >&2
        exit 1
      fi
    else
      echo "+ gcloud run services list --project ${PROJECT_ID} --region ${REGION} --filter=metadata.name=${service}"
    fi
  done
  log "Destroy completed"
}

case "${1:-}" in
  deploy) cmd_deploy ;;
  update) cmd_update ;;
  destroy) cmd_destroy "${2:-}" ;;
  *) usage ;;
esac
