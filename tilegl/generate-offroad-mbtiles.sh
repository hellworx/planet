#!/usr/bin/env bash
# Build the small "offroad" overlay tileset (one MBTiles with a single
# `offroad` layer: tracks / trails / unpaved roads from z11, carrying the raw
# OSM surface / tracktype / smoothness / access tags) that the tileserver-gl
# offroad style draws its quality tiers from. The OpenMapTiles transportation
# layer in planet.mbtiles cannot express them (paved|unpaved only, tracks from
# z12) - see tilegl/offroad-overlay.yaml.
#
#   make tilegl-generate-offroad file=poland-20260528.osm.pbf
#   make tilegl-generate-offroad file=poland.pbf ARGS="--maxzoom=13"
#
# Bare filenames resolve in the host's /data/osm (same convention as
# `make import`), the PBF is bind-mounted read-only at /data/import.
# Output: ${DATA_DIR}/tilegl/offroad.mbtiles (overwritten).
# LONG-RUNNING: Poland ~10 min, a few hundred MB. Regenerate it whenever
# planet.mbtiles is regenerated, so both tilesets stay from the same extract.
set -euo pipefail

PLANETILER_OFFROAD_IMAGE=${PLANETILER_OFFROAD_IMAGE:-ghcr.io/onthegomap/planetiler:0.10.2}
DATA_DIR=${DATA_DIR:-/nvme/planet}
HOST_OSM_DIR=${HOST_OSM_DIR:-/data/osm}
DEST=${DATA_DIR}/tilegl
MBTILES=${DEST}/offroad.mbtiles
SCHEMA_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

log() { echo "[offroad-mbtiles] $*"; }
die() { echo "[offroad-mbtiles] ERROR: $*" >&2; exit 1; }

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
log "image : ${PLANETILER_OFFROAD_IMAGE}"

rm -f "${MBTILES}"

# Same mount layout as generate-mbtiles.sh: ${DEST} at /data (planetiler keeps
# temp storage there), the PBF dir read-only at /data/import, plus the repo's
# tilegl/ dir read-only at /schema for the YAML. The custommap runner takes
# the schema as `generate-custom --schema=...`; --osm_path overrides the schema
# default. JAVA_TOOL_OPTIONS caps the heap well inside the host budget;
# PLANETILER_MEM caps the container (heap + off-heap temp storage mmaps).
# Planet: PLANETILER_HEAP=64g PLANETILER_MEM=80g on a big host.
# NOTE: the default tmpdir is ${DEST}/tmp - the SAME directory the OpenMapTiles
# build uses. Never run the two builders concurrently.
docker run --rm \
    --memory="${PLANETILER_MEM:-6g}" \
    -e JAVA_TOOL_OPTIONS="-Xmx${PLANETILER_HEAP:-4g}" \
    -v "${DEST}:/data" \
    -v "${SCHEMA_DIR}:/schema:ro" \
    -v "$(dirname "${FILE}"):/data/import:ro" \
    "${PLANETILER_OFFROAD_IMAGE}" \
    generate-custom --schema=/schema/offroad-overlay.yaml \
    --osm_path="/data/import/$(basename "${FILE}")" \
    --output="/data/$(basename "${MBTILES}")" \
    --tmpdir=/data/tmp \
    --maxzoom=14 \
    --force \
    "$@"

log "done: $(du -h "${MBTILES}" | cut -f1) ${MBTILES}"
log "reload tileserver-gl if it is running: docker compose restart tilegl"
