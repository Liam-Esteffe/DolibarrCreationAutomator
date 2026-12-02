#!/usr/bin/env bash
# Start the local PostgreSQL cluster and make sure the application roles exist.
set -euo pipefail

if ! command -v pg_lsclusters >/dev/null 2>&1; then
  echo "postgresql is not installed" >&2
  exit 1
fi

line="$(pg_lsclusters --no-header | awk 'NR==1 {print $1, $2, $4}')"
if [ -z "${line}" ]; then
  echo "no postgresql cluster" >&2
  exit 1
fi
read -r version name status <<<"${line}"
if [ "${status}" != "online" ]; then
  sudo pg_ctlcluster "${version}" "${name}" start
fi

for _ in $(seq 1 30); do
  if pg_isready -q; then
    break
  fi
  sleep 1
done
pg_isready -q

sudo -u postgres psql -v ON_ERROR_STOP=1 <<'SQL'
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ubuntu') THEN
    CREATE ROLE ubuntu WITH LOGIN SUPERUSER;
  END IF;
END
$$;
SQL

for database in dolibarr_saas dolibarr_saas_test; do
  if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='${database}'" | grep -q 1; then
    sudo -u postgres createdb -O ubuntu "${database}"
  fi
done
