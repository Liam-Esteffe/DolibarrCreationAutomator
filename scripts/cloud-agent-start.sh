#!/usr/bin/env bash
# Boot script: PostgreSQL, then the API in a tmux session when the app is present.
set -euo pipefail

[ ! -d '/agent/repos/DolibarrCreationAutomator' ] || cd '/agent/repos/DolibarrCreationAutomator' || exit $?

if [ -f scripts/ensure_postgres.sh ]; then
  bash scripts/ensure_postgres.sh
else
  echo "postgres helper is not in this checkout" >&2
  exit 0
fi

if [ ! -f app/main.py ] || [ ! -x .venv/bin/uvicorn ]; then
  echo "application dependencies are not installed in this checkout"
  exit 0
fi

if [ ! -f .env ] && [ -f scripts/init_dev_env.py ]; then
  .venv/bin/python scripts/init_dev_env.py
fi

port=8000
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
  port="${DOLI_PORT:-8000}"
fi

if curl -fsS "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1; then
  echo "api already healthy"
  exit 0
fi

if tmux has-session -t doli_api 2>/dev/null; then
  tmux kill-session -t doli_api
fi

tmux new-session -d -s doli_api -c "$PWD" "./scripts/run-api.sh"

for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1; then
    echo "api ready"
    exit 0
  fi
  sleep 1
done

echo "api did not become healthy" >&2
tmux capture-pane -pt doli_api >&2 || true
exit 1
