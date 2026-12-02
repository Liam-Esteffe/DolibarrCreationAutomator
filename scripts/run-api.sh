#!/usr/bin/env bash
# Foreground API process used by the boot script and by local development.
set -euo pipefail

cd "$(dirname "$0")/.."
set -a
[ -f .env ] && . ./.env
set +a
exec .venv/bin/uvicorn app.main:app --host "${DOLI_HOST:-127.0.0.1}" --port "${DOLI_PORT:-8000}"
