#!/usr/bin/env bash
# Build the elevation tilesets the offroad style draws relief from, out of the
# SRTM DEM in /data/srtm (no OSM PBF, no database involved):
#
#   ${DATA_DIR}/tilegl/contours.mbtiles   vector, one `contour` layer
#                                             (`elev`, `kind=minor|index`)
#   ${DATA_DIR}/tilegl/hillshade.mbtiles  raster, 256 px PNG tiles
#
# Pipeline (GDAL runs inside the project's `tools` image, planetiler in the
# same one-shot container as generate-offroad-mbtiles.sh):
#
#   1. gdalbuildvrt over every SRTM *.hgt.zip  -> dem.vrt
#      SRTMHGT is read straight out of the zip, nothing is unpacked
#   2. gdal_fillnodata                         -> dem-filled.tif (voids)
#   3. gdal_contour -fl <levels> x2            -> minor / index GeoJSONSeq
#      (disjoint level lists, so a 100 m line is never emitted twice)
#   4. planetiler generate-custom              -> contours.mbtiles
#      (tilegl/contours-overlay.yaml)
#   5. gdaldem hillshade -> gdalwarp EPSG:3857 -> gdal_translate MBTiles
#      + gdaladdo overviews                   -> hillshade.mbtiles
#
#   make tilegl-generate-elevation
#   make tilegl-generate-elevation ARGS="--skip-hillshade"
#   SRTM_PATTERN='/data/srtm/hgt/N49E01[89]*' make tilegl-generate-elevation
#
# Source resolution is a knob, not a constant:
#   /data/srtm/hgt/*.hgt.zip          SRTMGL3  ~90 m  (the planet set)
#   /data/srtm/skadi-hgt/*.hgt        SRTM1    ~30 m  (Poland, gunzipped from
#                                     /mnt/shared/srtm/skadi - see AGENTS.md)
# The 90 m data supports 20 m minor contours and packs the hillshade at z11;
# the 30 m set gives smoother contours and lands the hillshade at z13.
# LONG-RUNNING: Poland ~10-30 min per contour set (GDAL) - measured 26 min
# end to end from the 30 m DEM, most of it the MBTiles hillshade packing.
set -euo pipefail

