#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ "${1:-}" == "--session" ]]; then
  log="$2"
  mode="$3"
  shift 3
  if ! source "$ROOT/.venv/bin/activate"; then
    echo "error: unable to activate .venv" >&2
    exec bash
  fi
  status=0
  if [[ "$mode" == "single" ]]; then
    "$ROOT/scripts/run_campaign_persistent.sh" "$@" 2>&1 | tee "$log" || status=$?
  else
    "$ROOT/scripts/run_exponential_campaigns.sh" 2>&1 | tee "$log" || status=$?
  fi
  echo "Campaign exited with status $status; log: $log"
  exec bash
fi

if ! command -v tmux >/dev/null 2>&1; then
  echo "error: tmux is not installed or not in PATH" >&2
  exit 1
fi
SESSION_NAME="${SESSION_NAME:-tmo-scale-campaigns}"
if [[ ! "$SESSION_NAME" =~ ^[a-zA-Z0-9_-]+$ ]]; then
  echo "error: SESSION_NAME may contain only letters, digits, underscores and hyphens" >&2
  exit 1
fi
mode="${1:-exponential}"
if [[ "$mode" != "single" && "$mode" != "exponential" ]]; then
  echo "Usage: $0 [exponential|single [SEED AGENTS CONCURRENCY RPS BQ_TABLE TRAFFIC_SHAPE]]" >&2
  exit 2
fi
if [[ $# -gt 0 ]]; then shift; fi
if tmux has-session -t "=$SESSION_NAME" 2>/dev/null; then
  echo "Session already exists. Attach: tmux attach -t $SESSION_NAME"
  exit 0
fi
if [[ ! -f "$ROOT/.venv/bin/activate" ]]; then
  echo "error: .venv/bin/activate not found" >&2
  exit 1
fi
mkdir -p datasets/logs
log="$ROOT/datasets/logs/tmux_${SESSION_NAME}_$(date -u +%Y%m%dT%H%M%S%N).log"
tmux new-session -d -s "$SESSION_NAME" -c "$ROOT" \
  "$ROOT/scripts/launch_tmux_campaigns.sh" --session "$log" "$mode" "$@"
echo "Attach: tmux attach -t $SESSION_NAME"
echo "Detach without stopping: Ctrl+B, then D"
echo "Follow log: tail -f $log"
echo "Stop: tmux kill-session -t $SESSION_NAME"
