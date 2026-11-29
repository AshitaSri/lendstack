#!/bin/bash
# Runs ONCE, when the Postgres data volume is first created (empty).
# Creates a separate database + login for Airflow's own bookkeeping ("metadata"),
# so Airflow's tables never mix with LendStack's lending tables.
set -euo pipefail

# The password is passed as a psql variable (:'airflow_pw'), so psql quotes it safely.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v airflow_pw="$AIRFLOW_DB_PASSWORD" <<'EOSQL'
CREATE ROLE airflow WITH LOGIN PASSWORD :'airflow_pw';
CREATE DATABASE airflow OWNER airflow;
EOSQL