PLANETILER_IMAGE=${PLANETILER_IMAGE:-ghcr.io/onthegomap/planetiler:0.10.2}
DATA_DIR=${DATA_DIR:-/nvme/planet}
DEST=${DATA_DIR}/tilegl
# SRTM tiles are 1x1 degree `.hgt` grids (3601² for SRTM1, 1201² for the
# SRTMGL3 zips). The /data/srtm/hgt dir is a flat dir of symlinks into the
# Earthdata dump, so mount the whole root - and note that the SRTMHGT driver
# reads plain `.hgt` and `.hgt.zip`, but never a bare `.hgt.gz`.
SRTM_ROOT=${SRTM_ROOT:-/data/srtm}
SRTM_PATTERN=${SRTM_PATTERN:-${SRTM_ROOT}/hgt/*.hgt.zip}
# SRTM_PATTERN examples:
#   Poland from SRTMGL3 (the hgt/ symlink subset), ~90 m:
#                                      ${SRTM_ROOT}/hgt/*.hgt.zip
#   Poland from SRTM1 (gunzipped skadi tiles), ~30 m - what is built now:
#                                      ${SRTM_ROOT}/skadi-hgt/*.hgt
#   planet (SRTMGL3, 60S-60N)          ${SRTM_ROOT}/earthdata/SRTMGL3/2000.02.11/*.hgt.zip
# The planet DEM is ~62 Gpx: intermediates peak around 400 GB with the
# compression below, and the whole run is ~1-2 d on a 72-core box.
# contour levels: minor every MINOR_INTERVAL metres, index every INDEX_INTERVAL
MINOR_INTERVAL=${MINOR_INTERVAL:-20}
INDEX_INTERVAL=${INDEX_INTERVAL:-100}
MIN_ELEV=${MIN_ELEV:--100}
MAX_ELEV=${MAX_ELEV:-2700}
# gdal_contour -a: the attribute written next to every contour line
ELEV_FIELD=${ELEV_FIELD:-elev}

SOURCE_STYLE_DIR=osm-bright     # the style build-offroad-style.py derives from
WORK=${DEST}/elevation          # intermediates, also read by planetiler
MBTILES_CONTOURS=${DEST}/contours.mbtiles
MBTILES_HILLSHADE=${DEST}/hillshade.mbtiles
SCHEMA_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

SKIP_CONTOURS=0
SKIP_HILLSHADE=0
FORCE=0
PASS=()
for arg in "$@"; do
    case "${arg}" in
        --skip-contours) SKIP_CONTOURS=1 ;;
        --skip-hillshade) SKIP_HILLSHADE=1 ;;
        # the DEM mosaic is cached in ${WORK} - rebuild it (e.g. after a
        # different SRTM_PATTERN), otherwise it is reused as-is
        --force) FORCE=1 ;;
        *) PASS+=("${arg}") ;;
    esac
done

log() { echo "[elevation] $*"; }
die() { echo "[elevation] ERROR: $*" >&2; exit 1; }

[ -d "${DEST}" ] || die "missing ${DEST} - run 'make tilegl-assets' first"
compgen -G "${SRTM_PATTERN}" >/dev/null || die "no SRTM tiles match ${SRTM_PATTERN}"

mkdir -p "${WORK}"
# the cached DEM mosaic belongs to the pattern that built it (90 m zips vs
# 30 m .hgt are wildly different): a changed SRTM_PATTERN must invalidate it,
# otherwise the run happily builds contours out of the previous source
PATTERN_MARK=${WORK}/.srtm-pattern
if [ -f "${PATTERN_MARK}" ] && [ "$(cat "${PATTERN_MARK}")" != "${SRTM_PATTERN}" ]; then
    log "SRTM source changed -> rebuilding the cached DEM"
    FORCE=1
fi
if [ "${FORCE}" = 1 ]; then
    # only our own outputs: ${WORK}/tmp belongs to the planetiler container
    # (it runs as root) and is left to that container to manage
    rm -f "${WORK}/dem.vrt" "${WORK}/dem-filled.tif" \
          "${WORK}"/contours-*.geojsonseq
fi

# disjoint level lists: awk prints the multiples of `lo` up to `mx`, skipping
# the ones the index set covers (a negative value is caught by the modulo test)
minor_levels=$(awk -v mn="${MIN_ELEV}" -v mx="${MAX_ELEV}" \
    -v lo="${MINOR_INTERVAL}" -v idx="${INDEX_INTERVAL}" 'BEGIN {
        for (v = int(mn / lo) * lo; v <= mx; v += lo)
            if (v % idx != 0) printf "%d ", v
    }')
index_levels=$(awk -v mn="${MIN_ELEV}" -v mx="${MAX_ELEV}" \
    -v idx="${INDEX_INTERVAL}" 'BEGIN {
        for (v = int(mn / idx) * idx; v <= mx; v += idx) printf "%d ", v
    }')
[ -n "${minor_levels}" ] || die "no contour levels generated - check MIN_ELEV/MAX_ELEV"

log "SRTM   : ${SRTM_PATTERN} ($(compgen -G "${SRTM_PATTERN}" | wc -l | tr -d ' ') tiles)"
log "work   : ${WORK}"

if [ "${SKIP_CONTOURS}" = 0 ] || [ "${SKIP_HILLSHADE}" = 0 ]; then
    # --- DEM + contours + hillshade, inside the project's GDAL image ---------
    # compose run gets an extra volume for the SRTM root and reuses the tools
    # image (GDAL 3.x with the SRTMHGT + MBTiles drivers). Paths are mounted at
    # the same absolute paths on both sides, so variables pass through as-is.
    log "running GDAL (tools image)"
    # GDAL_CACHEMAX: GDAL defaults to 5% of host RAM, which on a 502 GB host is
    # ~25 GB - far more than the tools container cap the planet DEM stages are
    # sized for. Pin it so mosaic/warp/shade stay inside TOOLS_MEM.
    docker compose run --rm --no-deps --entrypoint bash \
        -e "GDAL_CACHEMAX=${GDAL_CACHEMAX:-1024}" \
        -e "SRTM_PATTERN=${SRTM_PATTERN}" \
        -e "MINOR_INTERVAL=${MINOR_INTERVAL}" \
        -e "INDEX_INTERVAL=${INDEX_INTERVAL}" \
        -e "MIN_ELEV=${MIN_ELEV}" -e "MAX_ELEV=${MAX_ELEV}" \
        -e "ELEV_FIELD=${ELEV_FIELD}" -e "WORK=${WORK}" \
        -e "SKIP_CONTOURS=${SKIP_CONTOURS}" \
        -e "SKIP_HILLSHADE=${SKIP_HILLSHADE}" \
        -v "${SRTM_ROOT}:${SRTM_ROOT}:ro" \
        -v "${WORK}:${WORK}" \
        -w "${WORK}" \
        tools -c '
        set -euo pipefail
        log() { echo "[elevation][gdal] $*"; }

        if [ ! -f "${WORK}/dem-filled.tif" ]; then
            log "mosaic + fill voids"
            # shellcheck disable=SC2086
            gdalbuildvrt -q -overwrite -allow_projection_difference \
                "${WORK}/dem.vrt" ${SRTM_PATTERN}
            gdal_fillnodata -q -md 10 -of GTiff \
                "${WORK}/dem.vrt" "${WORK}/dem-filled.tif"
        else
            log "reusing ${WORK}/dem-filled.tif"
        fi

        if [ "${SKIP_CONTOURS}" = 0 ]; then
            log "minor contours (${MINOR_INTERVAL} m)"
            gdal_contour -q -a "${ELEV_FIELD}" -fl '"${minor_levels}"' \
                -f GeoJSONSeq -gt unlimited \
                "${WORK}/dem-filled.tif" "${WORK}/contours-minor.geojsonseq"
            log "index contours (${INDEX_INTERVAL} m)"
            gdal_contour -q -a "${ELEV_FIELD}" -fl '"${index_levels}"' \
                -f GeoJSONSeq -gt unlimited \
                "${WORK}/dem-filled.tif" "${WORK}/contours-index.geojsonseq"
        fi

        if [ "${SKIP_HILLSHADE}" = 0 ]; then
            # the DEM is reprojected BEFORE shading: gdalwarp on an RGBA image
            # rewrites the alpha band into a validity mask (every shaded pixel
            # comes out opaque), which would throw away the transparency below
            # PLANET: 67 Gpx float32 is 268 GB raw - tile + deflate it (a
            # planet-wide uncompressed intermediate does not fit next to the
            # other DEM stages), and warp with all cores.
            log "DEM -> EPSG:3857"
            gdalwarp -q -overwrite -t_srs EPSG:3857 -r bilinear \
                -multi -wo NUM_THREADS=ALL_CPUS \
                -co TILED=YES -co COMPRESS=DEFLATE -co PREDICTOR=2 \
                -co BIGTIFF=IF_SAFER \
                "${WORK}/dem-filled.tif" "${WORK}/dem-3857.tif"
            # -z 2.5: a 90 m DEM shades a gently rolling lowland into a narrow
            # band around the flat value, which the ramp below then makes
            # transparent - the relief disappeared completely outside the
            # Tatras (measured: max alpha 12 of 255 in the Bieszczady tiles).
            # Exaggerating the terrain spreads the slopes out without touching
            # genuinely flat ground (slope 0 stays 0), so cities stay clean.
            log "hillshade (multidirectional, z2.5)"
            gdaldem hillshade -q -multidirectional -compute_edges -z 2.5 \
                -co TILED=YES -co COMPRESS=DEFLATE -co BIGTIFF=IF_SAFER \
                "${WORK}/dem-3857.tif" "${WORK}/hillshade-grey.tif"
            # MapLibre has no multiply blend mode, so a plain grey hillshade
            # painted over the map turns every flat area into a grey wash (most
            # of Poland!). The colour ramp below re-encodes the shading into
            # RGBA: flat ground (128) is fully transparent, only slopes get
            # alpha - dark for cast shadows, white for lit faces.
            # every row is `value R G B A` - FIVE columns. A row that is one
            # number short silently puts the alpha into the blue channel and
            # paints the whole map yellow (found the hard way).
            # The alpha column is the *shape* of the shading (shadow ~2.5x the
            # lit faces, flat ground fully transparent); it is scaled so the
            # strongest shadow reaches ~full alpha, because the raster-opacity
            # stops on the style layer (HILLSHADE_LAYER in build-offroad-style.py)
            # are the second factor. Until this was fixed the packed tiles carried a
            # binary alpha (0/255, see the RESAMPLING note below), so the ramp
            # never mattered and every slope was painted at the full layer
            # opacity - the white/dark rectangles at z14+.
            cat > "${WORK}/hillshade-ramp.txt" <<'RAMP'
0   25  25  30  252
64  80  80  85  137
108 210 210 210    0
148 255 255 255    0
180 255 255 255   50
255 255 255 255  101
RAMP
            log "colour ramp (flat = transparent)"
            gdaldem color-relief -q -alpha \
                -co TILED=YES -co COMPRESS=DEFLATE -co BIGTIFF=IF_SAFER \
                "${WORK}/hillshade-grey.tif" "${WORK}/hillshade-ramp.txt" \
                "${WORK}/hillshade-rgba.tif"
            log "packing hillshade MBTiles"
            rm -f "${WORK}/hillshade.mbtiles"
            # UPPER: the zoom is derived from the DEM resolution - z11 from the
            # 90 m SRTMGL3, z13 from the 30 m SRTM1 - and the style overzooms
            # from there (data resolution ends anyway)
            # BILINEAR, never AVERAGE: AVERAGE resampling in the MBTiles driver
            # collapses the alpha band to 0/255 (the 0-70 ramp above is lost and
            # every slope becomes a hard-edged opaque patch), while bilinear and
            # nearest keep the 8-bit ramp. Not cosmetic - the binary alpha is
            # what made the relief look like cut-out rectangles at z14+.
            gdal_translate -q -of MBTiles \
                -co TILE_FORMAT=PNG -co ZOOM_LEVEL_STRATEGY=UPPER \
                -co RESAMPLING=BILINEAR \
                "${WORK}/hillshade-rgba.tif" "${WORK}/hillshade.mbtiles"
            gdaladdo -q -r average "${WORK}/hillshade.mbtiles" 2 4 8 16 32 64 128 256 512
            rm -f "${WORK}/dem-3857.tif" "${WORK}/hillshade-grey.tif" \
                "${WORK}/hillshade-rgba.tif"
        fi
        '
    # record which DEM built the cached mosaic (see PATTERN_MARK above)
    echo "${SRTM_PATTERN}" > "${PATTERN_MARK}"
fi

# --- planetiler: contours -> vector tiles -----------------------------------
if [ "${SKIP_CONTOURS}" = 0 ]; then
    log "building ${MBTILES_CONTOURS}"
    rm -f "${MBTILES_CONTOURS}"
    docker run --rm \
        --memory="${PLANETILER_MEM:-6g}" \
        -e JAVA_TOOL_OPTIONS="-Xmx${PLANETILER_HEAP:-4g}" \
        -v "${DEST}:/data" \
        -v "${SCHEMA_DIR}:/schema:ro" \
        "${PLANETILER_IMAGE}" \
        generate-custom --schema=/schema/contours-overlay.yaml \
        --minor_path="/data/elevation/contours-minor.geojsonseq" \
        --index_path="/data/elevation/contours-index.geojsonseq" \
        --output="/data/$(basename "${MBTILES_CONTOURS}")" \
        --tmpdir=/data/elevation/tmp \
        --force \
        "${PASS[@]}"
    log "done: $(du -h "${MBTILES_CONTOURS}" | cut -f1) ${MBTILES_CONTOURS}"
fi

if [ "${SKIP_HILLSHADE}" = 0 ]; then
    mv -f "${WORK}/hillshade.mbtiles" "${MBTILES_HILLSHADE}"
    log "done: $(du -h "${MBTILES_HILLSHADE}" | cut -f1) ${MBTILES_HILLSHADE}"
fi

# the offroad style only carries the relief layers when the tilesets exist, so
# rebuild it here - no need to remember a second `make tilegl-assets`
if [ -f "${DEST}/styles/${SOURCE_STYLE_DIR}/style.json" ]; then
    log "rebuilding the offroad style"
    python3 "${SCHEMA_DIR}/build-offroad-style.py" --data-dir "${DEST}"
fi

log "reload tileserver-gl: docker compose restart tilegl"
log "and flush the proxy tile cache: docker compose exec nginx sh -c 'rm -rf /var/cache/nginx/*'"
