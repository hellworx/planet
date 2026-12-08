#!/usr/bin/env bash
set -euo pipefail

# Import an OSM PBF file into the stack's postgres database.
# Destructive: drops and recreates the OSM_DB database.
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

# Flat node cache: only reuse it for the same source PBF, otherwise clear it
FLAT_NODES_DIR=/flat-nodes
FLAT_NODES_MARKER="${FLAT_NODES_DIR}/.import_source"
if [ -f "${FLAT_NODES_MARKER}" ] && [ "$(cat "${FLAT_NODES_MARKER}")" != "$(basename "${FILE}")" ]; then
    echo "Different source PBF - clearing flat node cache"
    find "${FLAT_NODES_DIR}" -mindepth 1 -delete
fi
echo "$(basename "${FILE}")" > "${FLAT_NODES_MARKER}"

# Setup database
echo "Setting up PostgreSQL database ${OSM_DB}"
./psql.sh -c "DROP DATABASE IF EXISTS ${OSM_DB};"
./psql.sh -c "DROP ROLE IF EXISTS ${OSM_DB_USER};"
./psql.sh -c "CREATE USER ${OSM_DB_USER} WITH PASSWORD '${OSM_DB_PASSWORD}';"
./psql.sh -c "CREATE DATABASE ${OSM_DB} WITH ENCODING UTF8;"
./psql.sh -c "ALTER DATABASE ${OSM_DB} OWNER TO ${OSM_DB_USER};"
./psql.sh -d "${OSM_DB}" -c "CREATE EXTENSION postgis;"
./psql.sh -d "${OSM_DB}" -c "CREATE EXTENSION hstore;"

# Planet-scale index speedup (docs/PlanetDeployment.md B1): raise the index-sort budget and
# parallel build workers for THIS database only. Applies to every session the
# import opens after this point - osm2pgsql's own index/cluster builds and
# the indexes.sql/functions.sql run at the end. Unset vars = dev behaviour.
if [ -n "${OSM_MAINTENANCE_WORK_MEM:-}" ]; then
    ./psql.sh -d "${OSM_DB}" -c \
        "ALTER DATABASE ${OSM_DB} SET maintenance_work_mem = '${OSM_MAINTENANCE_WORK_MEM}';"
fi
if [ -n "${OSM_PARALLEL_MAINT_WORKERS:-}" ]; then
    ./psql.sh -d "${OSM_DB}" -c \
        "ALTER DATABASE ${OSM_DB} SET max_parallel_maintenance_workers = ${OSM_PARALLEL_MAINT_WORKERS};"
fi

# Import data with osm2pgsql
echo "Importing ${FILE} with osm2pgsql"
export PGPASSWORD=${OSM_DB_PASSWORD}
osm2pgsql \
    -H "${POSTGRES_HOST}" \
    -P "${POSTGRES_PORT}" \
    -U "${OSM_DB_USER}" \
    -d "${OSM_DB}" \
    --hstore \
    --multi-geometry \
    --number-processes "${THREADS}" \
    --cache "${OSM2PGSQL_CACHE}" \
    --flat-nodes "${FLAT_NODES_DIR}/flatnode" \
    --drop \
    --style /opt/openstreetmap-carto/openstreetmap-carto.style \
    --tag-transform-script /opt/openstreetmap-carto/openstreetmap-carto.lua \
    -s "${FILE}"

# Custom indexes and functions
# https://github.com/gravitystorm/openstreetmap-carto/blob/master/INSTALL.md
echo "Importing OpenStreetMap Carto indexes and functions"
./psql.sh -d "${OSM_DB}" -f /opt/openstreetmap-carto/indexes.sql
./psql.sh -d "${OSM_DB}" -f /opt/openstreetmap-carto/functions.sql

# Get external data (Natural Earth etc.) - not fatal if it fails
echo "Downloading external data"
(
    cd /opt/openstreetmap-carto
    python3 scripts/get-external-data.py \
        -H "${POSTGRES_HOST}" \
        -p "${POSTGRES_PORT}" \
        -d "${OSM_DB}" \
        -U "${OSM_DB_USER}" \
        -w "${OSM_DB_PASSWORD}" \
        -c external-data.yml \
        -D data
) || echo "WARNING: get-external-data.py failed - some layers (e.g. Natural Earth) may be missing"

# Planner statistics - autovacuum is off in the import/serving conf, and
# osm2pgsql does not analyze, so without this the planner has ZERO stats on
# the ~1B-row tables and picks seq-scan plans for low-zoom render queries
# (observed: 18-minute queries on planet_osm_polygon at z5-z7, warmup stalls).
echo "Analyzing render tables"
./psql.sh -d "${OSM_DB}" -c \
    "ANALYZE planet_osm_polygon; ANALYZE planet_osm_line;
     ANALYZE planet_osm_point; ANALYZE planet_osm_roads; ANALYZE;"

# Summary (multi-geometry mode: elements live in point/line/polygon)
echo "Import summary"
./psql.sh -d "${OSM_DB}" -c \
    "SELECT 'points' AS type, count(*) FROM planet_osm_point
     UNION ALL SELECT 'line', count(*) FROM planet_osm_line
     UNION ALL SELECT 'polygon', count(*) FROM planet_osm_polygon
     UNION ALL SELECT 'roads', count(*) FROM planet_osm_roads;"

echo "Import completed: ${FILE}"
