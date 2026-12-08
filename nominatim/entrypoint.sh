#!/usr/bin/env bash
set -euo pipefail

# Thin wrapper around the nominatim CLI + API server.
# Every `nominatim` invocation runs from the project dir - settings.env,
# frozen data and logs live there.

PROJECT_DIR="${NOMINATIM_PROJECT_DIR:-/srv/nominatim/project}"
mkdir -p "$PROJECT_DIR"
cd "$PROJECT_DIR"

cmd="${1:-serve}"
shift || true

case "$cmd" in
  # full import pipeline (roles + db + flatnode + verify) - the thin
  # `nominatim import` CLI alone is useless here without the role setup
  import)          exec bash /opt/import.sh "$@" ;;
  add-data)        exec nominatim add-data "$@" ;;
  index)           exec nominatim index "$@" ;;
  refresh)         exec nominatim refresh "$@" ;;
  special-phrases) exec nominatim special-phrases --import-from-wiki ;;
  freeze)          exec nominatim freeze ;;
  check)           exec nominatim admin --check-database ;;
  settings)        exec nominatim settings "$@" ;;
  search)          exec nominatim search "$@" ;;
  reverse)         exec nominatim reverse "$@" ;;
  bash|sh)         exec /bin/bash "$@" ;;
  serve)
    exec uvicorn --factory nominatim_api.server.falcon.server:run_wsgi \
         --host 0.0.0.0 --port "${PORT:-8088}" --workers "${WEB_CONCURRENCY:-2}"
    ;;
  *)               exec "$cmd" "$@" ;;
esac
