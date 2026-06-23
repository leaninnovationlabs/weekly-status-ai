#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  bash scripts/run_alembic_migrations.sh [options] [-- <extra alembic args>]

Options:
  --env-file <path>   Env file to source (default: .env)
  --catalog <name>    Databricks catalog (default: DATABRICKS_CATALOG or main)
  --schema <name>     Databricks schema (default: DATABRICKS_SCHEMA or default)
  --revision <rev>    Alembic revision target (default: head)
  --help              Show this help

Behavior:
  1) Sources env vars from the env file.
  2) Uses existing DATABASE_URL if already set.
  3) Otherwise builds DATABASE_URL from:
     DATABRICKS_HOST, DATABRICKS_HTTP_PATH, DATABRICKS_TOKEN.
  4) Runs: python -m alembic -x catalog=... -x schema=... upgrade <revision>
EOF
}

ENV_FILE=".env"
CATALOG="${DATABRICKS_CATALOG:-main}"
SCHEMA="${DATABRICKS_SCHEMA:-default}"
REVISION="head"
EXTRA_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file)
      ENV_FILE="$2"
      shift 2
      ;;
    --catalog)
      CATALOG="$2"
      shift 2
      ;;
    --schema)
      SCHEMA="$2"
      shift 2
      ;;
    --revision)
      REVISION="$2"
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    --)
      shift
      EXTRA_ARGS+=("$@")
      break
      ;;
    *)
      EXTRA_ARGS+=("$1")
      shift
      ;;
  esac
done

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Error: env file not found: $ENV_FILE" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

if [[ -z "${DATABASE_URL:-}" ]]; then
  : "${DATABRICKS_HOST:?DATABRICKS_HOST is required in $ENV_FILE when DATABASE_URL is not set}"
  : "${DATABRICKS_HTTP_PATH:?DATABRICKS_HTTP_PATH is required in $ENV_FILE when DATABASE_URL is not set}"
  : "${DATABRICKS_TOKEN:?DATABRICKS_TOKEN is required in $ENV_FILE when DATABASE_URL is not set}"

  DATABASE_URL="databricks://token:${DATABRICKS_TOKEN}@${DATABRICKS_HOST}?http_path=${DATABRICKS_HTTP_PATH}&catalog=${CATALOG}&schema=${SCHEMA}"
  export DATABASE_URL
fi

python -m alembic -x "catalog=${CATALOG}" -x "schema=${SCHEMA}" upgrade "$REVISION" "${EXTRA_ARGS[@]}"
