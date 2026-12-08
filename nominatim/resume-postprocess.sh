#!/usr/bin/env bash
set -uo pipefail
# Resume a crashed Nominatim import WITHOUT dropping the database (host-side
# helper, run next to docker-compose.yml; pairs with phase.sh). import.sh is
# destructive by design; the nominatim CLI is run directly instead, with the
# same DSN/env it sets. The index rank loop skips rows already done
# (indexed_status=0), so --continue indexing resumes instead of restarting.
# Steps: {import-from-file,load-data,indexing,db-postprocess}.
# NOTE (issues #14/#16): compose run reconciles dependency containers - keep
# every phase cap inline, and never run this while another phase needs postgres.
cd "$(dirname "$0")/.."
POSTGRES_MEM=144g NOMINATIM_MEM=12g NOMINATIM_INDEX_THREADS=72 \
  ./phase.sh nominatim-resume docker compose run --rm nominatim bash -c "
    set -euo pipefail
    export NOMINATIM_DATABASE_DSN=\"pgsql:dbname=\${NOMINATIM_DB};host=\${POSTGRES_HOST};port=\${POSTGRES_PORT};user=\${NOMINATIM_IMPORT_USER};password=\${NOMINATIM_IMPORT_PASSWORD}\"
    export NOMINATIM_DATABASE_WEBUSER=\"\${NOMINATIM_WEB_USER:-nominatim_web}\"
    export NOMINATIM_FLATNODE_FILE=/flatnode/flatnode
    export NOMINATIM_ADDRESS=1
    nominatim import --project-dir \"\${NOMINATIM_PROJECT_DIR:-/srv/nominatim/project}\" --continue ${1:-indexing} -j 72
  "
