#!/usr/bin/env bash
set -euo pipefail

# Import an OSM PBF into the Nominatim database (shared postgresql service).
# Destructive: drops and recreates the nominatim database and both roles.
#
# Usage: import.sh <file.pbf>
#   file.pbf - path inside this container; bare filenames are resolved
#              against /data/import (bind-mounted from the host's /data/osm)
# Example: import.sh /data/import/poland-20260528.osm.pbf

usage() {
    echo "Usage: $0 <file.pbf>" >&2
    exit 1
}

[ $# -eq 1 ] || usage
FILE="${1}"
if [ ! -f "${FILE}" ] && [ -f "/data/import/${FILE}" ]; then
    FILE="/data/import/${FILE}"
fi
if [ ! -f "${FILE}" ] || [[ "${FILE}" != *.pbf ]]; then
    echo "Error: invalid input, provide a valid .pbf file" >&2
    usage
fi

# Wait for postgres - `docker compose run` does not wait for dependencies
echo "Waiting for PostgreSQL at ${POSTGRES_HOST}:${POSTGRES_PORT}"
for _ in $(seq 1 60); do
    pg_isready -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -q && break
    sleep 5
done
pg_isready -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -q || {
    echo "Error: PostgreSQL is not ready" >&2
    exit 1
}

# Flatnode cache: only reuse it for the same source PBF, otherwise clear it
FLATNODE_DIR=/flatnode
FLATNODE_MARKER="${FLATNODE_DIR}/.import_source"
if [ -f "${FLATNODE_MARKER}" ] && [ "$(cat "${FLATNODE_MARKER}")" != "$(basename "${FILE}")" ]; then
    echo "Different source PBF - clearing flatnode cache"
    find "${FLATNODE_DIR}" -mindepth 1 -delete
fi
echo "$(basename "${FILE}")" > "${FLATNODE_MARKER}"

# Setup roles + database (superuser import role = the simple path on a dev
# box). NOTE: the web role MUST exist before the import - nominatim only
# grants it SELECT rights, it does not create it.
# `nominatim import` creates the database and the postgis extension itself
# (its first step), so only drop/create the roles and drop the stale DB.
echo "Setting up roles and database ${NOMINATIM_DB}"
export PGPASSWORD=${POSTGRES_PASSWORD}
psql -v ON_ERROR_STOP=1 -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -U "${POSTGRES_USER}" \
    -c "DROP DATABASE IF EXISTS ${NOMINATIM_DB} WITH (FORCE);" \
    -c "DROP ROLE IF EXISTS ${NOMINATIM_IMPORT_USER};" \
    -c "DROP ROLE IF EXISTS ${NOMINATIM_WEB_USER};" \
    -c "CREATE ROLE ${NOMINATIM_IMPORT_USER} LOGIN PASSWORD '${NOMINATIM_IMPORT_PASSWORD}' SUPERUSER;" \
    -c "CREATE ROLE ${NOMINATIM_WEB_USER} LOGIN PASSWORD '${NOMINATIM_WEB_PASSWORD}';"

# Import data (style/tokenizer come from the NOMINATIM_* env vars).
# Flatnode file is configured via env in 5.x (no CLI flag).
export NOMINATIM_DATABASE_DSN="pgsql:dbname=${NOMINATIM_DB};host=${POSTGRES_HOST};port=${POSTGRES_PORT};user=${NOMINATIM_IMPORT_USER};password=${NOMINATIM_IMPORT_PASSWORD}"
# read-only role the import grants SELECT to (default is 'www-data')
export NOMINATIM_DATABASE_WEBUSER="${NOMINATIM_WEB_USER:-nominatim_web}"
export NOMINATIM_FLATNODE_FILE="${FLATNODE_DIR}/flatnode"
# NB: NOMINATIM_ADDRESS=1 is NOT a Nominatim env var in 5.3.2 - the address
# topic already includes house numbers (`ADDRESS_TAGS.houses`). The old
# export was a silent no-op; do not add it back.
# NOTE: the index phase's maintenance_work_mem comes from the SERVER config
# (postgresql.conf) - Nominatim 5.3.2 has no env or CLI knob for it (verified
# in the installed package), and `nominatim import` creates the database
# itself, so a per-DB ALTER cannot be injected here. Budget: the import's
# parallel index builds (j x maintenance_work_mem) plus shared_buffers must
# fit POSTGRES_MEM.
# single-country extracts stay unpartitioned; partitions pay off for
# planet / multi-region imports (parallel per-partition index builds)
if [ "${NOMINATIM_PARTITION:-no}" = "yes" ]; then
    PARTITION_FLAG=""
else
    PARTITION_FLAG="--no-partitions"
fi

echo "Importing ${FILE} with nominatim (style=${NOMINATIM_IMPORT_STYLE:-full}, partitions=${NOMINATIM_PARTITION:-no})"
nominatim import \
    --project-dir "${NOMINATIM_PROJECT_DIR}" \
    --osm-file "${FILE}" \
    -j "${NOMINATIM_INDEX_THREADS:-8}" \
    --osm2pgsql-cache "${NOMINATIM_OSM2PGSQL_CACHE:-8192}" \
    ${PARTITION_FLAG}

# Verify (works straight from the import role; the API uses the web role)
echo "Verifying the import"
nominatim search --project-dir "${NOMINATIM_PROJECT_DIR}" --query "Warsaw" --limit 3
nominatim reverse --project-dir "${NOMINATIM_PROJECT_DIR}" --lat 52.2297 --lon 21.0122 --zoom 14

echo "Import completed: ${FILE}"
