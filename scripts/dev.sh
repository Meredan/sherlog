#!/usr/bin/env bash
# Start the agent fleet and Sherlog together. Ctrl+C stops both.
# The fleet and the watcher share $PWD/logs/fleet.log (PIVOT.md, guides/phase-6.md).
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="${HOME}/.local/bin:${HOME}/.grok/bin:${PATH}"
mkdir -p logs
export FLEET_LOG_FILE="$PWD/logs/fleet.log"

fleet_pid=""
sherlog_pid=""

cleanup() {
  [[ -n "${sherlog_pid}" ]] && kill "${sherlog_pid}" 2>/dev/null || true
  [[ -n "${fleet_pid}" ]] && kill "${fleet_pid}" 2>/dev/null || true
  [[ -n "${sherlog_pid}" ]] && wait "${sherlog_pid}" 2>/dev/null || true
  [[ -n "${fleet_pid}" ]] && wait "${fleet_pid}" 2>/dev/null || true
  sherlog_pid=""
  fleet_pid=""
}
trap cleanup INT TERM EXIT

uv run python -m fleet &
fleet_pid=$!
uv run python -m sherlog serve &
sherlog_pid=$!

echo "Sherlog: http://127.0.0.1:${PORT:-8000}"
echo "Log file: ${FLEET_LOG_FILE}"

wait -n "${fleet_pid}" "${sherlog_pid}" || true
