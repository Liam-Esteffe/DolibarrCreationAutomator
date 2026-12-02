#!/usr/bin/env bash
# Idempotent dependency install. Safe when the checkout does not contain the app yet.
set -euo pipefail

[ ! -d '/agent/repos/DolibarrCreationAutomator' ] || cd '/agent/repos/DolibarrCreationAutomator' || exit $?

export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -qq
sudo apt-get install -y -qq postgresql postgresql-contrib python3-venv python3-dev libpq-dev openssl tmux curl ca-certificates

if [ -f scripts/ensure_postgres.sh ]; then
  bash scripts/ensure_postgres.sh
fi

if [ -f requirements.txt ]; then
  if [ ! -d .venv ]; then
    python3 -m venv .venv
  fi
  .venv/bin/pip install --disable-pip-version-check -r requirements.txt
  if [ -f .env.example ] && [ ! -f .env ]; then
    .venv/bin/python scripts/init_dev_env.py
  fi
fi
