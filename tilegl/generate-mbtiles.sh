#!/usr/bin/env bash
# Build the OpenMapTiles-schema vector tiles (MBTiles) served by tileserver-gl,
# straight from an OSM PBF - one-shot planetiler container, no postgres
# involved (this is independent of the osm2pgsql `osm` database).
#
#   make tilegl-generate file=poland-260831.osm.pbf
#   make tilegl-generate file=poland-260831.osm.pbf ARGS="--maxzoom=12"
#
# Bare filenames resolve in the host's /data/osm (same convention as
# `make import`), the PBF is bind-mounted read-only at /data/import.
# Output: ${DATA_DIR}/tilegl/planet.mbtiles (overwritten).
# LONG-RUNNING: Poland ~10-20 min / 1.7 GB; the planet took 3.5 h / 94 GB on a
# 72-core host with a 128 g heap (PLANETILER_HEAP=128g PLANETILER_MEM=160g).
set -euo pipefail

PLANETILER_IMAGE=${PLANETILER_IMAGE:-openmaptiles/planetiler-openmaptiles:3.16}
DATA_DIR=${DATA_DIR:-/nvme/planet}
HOST_OSM_DIR=${HOST_OSM_DIR:-/data/osm}
DEST=${DATA_DIR}/tilegl
MBTILES=${DEST}/${TILEGL_MBTILES:-planet.mbtiles}

log() { echo "[mbtiles] $*"; }
die() { echo "[mbtiles] ERROR: $*" >&2; exit 1; }

[ $# -ge 1 ] || die "usage: $0 <file.pbf> [planetiler flags...]"
FILE=$1
shift

# resolve a bare filename against the host's OSM dir
[ -f "${FILE}" ] || FILE=${HOST_OSM_DIR}/${FILE}
[ -f "${FILE}" ] || die "PBF not found: $1 (looked in ${HOST_OSM_DIR})"
FILE=$(cd "$(dirname "${FILE}")" && pwd)/$(basename "${FILE}")
[ -d "${DEST}" ] || die "missing ${DEST} - run 'make tilegl-assets' first"

log "input : ${FILE} ($(du -h "${FILE}" | cut -f1))"
log "output: ${MBTILES}"
log "image : ${PLANETILER_IMAGE}"

rm -f "${MBTILES}"

# planetiler writes temp storage + downloaded sources next to the output, so
# the whole ${DEST} is mounted at /data; the host's OSM dir is read-only at
# /data/import (same path convention as the tools container).
# JAVA_TOOL_OPTIONS caps the heap well inside the host budget; PLANETILER_MEM
# caps the container (heap + off-heap temp storage mmaps). Planet: raise both
# (e.g. PLANETILER_HEAP=64g PLANETILER_MEM=96g), still inside the phase budget.
docker run --rm \
    --memory="${PLANETILER_MEM:-4g}" \
    -e JAVA_TOOL_OPTIONS="-Xmx${PLANETILER_HEAP:-2g}" \
    -v "${DEST}:/data" \
    -v "$(dirname "${FILE}"):/data/import:ro" \
    "${PLANETILER_IMAGE}" \
    --osm-path="/data/import/$(basename "${FILE}")" \
    --output="/data/$(basename "${MBTILES}")" \
    --force \
    --download \
    "$@"

log "done: $(du -h "${MBTILES}" | cut -f1) ${MBTILES}"
log "reload tileserver-gl if it is running: docker compose restart tilegl"
