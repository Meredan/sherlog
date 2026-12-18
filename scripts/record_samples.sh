#!/usr/bin/env bash
# Records samples/logs from a real fleet process on 127.0.0.1:8081.
# Each scenario log comes from a fresh process: a few healthy calls, then the fault, then 4 s.
# python-generic.log is written by hand and is not touched here.
set -euo pipefail
set -m
export PATH="${HOME}/.local/bin:${HOME}/.grok/bin:${PATH}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT=8081
BASE="http://127.0.0.1:${PORT}"
OUT="${ROOT}/samples/logs"
WORK="$(mktemp -d)"
APP_PID=""

stop_app() {
  [[ -n "${APP_PID}" ]] || return 0
  kill -- -"${APP_PID}" 2>/dev/null || kill "${APP_PID}" 2>/dev/null || true
  wait "${APP_PID}" 2>/dev/null || true
  APP_PID=""
  local _i
  for _i in $(seq 1 50); do
    port_in_use || return 0
    sleep 0.1
  done
  fail "port ${PORT} is still in use after stop"
}

cleanup() {
  stop_app || true
  rm -rf "${WORK}"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

fail() { echo "ERROR: $*" >&2; exit 1; }

port_in_use() { (echo >/dev/tcp/127.0.0.1/"${PORT}") >/dev/null 2>&1; }

start_app() {
  port_in_use && fail "port ${PORT} is already in use, stop the running service first"
  rm -f "${WORK}/fleet.log"
  (
    cd "${ROOT}"
    FLEET_LOG_FILE="${WORK}/fleet.log" exec uv run python -m fleet
  ) >"${WORK}/console.log" 2>&1 &
  APP_PID=$!
  local _i
  for _i in $(seq 1 50); do
    kill -0 "${APP_PID}" 2>/dev/null || { cat "${WORK}/console.log" >&2; fail "service stopped during startup"; }
    curl -fsS -m 2 "${BASE}/health" >/dev/null 2>&1 && return 0
    sleep 0.2
  done
  cat "${WORK}/console.log" >&2
  fail "service did not become healthy"
}

# request <expected status> <method> <path> [json body]
request() {
  local expected="$1" method="$2" path="$3" body="${4:-}" status
  local -a args=(-sS -m 20 -o "${WORK}/body.txt" -w '%{http_code}' -X "${method}")
  [[ -n "${body}" ]] && args+=(-H 'content-type: application/json' --data "${body}")
  status="$(curl "${args[@]}" "${BASE}${path}")" || fail "curl ${method} ${path} failed"
  [[ "${status}" == "${expected}" ]] || {
    echo "body=$(cat "${WORK}/body.txt")" >&2
    fail "${method} ${path} returned ${status}, expected ${expected}"
  }
}

healthy_requests() {
  request 201 POST /tickets '{"customer_id": 1}'
  request 200 POST /research '{"topic": "pool sizing", "mode": "quick"}'
  request 200 GET /inventory/A-100
}

anonymize() {
  python3 - "$1" "${WORK}" "${ROOT}" "${HOME}" "$(id -un)" "$(uname -n)" <<'PY'
import pathlib
import re
import sys

source, work, root, home, user, host = sys.argv[1:]
text = pathlib.Path(source).read_text(encoding="utf-8")
# Longer prefixes first so the repo path becomes /app/fleet and not /app/sherlog/repo.
prefixes = [work, root, home, f"/home/{user}", f"/Users/{user}"]
for old in sorted({item for item in prefixes if item}, key=len, reverse=True):
    text = text.replace(old, "/app")
text = text.replace("/tmp/", "/app/run/")
text = re.sub(r"/home/[^/\s\"']+", "/app", text)
text = re.sub(r"/Users/[^/\s\"']+", "/app", text)
if user:
    text = text.replace(user, "app")
if host and len(host) >= 4:
    text = text.replace(host, "app-host")
sys.stdout.write(text)
PY
}

save_log() {
  local name="$1" user host
  user="$(id -un)"
  host="$(uname -n)"
  anonymize "${WORK}/fleet.log" >"${OUT}/${name}.log"
  if grep -nE '/home/|/Users/|/tmp/' "${OUT}/${name}.log" \
      || grep -nF -e "${user}" -e "${host}" "${OUT}/${name}.log"; then
    fail "${name}.log still contains local details"
  fi
  echo "wrote samples/logs/${name}.log ($(wc -l <"${OUT}/${name}.log") lines)"
}

require_line() {
  local file="$1" needle="$2"
  grep -qF -- "${needle}" "${file}" || fail "$(basename "${file}") missing: ${needle}"
}

command -v uv >/dev/null || fail "uv not found"
command -v curl >/dev/null || fail "curl not found"
mkdir -p "${OUT}"

start_app
healthy_requests
request 200 GET /inventory/B-200
request 200 GET /health
sleep 4
save_log healthy
stop_app
require_line "${OUT}/healthy.log" 'step=2 tool=web_search args="pool sizing" tokens_in=812 tokens_out=96'
require_line "${OUT}/healthy.log" 'step=1 tool=fetch_page url=https://example.com/p/3 status=200'
require_line "${OUT}/healthy.log" 'ticket=T-1042 step=3 tool=lookup_inventory sku=A-100 stock=12'
if grep -qE ' ERROR ' "${OUT}/healthy.log"; then
  fail "healthy.log contains ERROR"
fi

start_app
healthy_requests
request 500 POST /tickets '{"customer_id": 3}'
sleep 4
save_log missing-address
stop_app
require_line "${OUT}/missing-address.log" "TypeError: 'NoneType' object is not subscriptable"
require_line "${OUT}/missing-address.log" "[support-agent]"
require_line "${OUT}/missing-address.log" "failed"
require_line "${OUT}/missing-address.log" "shipping_city"
require_line "${OUT}/missing-address.log" "crm.py"

start_app
healthy_requests
request 500 POST /research '{"topic": "x", "mode": "deep"}'
sleep 4
save_log bad-config
stop_app
require_line "${OUT}/bad-config.log" "Research task failed"
require_line "${OUT}/bad-config.log" "[research-agent]"
require_line "${OUT}/bad-config.log" "ValueError: could not convert string to float: '0,7'"
require_line "${OUT}/bad-config.log" "research.py"

start_app
healthy_requests
for _ in 1 2 3; do request 200 POST /scrape '{"pages": 3}'; done
sleep 3
request 500 GET /inventory/A-100
sleep 4
save_log pool-exhaustion
stop_app
require_line "${OUT}/pool-exhaustion.log" "Connection leak detection triggered"
require_line "${OUT}/pool-exhaustion.log" "Stack (most recent call last):"
require_line "${OUT}/pool-exhaustion.log" "save_results"
require_line "${OUT}/pool-exhaustion.log" "scraper.py"
require_line "${OUT}/pool-exhaustion.log" "Inventory lookup failed"
require_line "${OUT}/pool-exhaustion.log" "[support-agent]"
require_line "${OUT}/pool-exhaustion.log" "fleet.db.PoolTimeoutError: connection pool exhausted (3/3 in use, waited 2.0s)"
python3 - "${OUT}/pool-exhaustion.log" <<'PY'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
warn = text.find("Connection leak detection triggered")
err = text.find("Inventory lookup failed")
if not (0 <= warn < err):
    raise SystemExit("leak warning is not before the inventory error")
if text.count("Connection leak detection triggered") != 3:
    raise SystemExit("expected 3 leak warnings")
errors = [line for line in text.splitlines() if " ERROR " in line]
if len(errors) != 1:
    raise SystemExit(f"expected 1 ERROR line, got {len(errors)}")
PY

echo "done"
